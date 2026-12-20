# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from frappe import _
from frappe.utils import flt
from frappe.utils.translations import N_

from central.billing.projection import outcomes
from central.billing.revenue import credits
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
	"""Credit first, then the payment method, asked for what credit leaves."""
	currency = projection["currency"]
	to_charge = left_after_credit(team, currency, projection["invoice"])
	if to_charge <= 0:
		return _result(CREDIT_COVERS_IT)

	# Read the findings again on the amount after credit, which is what the method is asked for.
	due_on = projection["calendar"]["due_on"]
	findings = outcomes.derive(team, to_charge, currency, due_on, projection["as_of"])
	if findings:
		return _result(WILL_FAIL, findings[0]["summary"], to_charge)
	return _result(WILL_CHARGE, None, to_charge)


def left_after_credit(team: str, currency: str, invoice: dict) -> float:
	"""What the payment method is asked for once the wallet has paid its part, as the run draws it."""
	collectable = flt(invoice["total"]) - flt(invoice["tds_amount"])
	if collectable <= 0:
		return 0.0
	draw = wallet_draw.plan_draw(
		credits.credit_lots(team, currency),
		collectable,
		flt(invoice["output_tax_amount"]),
		credits.advance_gst_balance(team, currency),
	)
	return flt(collectable - draw.wallet - draw.gst, 2)


def _result(next_run: str, reason: str | None = None, to_charge: float = 0.0) -> dict:
	return {"next_run": next_run, "next_run_reason": reason, "to_charge": to_charge}
