# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import add_days, add_months, get_first_day, get_last_day, getdate, now_datetime

from central.billing.platform.jobs import each_isolated
from central.billing.report import _month_figures as figures
from central.billing.report._customer_growth import size_limits
from central.billing.report._economics import BilledMonth
from central.billing.report._inventory import FREE_CREDITS, INTERNAL, PAID, TRIAL, Inventory
from central.billing.report._mrr import mrr_now, payer_split, run_rates_at
from central.billing.revenue.tax import internal_teams

DOCTYPE = "Billing Month Snapshot"
# Late payments of a month's invoices count until this day of the next month.
FREEZE_DAY = 10

# Each map is figure key -> snapshot field.
HEADLINE_FIELDS = {
	key: key
	for key in (
		"billed",
		"cash_collected",
		"advance_applied",
		"paid_by_free_credit",
		"held",
		"held_invoices",
		"waived",
		"waived_internal",
		"incident_waived",
		"unpriced_usd",
	)
}
CUSTOMER_FIELDS = {
	"paying": "paying_customers",
	"first_payments": "first_payments",
	"failed_invoices": "failed_invoices",
	"payment_success_percent": "payment_success_percent",
	"top_customers_share_percent": "top_customers_share_percent",
}
CREDIT_FIELDS = {
	"bought_left": "bought_credit_left",
	"free_left": "free_credit_left",
	"free_expiring_in_30_days": "free_expiring_in_30_days",
	"free_expiring_in_60_days": "free_expiring_in_60_days",
	"teams_on_free_credit": "teams_on_free_credit",
}
MARGIN_FIELDS = {
	"customers_who_pay": "customers_who_pay",
	"metal_cost": "metal_cost",
	"idle_cost": "idle_cost",
	"list_value": "list_value",
	"revenue": "paying_list_value",
	"margin_at_list": "margin_at_list",
	"actual_margin": "actual_margin",
}


FUNDING_COST_FIELDS = {
	PAID: "cost_paying_customers",
	FREE_CREDITS: "cost_not_paying_yet",
	TRIAL: "cost_free_trials",
	INTERNAL: "cost_our_own_teams",
}


class BillingMonthSnapshot(Document):
	pass


def record_snapshots() -> None:
	"""Daily job: record this month's state, then the figures of the last closed month until they freeze."""
	this_month = get_first_day(getdate())
	work = {this_month: record_month_end_state, add_months(this_month, -1): record_month_figures}
	each_isolated(DOCTYPE, DOCTYPE, list(work), lambda month: work[month](month))


def record_month_end_state(month) -> None:
	"""Overwrite the month-end state of `month` with the state now. The last write in the month is its end."""
	internal = internal_teams()
	margins = figures.margins(Inventory())
	state = {
		**mrr_now(internal),
		"with_payment_method": figures.teams_with_a_payment_method(internal),
		**figures.collections(),
		**_renamed(figures.credit(internal), CREDIT_FIELDS),
		**_renamed(margins, MARGIN_FIELDS),
		**_bare_metal_users(margins["by_funding"]),
		**size_limit_fields(month, internal),
		**figures.money_movements(month, get_last_day(month), internal),
		"has_month_end_state": 1,
	}
	state["free_expiring_share_percent"] = _share(
		state["free_expiring_in_30_days"], state["free_credit_left"]
	)
	_save(_snapshot(month), state)


def record_month_figures(month) -> None:
	"""Write the figures of the invoices of `month`. They freeze on the 10th of the next month."""
	snapshot = _snapshot(month)
	if snapshot.month_closed_on:
		return

	billed = BilledMonth({"month": snapshot.month})
	internal = internal_teams()
	invoices = figures.month_invoices(billed.start)
	values = {
		**_renamed(figures.headline(billed, invoices, internal), HEADLINE_FIELDS),
		**_renamed(figures.customers(billed, invoices, internal), CUSTOMER_FIELDS),
		**figures.money_movements(billed.start, billed.end, internal),
		"has_month_figures": 1,
	}
	if getdate() >= add_days(add_months(billed.start, 1), FREEZE_DAY - 1):
		values["month_closed_on"] = getdate()
	_save(snapshot, values)


def set_mrr_from_customer_months(month) -> None:
	"""A closed month's snapshot takes its MRR and payer split from its Customer Month rows."""
	if not frappe.db.exists(DOCTYPE, {"month": month, "has_month_end_state": 1}):
		return
	rows = frappe.get_all(
		"Customer Month",
		filters={"month": month, "run_rate": [">", 0]},
		fields=["run_rate", "mrr", "payer_state"],
		as_list=True,
	)
	frappe.db.set_value(DOCTYPE, str(month), payer_split(rows), update_modified=False)


def _bare_metal_users(by_funding: dict) -> dict:
	"""The bare metal cost each funding class holds, and our own teams' servers at list price."""
	return {
		**{field: by_funding[funding]["cost"] for funding, field in FUNDING_COST_FIELDS.items()},
		"internal_list_value": by_funding[INTERNAL]["list_value"],
	}


def size_limit_fields(month, internal: set, at=None) -> dict:
	"""Where Medium and Large customers start, from the run rates at `at`, or now."""
	limits = size_limits(run_rates_at(month, at), internal) or (0, 0)
	return {"medium_customer_from": limits[0], "large_customer_from": limits[1]}


def _share(part: float, whole: float) -> float | None:
	return 100 * part / whole if whole else None


def _renamed(values: dict, fields: dict) -> dict:
	return {field: values[key] for key, field in fields.items()}


def _snapshot(month) -> Document:
	month = get_first_day(month)
	if frappe.db.exists(DOCTYPE, str(month)):
		return frappe.get_doc(DOCTYPE, str(month))
	return frappe.new_doc(DOCTYPE, month=month)


def _save(snapshot: Document, values: dict) -> None:
	snapshot.update({**values, "recorded_at": now_datetime()})
	# Only this job writes a snapshot: no role can create or edit one.
	snapshot.save(ignore_permissions=True)
