import frappe
from frappe.utils import get_first_day, getdate

from central.billing.doctype.billing_month_snapshot.billing_month_snapshot import (
	record_month_end_state,
	record_month_figures,
)


def execute():
	"""Record the figures of every closed month that has invoices, and this month's state.

	A closed month's state at its end cannot be rebuilt, so those fields stay empty."""
	this_month = get_first_day(getdate())
	starts = frappe.get_all(
		"Invoice",
		filters={"invoice_type": "Billable", "period_start": ["<", this_month]},
		pluck="period_start",
		distinct=True,
	)
	for month in sorted({get_first_day(start) for start in starts}):
		record_month_figures(month)
	record_month_end_state(this_month)
