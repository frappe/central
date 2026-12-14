# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from collections import Counter, defaultdict

import frappe
from frappe import _
from frappe.query_builder.functions import Count, Sum
from frappe.utils import add_days, add_months, flt, fmt_money, get_first_day, get_last_day, getdate
from frappe.utils.translations import N_

from central.billing.doctype.billing_month_snapshot.billing_month_snapshot import DOCTYPE, FREEZE_DAY
from central.billing.projection import next_run
from central.billing.report.customer_growth.customer_growth import net_revenue_retention
from central.billing.report.next_run_preview.next_run_preview import latest_batch

ACT = N_("Act")
WATCH = N_("Watch")
# Threshold figure -> snapshot field. Stuck Webhooks has no month value, so the post leaves it out.
FIGURE_FIELDS = {
	"Overdue Invoices": "overdue_invoices",
	"Failed Invoices": "failed_invoices",
	"Payment Success": "payment_success_percent",
	"Free Credit Expiring in 30 Days (Share)": "free_expiring_share_percent",
	"Profit or Loss per Month": "actual_margin",
}
PERCENT_FIELDS = {"payment_success_percent", "free_expiring_share_percent"}
MONEY_FIELDS = {"actual_margin"}
# Fields that come from the month-end state, not from the month's invoices.
STATE_FIELDS = {"overdue_invoices", "free_expiring_share_percent", "actual_margin"}
TOP_MOVERS = 3


def money_update(month) -> str:
	"""The monthly money post for leadership, in Markdown, from the snapshot of a month that has ended.

	It reads only. After the month freezes, every section but the next run gives the same text."""
	snapshot = ended_snapshot(month)
	previous = _snapshot_or_none(add_months(snapshot.month, -1))
	movers = frappe.get_all(
		"Customer Month",
		filters={"month": snapshot.month},
		fields=["team", "movement", "churn_reason", "mrr", "mrr_last_month", "is_counted_in_growth"],
	)
	sections = (
		_header(snapshot),
		_the_month(snapshot, previous),
		_needs_attention(snapshot),
		_customers(snapshot, movers),
		_credit(snapshot),
		_next_run(),
	)
	return "\n\n".join(sections)


def ended_snapshot(month):
	"""The snapshot of `month`, refused for a month that has not ended or has no month figures yet."""
	month = get_first_day(month)
	if month >= get_first_day(getdate()):
		frappe.throw(_("{0} has not ended, so it has no money update.").format(_month_name(month)))
	snapshot = _snapshot_or_none(month)
	if not snapshot or not snapshot.has_month_figures:
		frappe.throw(
			_("{0} has no month figures yet. The snapshot job writes them every day.").format(
				_month_name(month)
			)
		)
	return snapshot


def rating(value: float, level) -> str | None:
	"""Act, Watch, or None for OK. The same rule as the Status tables in the Billing dashboards."""
	if _is_past(value, level.act_at, level.better):
		return ACT
	return WATCH if _is_past(value, level.watch_at, level.better) else None


def _is_past(value: float, limit: float, better: str) -> bool:
	return value < flt(limit) if better == "Higher" else value >= flt(limit)


def _header(snapshot) -> str:
	if snapshot.month_closed_on:
		status = _("Closed on {0}.").format(_long_date(snapshot.month_closed_on))
	else:
		status = _("Draft. The figures can change until {0}.").format(_long_date(_closes_on(snapshot)))
	note = _("In INR. USD counts at the rate of {0}.").format(_month_name(snapshot.month))
	if snapshot.unpriced_usd:
		note += " " + _("Some USD had no rate and counts as 0.")
	return "# {0}\n\n{1} {2}".format(_("Money Update: {0}").format(_month_name(snapshot.month)), status, note)


