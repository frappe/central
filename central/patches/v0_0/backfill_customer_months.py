import frappe
from frappe.utils import add_months, get_datetime, get_first_day, getdate

from central.billing.doctype.customer_month.customer_month import record_closed_month, record_month_state
from central.billing.settings import ensure_growth_levels


def execute():
	"""Rebuild each team's MRR movement and money for every month since the first subscription.

	The Subscription Change ledger holds every price a team was on, so each closed month's end can be
	read back. Oldest first, so a team that left and came back shows as Reactivated."""
	ensure_growth_levels()
	first = frappe.get_all(
		"Subscription Change", fields=["effective_at"], order_by="effective_at asc", limit=1
	)
	if not first:
		return

	this_month = get_first_day(getdate())
	month = get_first_day(first[0].effective_at)
	while month < this_month:
		next_month = add_months(month, 1)
		record_month_state(month, at=get_datetime(next_month))
		record_closed_month(month)
		month = next_month
	record_month_state(this_month)
