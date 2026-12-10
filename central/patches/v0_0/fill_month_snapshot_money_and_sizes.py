import frappe
from frappe.utils import add_months, get_datetime

from central.billing.report import _month_figures as figures
from central.billing.report._customer_growth import size_limits
from central.billing.report._economics import BilledMonth
from central.billing.report._mrr import run_rates_at
from central.billing.revenue.tax import internal_teams


def execute():
	"""Fill the new snapshot figures of each recorded month: money in and out, the waived and
	bought-credit parts of its invoices, and where Medium and Large customers started."""
	internal = internal_teams()
	for month in frappe.get_all("Billing Month Snapshot", pluck="month", order_by="month"):
		billed = BilledMonth({"month": month})
		headline = figures.headline(billed, figures.month_invoices(billed.start), internal)
		limits = size_limits(run_rates_at(month, get_datetime(add_months(month, 1))), internal) or (0, 0)
		values = {
			**figures.money_movements(billed.start, billed.end, internal),
			"advance_applied": headline["advance_applied"],
			"waived_internal": headline["waived_internal"],
			"medium_customer_from": limits[0],
			"large_customer_from": limits[1],
		}
		frappe.db.set_value("Billing Month Snapshot", str(month), values, update_modified=False)
