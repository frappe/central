# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import add_months, flt, get_first_day, getdate

from central.billing.report._columns import column, inr
from central.billing.report._economics import billing_month
from central.billing.report._paging import first_rows

FIELDS = (
	"team",
	"movement",
	"churn_reason",
	"segment",
	"is_counted_in_growth",
	"payer_state",
	"first_paid_month",
	"mrr_last_month",
	"mrr",
	"run_rate",
	"new_server_mrr",
	"removed_server_mrr",
	"upgrade_mrr",
	"downgrade_mrr",
	"billed",
	"cash_paid",
)
# Where each part of the run rate change comes from, as the chart shows it.
BRIDGE = {
	"new_server_mrr": 1,
	"upgrade_mrr": 1,
	"downgrade_mrr": -1,
	"removed_server_mrr": -1,
}


def execute(filters: dict | None = None):
	"""How each customer's MRR moved in one month, and why. MRR counts money only; the run rate counts list price."""
	filters = filters or {}
	start, _end = billing_month(filters)
	rows = _rows(start, filters)
	summary = _summary(rows)
	rows, message = first_rows(rows, _message(start))
	return _columns(), rows, message, _chart(rows), summary


def _rows(start, filters: dict) -> list[dict]:
	conditions = {"month": start}
	for field in ("movement", "segment"):
		if filters.get(field):
			conditions[field] = filters[field]
	rows = frappe.get_all("Customer Month", filters=conditions, fields=list(FIELDS))
	for row in rows:
		row["inr"] = "INR"
		row["change"] = flt(row.mrr) - flt(row.mrr_last_month)
	return sorted(rows, key=lambda row: abs(row["change"]), reverse=True)


def _message(start) -> str:
	this_month = get_first_day(getdate())
	month = start.strftime("%B %Y")
	if start == this_month:
		return _("Showing {0} so far. MRR is the state now.").format(month)
	if start == add_months(this_month, -1):
		return _("Showing {0}, the last closed month.").format(month)
	return _("Showing {0}.").format(month)


def net_revenue_retention(rows: list) -> float | None:
	"""MRR kept from the teams that had MRR at the start, upgrades and losses included, as a percent.

	Only teams counted in growth take part, so a few small teams do not swing it."""
	existing = [row for row in rows if row["is_counted_in_growth"] and flt(row["mrr_last_month"])]
	start = sum(flt(row["mrr_last_month"]) for row in existing)
	return flt(100 * sum(flt(row["mrr"]) for row in existing) / start, 1) if start else None


def _summary(rows: list) -> list[dict]:
	retention = net_revenue_retention(rows)
	cards = [
		{
			"label": _("MRR at Start"),
			"value": sum(flt(r["mrr_last_month"]) for r in rows),
			"datatype": "Currency",
		},
		{"label": _("MRR at End"), "value": sum(flt(r["mrr"]) for r in rows), "datatype": "Currency"},
		{
			"label": _("Run Rate at End"),
			"value": sum(flt(r["run_rate"]) for r in rows),
			"datatype": "Currency",
		},
		{"label": _("New Customers"), "value": _count(rows, "New"), "datatype": "Int"},
		{"label": _("Churned Customers"), "value": _count(rows, "Churned"), "datatype": "Int"},
		{
			"label": _("Net Revenue Retention"),
			"value": retention if retention is not None else _("Not enough history"),
			"datatype": "Percent" if retention is not None else "Data",
		},
	]
	return [{**card, "currency": "INR"} for card in cards]


def _count(rows: list, movement: str) -> int:
	return sum(1 for row in rows if row["movement"] == movement)


def _chart(rows: list) -> dict | None:
	if not rows:
		return None
	labels = [_("New Servers"), _("Upgrades"), _("Downgrades"), _("Removed Servers")]
	values = [sign * sum(flt(row[field]) for row in rows) for field, sign in BRIDGE.items()]
	return {
		"data": {"labels": labels, "datasets": [{"name": _("Run Rate Change"), "values": values}]},
		"type": "bar",
		"fieldtype": "Currency",
	}


def _columns() -> list[dict]:
	return [
		column(_("Team"), "team", "Link", 180, options="Team"),
		column(_("Movement"), "movement", "Data"),
		column(_("Churn Reason"), "churn_reason", "Data"),
		column(_("Customer Size"), "segment", "Data", 90),
		column(_("Payer State"), "payer_state", "Data", 120),
		inr(_("MRR Last Month"), "mrr_last_month"),
		inr(_("MRR"), "mrr"),
		inr(_("Change"), "change"),
		inr(_("Run Rate"), "run_rate"),
		inr(_("From New Servers"), "new_server_mrr"),
		inr(_("From Upgrades"), "upgrade_mrr"),
		inr(_("From Downgrades"), "downgrade_mrr"),
		inr(_("From Removed Servers"), "removed_server_mrr"),
		column(_("First Paid Month"), "first_paid_month", "Date"),
		inr(_("Billed"), "billed"),
		inr(_("Cash Paid"), "cash_paid"),
		column(_("Counted in Growth"), "is_counted_in_growth", "Check", 90),
		column(_("Currency"), "inr", "Link", 0, options="Currency", hidden=1),
	]