def _the_month(snapshot, previous) -> str:
	billed = _("Billed {0}, cash collected {1}").format(_inr(snapshot.billed), _inr(snapshot.cash_collected))
	mrr = _("MRR at month end {0}, run rate at list price {1}").format(
		_inr(snapshot.mrr), _inr(snapshot.run_rate)
	)
	if previous and previous.has_month_figures:
		billed += " " + _("({0}: {1} and {2})").format(
			_month_name(previous.month, "%B"), _inr(previous.billed), _inr(previous.cash_collected)
		)
	if previous and previous.has_month_end_state:
		mrr += " " + _("({0}: {1})").format(_month_name(previous.month, "%B"), _inr(previous.mrr))
	return _section(
		_("The month"),
		[
			billed,
			_("Free credit paid {0} of the bills").format(_inr(snapshot.paid_by_free_credit)),
			mrr,
			_("Bare metal cost {0} a month, of which idle {1}").format(
				_inr(snapshot.metal_cost), _inr(snapshot.idle_cost)
			),
		],
	)


def _needs_attention(snapshot) -> str:
	"""Act lines first, then Watch. A figure that is OK or has no value is left out."""
	rated = []
	for level in frappe.get_cached_doc("Billing Settings").figure_thresholds:
		value = _figure_value(snapshot, FIGURE_FIELDS.get(level.figure))
		status = rating(value, level) if value is not None else None
		if status:
			rated.append((status, _attention_line(level, status, value)))
	rated.sort(key=lambda item: item[0] != ACT)
	return _section(_("Needs attention"), [line for _status, line in rated] or [_("All figures are OK.")])


def _figure_value(snapshot, field: str | None) -> float | None:
	if not field or not _has_value(snapshot, field):
		return None
	return flt(snapshot.get(field))


def _has_value(snapshot, field: str) -> bool:
	if field in STATE_FIELDS:
		return bool(snapshot.has_month_end_state)
	if field == "payment_success_percent":
		# The snapshot stores 0 for a month with no attempts, and 0 must not read as all failed.
		return _has_payment_attempts(snapshot.month)
	return True


def _has_payment_attempts(month) -> bool:
	window = [month, add_days(get_last_day(month), 1)]
	return bool(frappe.db.exists("Payment Attempt", {"initiated_at": ["between", window]}))


def _attention_line(level, status: str, value: float) -> str:
	limit = level.act_at if status == ACT else level.watch_at
	return _("**{0}** {1}: {2} ({0} at {3})").format(
		_(status), _(level.figure), format_figure(level.figure, value), format_figure(level.figure, limit)
	)


def _customers(snapshot, movers: list) -> str:
	new = [row for row in movers if row.movement == "New"]
	churned = [row for row in movers if row.movement == "Churned"]
	lines = [
		_("{0} new, {1} churned{2}").format(len(new), len(churned), _churn_reasons(churned)),
		*_largest_movers(movers),
		_retention(movers),
		_("{0} teams pay with money, {1} owe, {2} are not charged yet, {3} have free credit only").format(
			snapshot.teams_paying,
			snapshot.teams_owing,
			snapshot.teams_not_charged_yet,
			snapshot.teams_free_credit_only,
		),
	]
	return _section(_("Customers"), lines)


def _largest_movers(movers: list) -> list[str]:
	"""The largest new customers and the largest losses by MRR, with team titles."""
	new = sorted((row for row in movers if row.movement == "New"), key=lambda row: -flt(row.mrr))
	losses = sorted((row for row in movers if _change(row) < 0), key=_change)
	titles = _team_titles([row.team for row in new[:TOP_MOVERS] + losses[:TOP_MOVERS]])

	lines = []
	if new:
		lines.append(_("Largest new: {0}").format(_movers(new, titles, lambda row: flt(row.mrr))))
	if losses:
		lines.append(_("Largest losses: {0}").format(_movers(losses, titles, _change)))
	return lines


def _change(row) -> float:
	return flt(row.mrr) - flt(row.mrr_last_month)


def _churn_reasons(churned: list) -> str:
	if not churned:
		return ""
	reasons = Counter(row.churn_reason or N_("No Reason") for row in churned)
	return " ({0})".format(", ".join(f"{_(reason)} {count}" for reason, count in sorted(reasons.items())))


def _movers(rows: list, titles: dict, amount) -> str:
	return ", ".join(f"{titles.get(row.team) or row.team} {_inr(amount(row))}" for row in rows[:TOP_MOVERS])


def _team_titles(teams: list) -> dict:
	if not teams:
		return {}
	return dict(
		frappe.get_all("Team", filters={"name": ["in", teams]}, fields=["name", "team_name"], as_list=True)
	)


