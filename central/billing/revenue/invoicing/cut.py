# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from central.billing.doctype.invoice.invoice import bills_or_forgives_days
from central.billing.revenue.invoicing.generate import generate_team_invoice
from central.billing.revenue.invoicing.lifecycle import open_and_collect
from central.billing.states import record_event


def cut_invoice(team: str, reason: str) -> dict:
	"""Bill the team now for the days of this month up to the end of today, and start to collect it.

	1. An invoice that already bills or forgives today refuses the cut.
	2. The invoice is issued at any total, with the tax of the current billing details.
	3. Credits pay it first. The saved payment method is charged today for the rest.
	The month-end invoice bills the days after the cut. A cut with nothing to bill makes no invoice."""
	today = frappe.utils.getdate()
	_refuse_billed_day(team, today)
	invoice = generate_team_invoice(team, frappe.utils.get_first_day(today), today, issue_below_minimum=True)
	if not invoice:
		return {"invoice": None}

	doc = frappe.get_doc("Invoice", invoice)
	record_event(doc, "Invoice Cut", reason=reason)
	doc.add_comment("Info", f"Cut by an operator: {reason}")
	return open_and_collect(invoice, payment_date=today)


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
