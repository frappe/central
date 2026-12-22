# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from central.billing.doctype.invoice.invoice import live_criterion
from central.billing.report._currency import split_currency_columns
from central.billing.report._revenue import revenue_criterion

MONEY_FIELDS = ("plan_price_waived",)


def execute(filters: dict | None = None):
	"""Each run of days that an incident waiver took off a customer's invoice, and the plan price those days did not bill.

	1. A waiver reissues an unpaid invoice and cancels the old one, so only live invoices count and no run shows twice.
	2. The invoice is revenue: not waived, and not of an internal team. The `incident_waived` figure of the month
	   snapshot reads the same invoices, so the two agree until the snapshot freezes on the 10th of the next month.
	The period filters read the period start of the invoice."""
	filters = filters or {}
	rows = _rows(filters)
	columns = split_currency_columns(_columns(), rows, MONEY_FIELDS)
	return columns, rows, _message(rows)


def _rows(filters: dict) -> list[dict]:
	waived = frappe.qb.DocType("Invoice Waiver")
	invoice = frappe.qb.DocType("Invoice")
	team = frappe.qb.DocType("Team")
	query = (
		frappe.qb.from_(waived)
		.join(invoice)
		.on((invoice.name == waived.parent) & (waived.parenttype == "Invoice"))
		.join(team)
		.on(team.name == invoice.team)
		.select(
			invoice.team,
			team.team_name,
			invoice.name.as_("invoice"),
			invoice.status.as_("invoice_status"),
			waived.waiver,
			waived.subscription,
			waived.service,
			waived.from_date,
			waived.to_date,
			waived.days,
			invoice.currency,
			waived.plan_price_waived,
			waived.reason,
		)
		.where(live_criterion(invoice))
		.where(revenue_criterion(invoice))
		.orderby(invoice.period_start, order=frappe.qb.desc)
		.orderby(invoice.team)
		.orderby(waived.from_date)
	)
	if filters.get("from_date"):
		query = query.where(invoice.period_start >= filters["from_date"])
	if filters.get("to_date"):
		query = query.where(invoice.period_start <= filters["to_date"])
	if filters.get("team"):
		query = query.where(invoice.team == filters["team"])
	if filters.get("waiver"):
		query = query.where(waived.waiver == filters["waiver"])
	return query.run(as_dict=True)


def _message(rows: list[dict]) -> str:
	if not rows:
		return _("No incident waiver applied to an invoice in this period.")
	invoices = len({row["invoice"] for row in rows})
	return _(
		"{0} run(s) of waived days on {1} invoice(s). The plan price waived is before tax. The usage of a waived day is not billed and has no amount, so it is not in this report."
	).format(len(rows), invoices)


def _columns() -> list[dict]:
	return [
		{"label": _("Team"), "fieldname": "team", "fieldtype": "Link", "options": "Team", "width": 130},
		{"label": _("Team Name"), "fieldname": "team_name", "fieldtype": "Data", "width": 180},
		{
			"label": _("Invoice"),
			"fieldname": "invoice",
			"fieldtype": "Link",
			"options": "Invoice",
			"width": 130,
		},
		{"label": _("Invoice Status"), "fieldname": "invoice_status", "fieldtype": "Data", "width": 110},
		{
			"label": _("Waiver"),
			"fieldname": "waiver",
			"fieldtype": "Link",
			"options": "Billing Waiver",
			"width": 130,
		},
		{
			"label": _("Subscription"),
			"fieldname": "subscription",
			"fieldtype": "Link",
			"options": "Subscription",
			"width": 130,
		},
		{"label": _("Service"), "fieldname": "service", "fieldtype": "Data", "width": 200},
		{"label": _("From"), "fieldname": "from_date", "fieldtype": "Date", "width": 100},
		{"label": _("To"), "fieldname": "to_date", "fieldtype": "Date", "width": 100},
		{"label": _("Days"), "fieldname": "days", "fieldtype": "Int", "width": 70},
		{
			"label": _("Currency"),
			"fieldname": "currency",
			"fieldtype": "Link",
			"options": "Currency",
			"width": 80,
		},
		{
			"label": _("Plan Price Waived"),
			"fieldname": "plan_price_waived",
			"fieldtype": "Currency",
			"options": "currency",
			"width": 140,
		},
		{"label": _("Reason"), "fieldname": "reason", "fieldtype": "Data", "width": 220},
	]
