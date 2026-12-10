import frappe
from frappe.utils import add_months, get_datetime, get_first_day, getdate

from central.billing.doctype.billing_month_snapshot.billing_month_snapshot import (
	record_month_end_state,
	set_mrr_from_customer_months,
)
from central.billing.doctype.customer_month.customer_month import record_month_state


def execute():
	"""Recompute MRR as what teams pay in money, for every month that has Customer Month rows.

	MRR was the list price of every live subscription. It is now the run rate times the money share
	of each team's latest invoice, so closed months are rewritten on purpose. Oldest first, so a
	team that paid, stopped and paid again shows as Reactivated."""
	this_month = get_first_day(getdate())
	months = sorted({get_first_day(month) for month in frappe.get_all("Customer Month", pluck="month")})
	for month in months:
		if month < this_month:
			record_month_state(month, at=get_datetime(add_months(month, 1)))
			set_mrr_from_customer_months(month)
	record_month_state(this_month)
	record_month_end_state(this_month)
