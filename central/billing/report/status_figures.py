# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.query_builder.functions import Sum
from frappe.utils import add_days, add_months, flt, fmt_money, get_first_day, get_last_day, now_datetime

from central.billing.report.money_update import ACT, rating

# What to do for each figure, the same text as the Status tables in the Billing dashboards.
ACTIONS = {
	"Profit or Loss per Month": "Get unpaid teams to pay; free idle machines.",
	"Free Credit Expiring in 30 Days (Share)": "Contact teams before their free credit ends.",
	"Payment Success": "Check decline reasons in Failed Payments.",
	"Failed Invoices": "Fix each reason in Billing Run Coverage.",
	"Overdue Invoices": "Follow up on the largest in AR Collections Aging.",
}
PERCENT_FIGURES = {"Payment Success", "Free Credit Expiring in 30 Days (Share)"}
MONEY_FIGURES = {"Profit or Loss per Month"}

# The window the Status tables use for payment success.
PAYMENT_SUCCESS_DAYS = 30


def figures_at_act() -> list[dict]:
	"""A figure on the Billing dashboards' Status tables has reached its Act level in Billing Settings."""
	alerts = []
	values = get_figure_values()
	for level in frappe.get_cached_doc("Billing Settings").figure_thresholds:
		value = values.get(level.figure)
		# Stuck Webhooks has no value here: failed_webhooks alerts on each one.
		if value is None or rating(value, level) != ACT:
			continue
		alerts.append(
			{
				"alert": "figure_at_act",
				"doctype": None,
				"subject": level.figure,
				"team": None,
				"detail": f"{_format(level.figure, value)}, act level {_format(level.figure, level.act_at)}. "
				+ ACTIONS[level.figure],
			}
		)
	return alerts


def get_figure_values() -> dict[str, float | None]:
	"""Each Status figure now, by the rule its Status table uses. None when there is nothing to rate."""
	latest = _latest_month_end_state()
	return {
		"Profit or Loss per Month": _profit_or_loss(latest),
		"Free Credit Expiring in 30 Days (Share)": latest.free_expiring_share_percent if latest else None,
		"Payment Success": _payment_success(),
		"Failed Invoices": _failed_invoices(),
		"Overdue Invoices": frappe.db.count("Invoice", {"invoice_type": "Billable", "status": "Overdue"}),
	}


def _latest_month_end_state():
	rows = frappe.get_all(
		"Billing Month Snapshot",
		filters={"has_month_end_state": 1},
		fields=["mrr", "free_expiring_share_percent"],
		order_by="month desc",
		limit=1,
	)
	return rows[0] if rows else None


def _profit_or_loss(latest) -> float | None:
	"""MRR at the latest month end less the monthly cost of the bare metal in service.
	None before the first month end, as the Status table shows no status then."""
	if not latest:
		return None
	server = frappe.qb.DocType("Metal Server")
	metal_cost = (
		frappe.qb.from_(server).select(Sum(server.cost_per_month_inr)).where(server.status == "Active").run()
	)
	return flt(latest.mrr) - flt(metal_cost[0][0])


def _payment_success() -> float | None:
	"""Captured attempts as a percent of the captured and failed attempts of the last 30 days."""
	since = [">=", add_days(now_datetime(), -PAYMENT_SUCCESS_DAYS)]
	captured = frappe.db.count("Payment Attempt", {"status": "Captured", "creation": since})
	failed = frappe.db.count("Payment Attempt", {"status": "Failed", "creation": since})
	if not captured + failed:
		return None
	return 100 * captured / (captured + failed)


def _failed_invoices() -> int:
	"""Teams the billing run of the last closed month could not invoice."""
	last_month_end = get_last_day(add_months(get_first_day(now_datetime()), -1))
	return frappe.db.count("Billing Run Team", {"period_end": last_month_end, "outcome": "Failed"})


def _format(figure: str, value: float) -> str:
	if figure in PERCENT_FIGURES:
		return f"{flt(value, 1)}%"
	if figure in MONEY_FIGURES:
		return fmt_money(value, precision=0, currency="INR")
	return str(int(value))
