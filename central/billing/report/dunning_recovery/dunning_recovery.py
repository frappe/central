# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Of the invoices that went overdue, how many did we eventually collect.

Read off the billing event stream: an invoice enters dunning when it moves to
Overdue. Only transitions recorded on the stream are visible here, so months before
it existed read as empty.
"""

import frappe
from frappe import _
from frappe.utils import flt, get_last_day

from central.billing.doctype.billing_run_team.billing_run_team import FAILED
from central.billing.doctype.invoice.invoice import (
	CANCELLED,
	is_cut_before_month_end,
	is_paid_at_zero,
	live_filters,
)

RECOVERED = "recovered"
WAIVED = "waived"


def execute(filters: dict | None = None):
	filters = filters or {}
	overdue = _overdue_invoices(filters)
	rows = _by_month(overdue, _period_results(list(overdue)))
	return _columns(), rows, _message(rows), _chart(rows), _summary(rows)


def _overdue_invoices(filters: dict) -> dict[str, str]:
	"""When each invoice in the window first went overdue.

	The window picks the invoices that entered dunning. Whether they were recovered is
	then asked without a date bound, because a December overdue settled in January is
	still a recovery.
	"""
	conditions = [["subject_doctype", "=", "Invoice"], ["to_state", "=", "Overdue"]]
	if filters.get("from_date"):
		conditions.append(["occurred_at", ">=", filters["from_date"]])
	if filters.get("to_date"):
		conditions.append(["occurred_at", "<", frappe.utils.add_days(filters["to_date"], 1)])

	overdue: dict[str, str] = {}
	for e in frappe.get_all(
		"Billing Event",
		filters=conditions,
		fields=["subject", "occurred_at"],
		order_by="occurred_at asc",
		limit_page_length=0,
	):
		overdue.setdefault(e.subject, e.occurred_at)
	return overdue


def _period_results(invoices: list[str]) -> dict[str, str]:
	"""How each overdue invoice ended, read from the live invoice that bills its days.

	1. The live invoice is the Billable invoice of the same team, not cancelled, whose period holds the
	   overdue invoice's period: the overdue invoice itself, the invoice that reissued it, or the month-end
	   invoice that bills the days of a cancelled cut again.
	2. Waived: the live invoice is Waived, as for an internal team.
	3. Recovered: the live invoice is Paid with a total above 0.
	4. Waived: the live invoice is Paid with a total of 0, as after an incident waiver.
	5. Still owed: no live invoice holds the period yet, because the cancel of a cut gave the days back and the
	   run has not drafted the month-end invoice that bills them.
	6. Waived: no live invoice holds the period, as when the cancel forgave its days. The team owes
	   nothing on it.
	An invoice with no result is still owed."""
	overdue = _invoice_periods(invoices)
	if not overdue:
		return {}
	live = _live_invoices(overdue)
	drafted = _drafted_month_ends(overdue)
	results = {
		row.name: _result(row, _holding_invoice(live.get(row.team, []), row), drafted) for row in overdue
	}
	return {invoice: result for invoice, result in results.items() if result}


def _result(overdue: frappe._dict, live: frappe._dict | None, drafted: set) -> str | None:
	"""How an overdue invoice ended, from the live invoice of its days, or None while the team still owes it."""
	if not live:
		return None if _is_given_back_until_draft(overdue, drafted) else WAIVED
	if live.status == "Waived" or is_paid_at_zero(live):
		return WAIVED
	return RECOVERED if live.status == "Paid" else None


def _is_given_back_until_draft(overdue: frappe._dict, drafted: set) -> bool:
	"""Whether a cancelled cut gave its days back and the run has not drafted the month-end invoice that bills them.

	This follows rules 1 and 3 of `Invoice.is_cut_in_open_month`: a failed draft does not count, because the run drafts again."""
	# A clear Days Forgiven alone does not mean a later invoice bills the days: a reissue with nothing to bill clears it too.
	return (
		overdue.status == CANCELLED
		and not overdue.days_forgiven
		and is_cut_before_month_end(overdue)
		and (overdue.team, get_last_day(overdue.period_end)) not in drafted
	)


def _drafted_month_ends(overdue: list[frappe._dict]) -> set[tuple]:
	"""The (team, last day of the month) pairs the run drafted, as `billing_run_team.drafted_month_ends` counts them."""
	# The run makes no row for a team with no subscription, so its month stays open, as in `Invoice.is_cut_in_open_month`.
	return set(
		frappe.get_all(
			"Billing Run Team",
			filters={
				"team": ["in", list({row.team for row in overdue})],
				"period_end": ["in", list({get_last_day(row.period_end) for row in overdue})],
				"outcome": ["!=", FAILED],
			},
			fields=["team", "period_end"],
			as_list=True,
		)
	)


def _invoice_periods(invoices: list[str]) -> list[frappe._dict]:
	if not invoices:
		return []
	return frappe.get_all(
		"Invoice",
		filters={"name": ["in", invoices]},
		fields=["name", "team", "status", "days_forgiven", "period_start", "period_end"],
	)


def _live_invoices(overdue: list[frappe._dict]) -> dict[str, list[frappe._dict]]:
	"""The live invoices of the overdue invoices' teams in their date span, per team."""
	live: dict[str, list[frappe._dict]] = {}
	for row in frappe.get_all(
		"Invoice",
		filters=[
			*live_filters(),
			["team", "in", list({row.team for row in overdue})],
			["period_start", "<=", max(row.period_end for row in overdue)],
			["period_end", ">=", min(row.period_start for row in overdue)],
		],
		fields=["team", "period_start", "period_end", "status", "total"],
	):
		live.setdefault(row.team, []).append(row)
	return live


