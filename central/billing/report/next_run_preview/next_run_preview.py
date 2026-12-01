# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import add_months, flt, format_date, format_datetime

from central.billing.projection import next_run
from central.billing.report._columns import column
from central.billing.report._currency import split_currency_columns
from central.billing.report._paging import first_rows

MONEY_FIELDS = ("projected_total", "to_charge")
# Worst first, so the rows that need a person come to the top.
ORDER = (
	next_run.WILL_FAIL,
	next_run.HELD,
	next_run.WILL_CHARGE,
	next_run.CREDIT_COVERS_IT,
	next_run.BELOW_MINIMUM,
	next_run.NOTHING_TO_BILL,
)
INDICATORS = {next_run.WILL_FAIL: "Red", next_run.HELD: "Orange", next_run.WILL_CHARGE: "Blue"}


def execute(filters: dict | None = None):
	"""What the next billing run does with each team's bill, from last night's dry run."""
	filters = filters or {}
	batch = _latest_batch()
	if not batch:
		return _columns(), [], _("No dry run yet. It runs every day at 05:00."), None, None

	rows = _rows(batch.name, filters.get("next_run"))
	columns = split_currency_columns(_columns(), rows, MONEY_FIELDS)
	summary = _summary(rows)
	rows, message = first_rows(rows, _message(batch))
	return columns, rows, message, None, summary


def _latest_batch():
	batches = frappe.get_all(
		"Billing Projection Batch",
		filters={"is_next_run": 1, "batch_state": ["in", ["Complete", "Partial"]]},
		fields=["name", "period_start", "completed_at", "batch_state", "sampled", "sample_size"],
		order_by="creation desc",
		limit=1,
	)
	return batches[0] if batches else None


def _rows(batch: str, outcome: str | None) -> list[dict]:
	conditions = {"batch": batch}
	if outcome:
		conditions["next_run"] = outcome
	rows = frappe.get_all(
		"Billing Projection Summary",
		filters=conditions,
		fields=[
			"team",
			"next_run",
			"next_run_reason",
			"projected_total",
			"to_charge",
			"settles_via",
			"paid_on_time",
			"currency",
		],
	)
	return sorted(rows, key=lambda row: (_rank(row.next_run), -flt(row.to_charge)))


def _rank(outcome: str | None) -> int:
	return ORDER.index(outcome) if outcome in ORDER else len(ORDER)


def _message(batch) -> str:
	text = _("Dry run at {0}, for the run on {1}.").format(
		format_datetime(batch.completed_at), format_date(add_months(batch.period_start, 1))
	)
	if batch.batch_state == "Partial":
		text += " " + _("It stopped before the end, so some teams are not listed.")
	if batch.sampled:
		text += " " + _("It covers a sample of {0} teams only.").format(batch.sample_size)
	return text


def _summary(rows: list) -> list[dict]:
	cards = [
		{
			"label": _(outcome),
			"value": sum(1 for row in rows if row.next_run == outcome),
			"datatype": "Int",
			"indicator": INDICATORS.get(outcome, "Grey"),
		}
		for outcome in ORDER[:4]
	]
	charged = {}
	for row in rows:
		if row.next_run == next_run.WILL_CHARGE:
			charged[row.currency] = charged.get(row.currency, 0.0) + flt(row.to_charge)
	for currency, amount in sorted(charged.items()):
		cards.append(
			{
				"label": _("To Charge ({0})").format(currency),
				"value": amount,
				"datatype": "Currency",
				"currency": currency,
			}
		)
	return cards


def _columns() -> list[dict]:
	return [
		column(_("Team"), "team", "Link", 170, options="Team"),
		column(_("Next Run"), "next_run", "Data", 130),
		column(_("Reason"), "next_run_reason", "Data", 280),
		column(_("Bill"), "projected_total", "Currency", 120, options="currency"),
		column(_("To Charge"), "to_charge", "Currency", 120, options="currency"),
		column(_("Pays With"), "settles_via", "Data", 120),
		column(_("Paid on Time"), "paid_on_time", "Data", 105),
		column(_("Currency"), "currency", "Link", 90, options="Currency"),
	]
