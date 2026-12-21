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
	(internal, held), then credit, then the charge. The run also opens the unissued drafts
	(`engine.get_unissued`), so a team with drafts goes on to credit and the charge when the
	run drafts no month-end invoice to charge."""
	skipped = _skipped_invoice(projection)
	invoice = None if skipped else projection["invoice"]
	return _before_collection(team, projection, skipped) or _collection(team, projection, invoice)


def failed(error: str) -> dict:
	"""The outcome of a team the projection could not rate: the run fails it too."""
	return _result(WILL_FAIL, error)


def _skipped_invoice(projection: dict) -> dict | None:
	"""What the run does instead of charging a month-end invoice, or None when it charges one."""
	invoice, currency = projection["invoice"], projection["currency"]
	if projection.get("is_billed"):
		return _result(NOTHING_TO_BILL, _("Invoices already bill or forgive the last day of the month."))
	if not invoice:
		return _result(NOTHING_TO_BILL)
	if not currency:
		return _no_currency()
	if is_skipped_below_minimum(invoice["total"], currency, invoice["has_waivers"]):
		return _result(BELOW_MINIMUM)
	if invoice["invoice_type"] != "Billable":
		return _result(NOTHING_TO_BILL, invoice["invoice_type"])
	return None


def _before_collection(team: str, projection: dict, skipped: dict | None) -> dict | None:
	if skipped and not projection["unissued"]["drafts"]:
		return skipped
	if not projection["currency"]:
		return _no_currency()
	if is_internal_team(team):
		return _result(NOTHING_TO_BILL, _("Internal team"))

	hold = get_hold_reason(team)
	return _result(HELD, hold) if hold else None


def _collection(team: str, projection: dict, invoice: dict | None) -> dict:
	"""Credit first, then the payment method, asked for what credit leaves of each charge.

	The drafts take the credit first, and To Charge is what credit leaves of them and of the
	month-end `invoice`. The run charges each on its own, so the findings read the largest charge:
	a limit that some charge passes, the largest passes too."""
	currency, unissued = projection["currency"], projection["unissued"]
	shares = get_credit_draw(team, currency, invoice, unissued, projection["calendar"]["opens_on"])
	if shares.total <= 0:
		return _result(CREDIT_COVERS_IT)

	# The credits check holds the balance to every bill the run opens.
	largest = max([*shares.drafts, shares.invoice])
	credits_due = _collectable(invoice) + unissued["collectable"]
	due_on, as_of = projection["calendar"]["due_on"], projection["as_of"]
	findings = outcomes.derive(team, largest, currency, due_on, as_of, credits_due=credits_due)
	if findings:
		return _result(WILL_FAIL, findings[0]["summary"], shares.total)
	return _result(WILL_CHARGE, _unissued_reason(sum(shares.drafts), currency), shares.total)


def get_credit_draw(team: str, currency: str, invoice: dict | None, unissued: dict, opens_on) -> frappe._dict:
	"""What the payment method is asked for of each charge once the wallet has paid its part, as the run
	draws it (`wallet_draw.get_charge_shares`). The drafts and the `invoice` all open on `opens_on`.
	`invoice` is None when the run charges no month-end invoice."""
	collectable = _collectable(invoice)
	gst = flt(invoice["output_tax_amount"]) if collectable else 0.0
	return wallet_draw.get_charge_shares(
		team, currency, unissued["drafts"], opens_on, collectable, gst, opens_on
	)


def _collectable(invoice: dict | None) -> float:
	"""What the run collects of `invoice`: its total less withheld TDS."""
	if not invoice:
		return 0.0
	return max(flt(invoice["total"]) - flt(invoice["tds_amount"]), 0.0)


def _unissued_reason(to_charge: float, currency: str) -> str | None:
	"""The part of To Charge that pays invoices not issued yet."""
	if to_charge <= 0:
		return None
	return _("Includes {0} for invoices not issued yet.").format(fmt_money(to_charge, currency=currency))


def _no_currency() -> dict:
	return _result(WILL_FAIL, _("No billing currency, so the run cannot draft the invoice."))


def _result(next_run: str, reason: str | None = None, to_charge: float = 0.0) -> dict:
	return {"next_run": next_run, "next_run_reason": reason, "to_charge": to_charge}
