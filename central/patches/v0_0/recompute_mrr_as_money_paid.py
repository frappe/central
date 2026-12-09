import frappe
from frappe.utils import add_months, get_datetime, get_first_day, getdate

from central.billing.doctype.billing_month_snapshot.billing_month_snapshot import record_month_end_state
from central.billing.doctype.customer_month.customer_month import record_month_state
from central.billing.report._mrr import payer_split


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
			_set_snapshot_mrr(month)
	record_month_state(this_month)
	record_month_end_state(this_month)


def _set_snapshot_mrr(month) -> None:
	"""A closed month's snapshot takes its MRR and payer split from its Customer Month rows."""
	if not frappe.db.exists("Billing Month Snapshot", {"month": month, "has_month_end_state": 1}):
		return
	rows = frappe.get_all(
		"Customer Month",
		filters={"month": month, "run_rate": [">", 0]},
		fields=["run_rate", "mrr", "payer_state"],
		as_list=True,
	)
	frappe.db.set_value("Billing Month Snapshot", str(month), payer_split(rows), update_modified=False)