def _retention(movers: list) -> str:
	retention = net_revenue_retention(movers)
	if retention is None:
		return _("Net revenue retention: not enough history yet")
	return _("Net revenue retention {0}%").format(retention)


def _credit(snapshot) -> str:
	return _section(
		_("Credit"),
		[
			_("Free credit left {0} across {1} teams. Bought credit left {2}").format(
				_inr(snapshot.free_credit_left),
				snapshot.teams_on_free_credit,
				_inr(snapshot.bought_credit_left),
			)
		],
	)


def _next_run() -> str:
	"""The latest dry run, in each currency. It is the dry run of the day, not a frozen figure."""
	batch = latest_batch()
	if not batch:
		return _section(_("Next run"), [_("No dry run yet. It runs every day at 05:00.")])

	outcomes = _outcomes(batch.name)
	lines = [_charge_line(outcomes[next_run.WILL_CHARGE])]
	for outcome in (next_run.WILL_FAIL, next_run.HELD):
		if outcomes[outcome]["teams"]:
			lines.append(_reason_line(outcome, outcomes[outcome]))
	if batch.sampled:
		lines.append(_("From a sample of {0} teams.").format(batch.sample_size))
	heading = _("Next run: {0}").format(_long_date(add_months(batch.period_start, 1)))
	return _section(heading, lines)


def _outcomes(batch: str) -> dict:
	"""Team count, amount per currency and team count per reason, for each next run outcome."""
	summary = frappe.qb.DocType("Billing Projection Summary")
	rows = (
		frappe.qb.from_(summary)
		.select(
			summary.next_run,
			summary.next_run_reason,
			summary.currency,
			Count("*").as_("teams"),
			Sum(summary.to_charge).as_("to_charge"),
		)
		.where(summary.batch == batch)
		.groupby(summary.next_run, summary.next_run_reason, summary.currency)
		.run(as_dict=True)
	)
	outcomes = defaultdict(lambda: {"teams": 0, "amounts": defaultdict(float), "reasons": Counter()})
	for row in rows:
		outcome = outcomes[row.next_run]
		outcome["teams"] += row.teams
		outcome["amounts"][row.currency] += flt(row.to_charge)
		outcome["reasons"][row.next_run_reason or _(row.next_run)] += row.teams
	return outcomes


def _charge_line(charge: dict) -> str:
	amounts = [fmt_money(amount, 2, currency) for currency, amount in sorted(charge["amounts"].items())]
	if not amounts:
		return _("Nothing to charge")
	return _("Will charge {0} ({1})").format(" and ".join(amounts), _teams(charge["teams"]))


def _reason_line(outcome: str, details: dict) -> str:
	reasons = "; ".join(
		reason.rstrip(".") + (f" ({count})" if count > 1 else "")
		for reason, count in details["reasons"].most_common()
	)
	return _("{0}: {1}. {2}").format(_(outcome), _teams(details["teams"]), reasons)


def _teams(count: int) -> str:
	return _("1 team") if count == 1 else _("{0} teams").format(count)


def _section(heading: str, lines: list[str]) -> str:
	return "## {0}\n\n{1}".format(heading, "\n".join(f"- {line}" for line in lines))


def format_figure(figure: str, value) -> str:
	"""A threshold figure's value, as the money update and the operator alerts show it."""
	field = FIGURE_FIELDS[figure]
	if field in PERCENT_FIELDS:
		return f"{flt(value, 1)}%"
	if field in MONEY_FIELDS:
		return _inr(value)
	return str(int(flt(value)))


def _inr(amount) -> str:
	return fmt_money(flt(amount), 0, "INR")


def _month_name(month, pattern: str = "%B %Y") -> str:
	return getdate(month).strftime(pattern)


def _long_date(date) -> str:
	date = getdate(date)
	return f"{date.day} {date:%B %Y}"


def _closes_on(snapshot):
	return add_days(add_months(snapshot.month, 1), FREEZE_DAY - 1)


def _snapshot_or_none(month):
	name = str(get_first_day(month))
	return frappe.get_doc(DOCTYPE, name) if frappe.db.exists(DOCTYPE, name) else None