def _holding_invoice(candidates: list[frappe._dict], overdue: frappe._dict) -> frappe._dict | None:
	# Live invoices never share a day, so at most one holds the overdue invoice's period.
	return next(
		(
			row
			for row in candidates
			if row.period_start <= overdue.period_start and row.period_end >= overdue.period_end
		),
		None,
	)


def _by_month(overdue: dict, results: dict) -> list[dict]:
	buckets: dict[str, dict] = {}
	for invoice, when in overdue.items():
		month = frappe.utils.getdate(when).strftime("%Y-%m")
		bucket = buckets.setdefault(month, {"month": month, "went_overdue": 0, RECOVERED: 0, WAIVED: 0})
		bucket["went_overdue"] += 1
		if invoice in results:
			bucket[results[invoice]] += 1

	rows = []
	for month in sorted(buckets, reverse=True):
		b = buckets[month]
		b["still_owed"] = b["went_overdue"] - b[RECOVERED] - b[WAIVED]
		b["recovery_rate"] = _recovery_rate(b["went_overdue"], b[RECOVERED], b[WAIVED])
		rows.append(b)
	return rows


def _recovery_rate(went_overdue: int, recovered: int, waived: int) -> float | None:
	"""Recovered over the overdue invoices less the waived ones, or None when every one was waived.

	A waived invoice asked the team for nothing in the end, so it says nothing about how well we collect."""
	to_collect = went_overdue - waived
	return flt(recovered / to_collect * 100, 2) if to_collect else None


def _columns() -> list[dict]:
	return [
		{"label": _("Month"), "fieldname": "month", "fieldtype": "Data", "width": 110},
		{"label": _("Went Overdue"), "fieldname": "went_overdue", "fieldtype": "Int", "width": 130},
		{"label": _("Recovered"), "fieldname": "recovered", "fieldtype": "Int", "width": 110},
		{"label": _("Waived"), "fieldname": "waived", "fieldtype": "Int", "width": 100},
		{"label": _("Still Owed"), "fieldname": "still_owed", "fieldtype": "Int", "width": 110},
		{"label": _("Recovery Rate"), "fieldname": "recovery_rate", "fieldtype": "Percent", "width": 130},
	]


def _message(rows: list[dict]) -> str | None:
	if not rows:
		return _("No invoice went overdue in this window.")
	return _(
		"An overdue invoice follows the live invoice that bills its days: Recovered once it is paid, Waived when the team owes nothing on it. The recovery rate leaves out Waived."
	)


def _chart(rows: list[dict]) -> dict | None:
	# A month with every overdue invoice waived has no rate, so it has no point.
	ordered = [r for r in reversed(rows) if r["recovery_rate"] is not None]
	if not ordered:
		return None
	return {
		"data": {
			"labels": [r["month"] for r in ordered],
			"datasets": [{"name": _("Recovery rate"), "values": [r["recovery_rate"] for r in ordered]}],
		},
		"type": "line",
	}


def _summary(rows: list[dict]) -> list[dict]:
	overdue = sum(r["went_overdue"] for r in rows)
	recovered = sum(r[RECOVERED] for r in rows)
	waived = sum(r[WAIVED] for r in rows)
	rate = _recovery_rate(overdue, recovered, waived)
	return [
		{"label": _("Went Overdue"), "value": overdue, "datatype": "Int"},
		{"label": _("Recovered"), "value": recovered, "datatype": "Int", "indicator": "green"},
		{"label": _("Waived"), "value": waived, "datatype": "Int", "indicator": "blue"},
		{
			"label": _("Recovery Rate"),
			"value": rate,
			"datatype": "Percent",
			"indicator": _rate_indicator(rate),
		},
	]


def _rate_indicator(rate: float | None) -> str | None:
	if rate is None:
		return None
	return "green" if rate >= 70 else "orange" if rate >= 40 else "red"
