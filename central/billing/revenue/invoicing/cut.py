# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from central.billing.doctype.billing_profile.billing_profile import get_missing_field_labels
from central.billing.doctype.invoice.invoice import bills_or_forgives_days, is_unissued
from central.billing.revenue import gst_status
from central.billing.revenue.invoicing.generate import generate_team_invoice
from central.billing.revenue.invoicing.lifecycle import get_hold_reason, open_and_collect
from central.billing.revenue.tax import is_internal_team
from central.billing.states import record_event


def cut_invoice(team: str, reason: str) -> dict:
	"""Bill the team now for the days of this month up to the end of today, and start to collect it.

	1. An invoice that already bills or forgives today refuses the cut. So does an invoice that a cut at the
	   same moment issued.
	2. A cut that would be held refuses before it bills: missing billing details, customer records not in
	   the accounting system yet, or a GSTIN not checked yet. A GSTIN refusal queues the check.
	   A cut is never held: when its invoice opens held all the same, the cut refuses.
	3. The invoice is issued at any total, with the tax of the current billing details.
	4. Credits pay it first. The saved payment method is charged today for the rest.
	5. When credits do not pay all of it and the team has no payment method, the cut refuses.
	A refusal rolls back the request, so the draft and the credits it drew go too.
	The month-end invoice bills the days after the cut. A cut with nothing to bill makes no invoice.
	Its Billing Run Team row is on the cut day, so it counts as a month-end draft only on the last day."""
	today = frappe.utils.getdate()
	_refuse_billed_day(team, today)
	_refuse_hold(team)
	invoice = generate_team_invoice(team, frappe.utils.get_first_day(today), today, issue_below_minimum=True)
	if not invoice:
		return {"invoice": None}

	_refuse_issued(invoice, team, today)
	doc = frappe.get_doc("Invoice", invoice)
	record_event(doc, "Invoice Cut", reason=reason)
	doc.add_comment("Info", f"Cut by an operator: {reason}")
	return _refuse_if_held(team, open_and_collect(invoice, refuse_without_method=True))


def _refuse_billed_day(team: str, day) -> None:
	invoice = frappe.qb.DocType("Invoice")
	billed = (
		frappe.qb.from_(invoice)
		.select(invoice.name)
		.where(invoice.team == team)
		.where(bills_or_forgives_days(invoice))
		.where(invoice.period_start <= day)
		.where(invoice.period_end >= day)
		.limit(1)
	).run()
	if billed:
		frappe.throw(
			_("Invoice {0} already bills or forgives {1} for team {2}.").format(billed[0][0], day, team),
			frappe.ValidationError,
		)


def _refuse_issued(invoice: str, team: str, day) -> None:
	"""Refuse a cut that gets an issued invoice, before the cut records an event or a comment on it.

	When two cuts of a team run at the same moment, the generator gives the second cut the invoice of the first.
	The read locks, because the invoice of the other request can be newer than the snapshot of this one."""
	row = frappe.db.get_value("Invoice", invoice, ["status", "due_date"], as_dict=True, for_update=True)
	if is_unissued(row):
		return
	frappe.throw(
		_("Invoice {0} already bills {1} for team {2}. Nothing is cut.").format(invoice, day, team),
		frappe.ValidationError,
	)


def _refuse_if_held(team: str, opened: dict) -> dict:
	"""Refuse a cut whose invoice opened held, so the request rolls back and leaves no draft.

	A deadlock retry in the draft reads a new snapshot, so this hold can differ from the check before it."""
	if not opened.get("held"):
		return opened
	_refuse_hold(team)
	frappe.throw(
		_("The invoice of team {0} would be held for {1}. Nothing is cut. Try again.").format(
			team, opened["held"]
		),
		frappe.ValidationError,
	)


def _refuse_hold(team: str) -> None:
	"""Refuse a cut that `open_and_collect` would hold, with what the operator tells the customer.

	An internal team's invoice is waived, never held."""
	hold = None if is_internal_team(team) else get_hold_reason(team)
	if hold == "Billing Details":
		missing = ", ".join(get_missing_field_labels(team))
		frappe.throw(
			_("Team {0} is missing billing details: {1}. Ask the customer to add them.").format(
				team, missing
			),
			frappe.ValidationError,
		)
	if hold == "Accounting Sync":
		frappe.throw(
			_(
				"The customer records of team {0} are not in the accounting system yet. Try again after they sync."
			).format(team),
			frappe.ValidationError,
		)
	if hold == "GSTIN Check":
		gst_status.queue_lookup(team)
		frappe.throw(
			_(
				"The GSTIN of team {0} is not checked yet. A check has started. Try again in a few minutes."
			).format(team),
			frappe.ValidationError,
		)
