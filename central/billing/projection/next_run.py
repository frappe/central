# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import flt, fmt_money
from frappe.utils.translations import N_

from central.billing.projection import outcomes
from central.billing.revenue.invoicing import wallet_draw
from central.billing.revenue.invoicing.generate import is_skipped_below_minimum
from central.billing.revenue.invoicing.lifecycle import get_hold_reason
from central.billing.revenue.tax import is_internal_team

NOTHING_TO_BILL = N_("Nothing to Bill")
BELOW_MINIMUM = N_("Below Minimum")
HELD = N_("Held")
CREDIT_COVERS_IT = N_("Credit Covers It")
WILL_FAIL = N_("Will Fail")
WILL_CHARGE = N_("Will Charge")


def outcome(team: str, projection: dict) -> dict:
	"""What the next run does with this team's projected bill, in the order the run decides it.

	Drafting comes first (nothing to bill, no currency, below the minimum), then opening
	(internal, held), then credit, then the charge."""
	return _before_collection(team, projection) or _collection(team, projection)


def failed(error: str) -> dict:
	"""The outcome of a team the projection could not rate: the run fails it too."""
	return _result(WILL_FAIL, error)


def _before_collection(team: str, projection: dict) -> dict | None:
	invoice, currency = projection["invoice"], projection["currency"]
	if projection.get("is_billed"):
		return _result(NOTHING_TO_BILL, _("Invoices already bill or forgive the last day of the month."))
	if not invoice:
		return _result(NOTHING_TO_BILL)
	if not currency:
		return _result(WILL_FAIL, _("No billing currency, so the run cannot draft the invoice."))
	if is_skipped_below_minimum(invoice["total"], currency, invoice["has_waivers"]):
		return _result(BELOW_MINIMUM)
	if invoice["invoice_type"] != "Billable":
		return _result(NOTHING_TO_BILL, invoice["invoice_type"])
	if is_internal_team(team):
		return _result(NOTHING_TO_BILL, _("Internal team"))

	hold = get_hold_reason(team)
	return _result(HELD, hold) if hold else None


def _collection(team: str, projection: dict) -> dict:
	"""Credit first, then the payment method, asked for what credit leaves.

	The drafts the run opens before the invoice (`engine.get_unissued`) take the credit first."""
	currency, unissued = projection["currency"], projection["unissued"]
	shares = get_credit_draw(
		team, currency, projection["invoice"], unissued, projection["calendar"]["opens_on"]
	)
	reason = _unissued_reason(flt(unissued["collectable"] - sum(shares.drafts), 2), currency)
	if shares.invoice <= 0:
		return _result(CREDIT_COVERS_IT, reason)

	# Read the findings again on the amount after credit, which is what the method is asked for.
	# The credits check holds the balance to every bill the run opens.
	due_on = projection["calendar"]["due_on"]
	credits_due = _collectable(projection["invoice"]) + unissued["collectable"]
	findings = outcomes.derive(
		team, shares.invoice, currency, due_on, projection["as_of"], credits_due=credits_due
	)
	if findings:
		return _result(WILL_FAIL, findings[0]["summary"], shares.invoice)
	return _result(WILL_CHARGE, reason, shares.invoice)


def get_credit_draw(team: str, currency: str, invoice: dict, unissued: dict, opens_on) -> frappe._dict:
	"""What the payment method is asked for of each charge once the wallet has paid its part, as the run
	draws it (`wallet_draw.get_charge_shares`). The drafts and the invoice all open on `opens_on`."""
	collectable = _collectable(invoice)
	gst = flt(invoice["output_tax_amount"]) if collectable else 0.0
	return wallet_draw.get_charge_shares(
		team, currency, unissued["drafts"], opens_on, collectable, gst, opens_on
	)


def _collectable(invoice: dict) -> float:
	"""What the run collects of `invoice`: its total less withheld TDS."""
	return max(flt(invoice["total"]) - flt(invoice["tds_amount"]), 0.0)


def _unissued_reason(from_credit: float, currency: str) -> str | None:
	"""Why the wallet pays less of the invoice than its balance: drafts take credit first."""
	if from_credit <= 0:
		return None
	return _("Invoices not issued yet take {0} of credit first.").format(
		fmt_money(from_credit, currency=currency)
	)


def _result(next_run: str, reason: str | None = None, to_charge: float = 0.0) -> dict:
	return {"next_run": next_run, "next_run_reason": reason, "to_charge": to_charge}
