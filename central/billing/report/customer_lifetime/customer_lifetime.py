# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.query_builder import Case
from frappe.query_builder.functions import Count, Min, Sum
from frappe.utils import flt, get_first_day, getdate

from central.billing.report._columns import column, inr
from central.billing.report._paging import first_rows

MONEY = ("billed", "cash_paid", "paid_by_free_credit", "cost", "profit")


def execute(filters: dict | None = None):
	"""What each customer paid, cost and earned us over every month we recorded."""
	filters = filters or {}
	rows = _lifetimes(filters.get("team"))
	_add_state_now(rows)
	if filters.get("segment"):
		rows = [row for row in rows if row["segment"] == filters["segment"]]
	_add_payment_methods(rows)
	_add_days_late(rows)
	rows.sort(key=lambda row: row["profit"])
	summary = _summary(rows)
	rows, message = first_rows(rows, _message())
	return _columns(), rows, message, None, summary


def _lifetimes(team: str | None) -> list[dict]:
	month = frappe.qb.DocType("Customer Month")
	query = (
		frappe.qb.from_(month)
		.select(month.team, Min(month.first_paid_month).as_("first_paid_month"))
		.select(Count(month.name).as_("months"))
		.select(Sum(Case().when(month.cash_paid > 0, 1).else_(0)).as_("months_paying"))
		.select(*(Sum(month[field]).as_(field) for field in MONEY))
		.groupby(month.team)
	)
	if team:
		query = query.where(month.team == team)
	rows = query.run(as_dict=True)
	for row in rows:
		row.update({field: flt(row[field], 2) for field in MONEY})
		row["inr"] = "INR"
	return rows


def _add_state_now(rows: list) -> None:
	"""MRR, subscriptions and segment from this month's row. A team with no row this month has none."""
	now = {
		row.team: row
		for row in frappe.get_all(
			"Customer Month",
			filters={"month": get_first_day(getdate()), "team": ["in", [r["team"] for r in rows]]},
			fields=["team", "mrr", "subscriptions", "segment"],
		)
	}
	for row in rows:
		state = now.get(row["team"]) or {}
		row.update({field: state.get(field) for field in ("mrr", "subscriptions", "segment")})


def _add_payment_methods(rows: list) -> None:
	methods: dict = {}
	for method in frappe.get_all(
		"Payment Method",
		filters={"status": "Active", "team": ["in", [row["team"] for row in rows]]},
		fields=["team", "method_type"],
	):
		methods.setdefault(method.team, set()).add(method.method_type)
	for row in rows:
		row["payment_methods"] = ", ".join(sorted(methods.get(row["team"], ())))


def _add_days_late(rows: list) -> None:
	"""The average days between the due date and the payment, over the team's paid invoices.

	An invoice of 0, such as one an incident waiver covers in full, opens paid, so it is left out."""
	late: dict = {}
	for invoice in frappe.get_all(
		"Invoice",
		filters={
			"invoice_type": "Billable",
			"status": "Paid",
			"total": [">", 0],
			"paid_at": ["is", "set"],
			"team": ["in", [row["team"] for row in rows]],
		},
		fields=["team", "due_date", "paid_at"],
	):
		days = (getdate(invoice.paid_at) - getdate(invoice.due_date)).days if invoice.due_date else 0
		late.setdefault(invoice.team, []).append(max(days, 0))
	for row in rows:
		days = late.get(row["team"])
		row["average_days_late"] = flt(sum(days) / len(days), 1) if days else None


def _message() -> str:
	first = frappe.get_all("Customer Month", fields=["month"], order_by="month asc", limit=1)
	if not first:
		return _("No customer month is recorded yet.")
	return _("From {0} to {1} so far. MRR and segment are the state now.").format(
		first[0].month.strftime("%B %Y"), getdate().strftime("%B %Y")
	)


def _summary(rows: list) -> list[dict]:
	profit = sum(row["profit"] for row in rows)
	return [
		{"label": _("Customers"), "value": len(rows), "datatype": "Int"},
		{
			"label": _("Lifetime Cash (INR)"),
			"value": sum(row["cash_paid"] for row in rows),
			"datatype": "Currency",
			"currency": "INR",
		},
		{
			"label": _("Lifetime Profit (INR)"),
			"value": profit,
			"datatype": "Currency",
			"currency": "INR",
			"indicator": "Green" if profit >= 0 else "Red",
		},
		{
			"label": _("Losing Money"),
			"value": sum(1 for row in rows if row["profit"] < 0),
			"datatype": "Int",
			"indicator": "Red",
		},
	]


def _columns() -> list[dict]:
	return [
		column(_("Team"), "team", "Link", 180, options="Team"),
		column(_("Segment Now"), "segment", "Data", 90),
		column(_("First Paid Month"), "first_paid_month", "Date"),
		column(_("Months Recorded"), "months", "Int", 90),
		column(_("Months Paying"), "months_paying", "Int", 90),
		inr(_("Billed"), "billed"),
		inr(_("Cash Paid"), "cash_paid"),
		inr(_("Paid by Free Credit"), "paid_by_free_credit"),
		inr(_("Cost"), "cost"),
		inr(_("Profit"), "profit"),
		inr(_("MRR Now"), "mrr"),
		column(_("Subscriptions Now"), "subscriptions", "Int", 90),
		column(_("Payment Methods"), "payment_methods", "Data", 160),
		column(_("Average Days Late"), "average_days_late", "Float", 100),
		column(_("Currency"), "inr", "Link", 0, options="Currency", hidden=1),
	]
