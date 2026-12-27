# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Metered usage for a period that has not happened yet.

Fixed charges project into a future month for free: the rate is locked on the
subscription's change row and the days are arithmetic, so the existing line engine
answers a September question in August without being told anything new.

Metering cannot. `metered_line_items_for_clusters` selects `Usage Month` and `Usage Rollup` rows *within
the period*, and a future month has none — so left alone it returns an empty list and
the projection quietly loses every metered charge. That failure is worse than a
missing feature: it understates the bill, which is the direction that reassures, and a
fixed-only invoice looks exactly like a complete one on screen.

So usage is inferred, and the inference is labelled. Nothing here re-implements
pricing — allowance, live-vs-grandfathered rates, prepaid-pack exclusion and the
unpriced-overage guard all live in `metering`, and this drives that same code over a
window that *did* happen, then scales the result.
"""

import datetime

import frappe

from central.billing.projection.basis import ESTIMATED, MEASURED, mark
from central.billing.revenue import waivers
from central.billing.revenue.metering import USAGE_MONTH, metered_line_items_for_clusters

TRAILING_MONTHS = 3

# Identity of a metered line across periods, which trailing history merges on. A usage month and a reported
# total of one meter cover different days, so a meter that changed source stays one line for each source.
_KEY = ("subscription_resource", "resource_type", "dimension", "cluster", "unit", "usage_source")


def metered_lines(team: str, clusters, period_start, period_end, today=None) -> list[dict]:
	"""The period's metered lines, measured where usage has landed and estimated where
	it has not.

	Three cases, and which one applies is decided by the calendar rather than by a flag:
	a closed period is entirely fact; a period in flight is scaled from what has landed
	so far; a period that has not started is inferred from the trailing window.
	"""
	today = frappe.utils.getdate(today or frappe.utils.nowdate())
	start = frappe.utils.getdate(period_start)
	end = frappe.utils.getdate(period_end)

	if end < today:
		return mark(metered_line_items_for_clusters(team, clusters, start, end, explain=True), MEASURED)

	days = _LineDays(team, start, end, today)
	if start <= today:
		landed = metered_line_items_for_clusters(team, clusters, start, end, explain=True)
		return _scaled(landed, days)

	return _from_trailing(team, clusters, start, days)


class _LineDays:
	"""The days of the period that a line's usage covers, less the days an incident waiver takes off its subscription.

	The line's `usage_source`, which metering sets in explain mode, tells the two kinds apart. A usage month
	bills its part from the first day of the period, the day after a cut. A reported total has no days and
	bills on the month-end invoice, so it covers the days from the first of the month and no waiver takes a
	day off it."""

	def __init__(self, team: str, start, end, today):
		self.start, self.end, self.today = start, end, today
		self.month_start = frappe.utils.get_first_day(start)
		self.subscriptions = _meter_subscriptions(team, self.month_start)
		self.waived = waivers.waived_dates(team, start, end)

	def get_elapsed_and_total(self, line: dict) -> tuple[int, int]:
		"""The days up to today that the line's landed usage covers, and the days its period has."""
		first, left_out = self._get_first_day_and_left_out(line)
		return _count(first, self.today, left_out), _count(first, self.end, left_out)

	def get_share(self, line: dict) -> float:
		"""The part of a whole month of the line's usage that the period bills."""
		first, left_out = self._get_first_day_and_left_out(line)
		month_days = _count(self.month_start, frappe.utils.get_last_day(self.start))
		return _count(first, self.end, left_out) / month_days

	def _get_first_day_and_left_out(self, line: dict) -> tuple[datetime.date, set]:
		"""The first day that the line's usage covers, and the days that it leaves out."""
		if line["usage_source"] != USAGE_MONTH:
			return self.month_start, frozenset()
		subscription = self.subscriptions.get(_meter_key(line))
		return self.start, self.waived.get(subscription, set())


def _meter_subscriptions(team: str, month_start) -> dict[tuple, str | None]:
	"""The subscription each meter of the team bills its next part under: the one of its latest usage month part.

	The parts come from the trailing window and this month, oldest first, so a later part replaces an earlier one."""
	part, subscription = frappe.qb.DocType("Usage Month"), frappe.qb.DocType("Subscription")
	rows = (
		frappe.qb.from_(part)
		.join(subscription)
		.on(subscription.name == part.subscription)
		.select(part.resource_id, part.resource_type, part.dimension, part.subscription)
		.where(part.team == team)
		.where(part.month.between(frappe.utils.add_months(month_start, -TRAILING_MONTHS), month_start))
		.orderby(part.month)
		.orderby(part.from_day)
		# A cut starts the part of every subscription on the same day. The age of the subscription breaks the tie,
		# because a late report can write the part of an old subscription last.
		.orderby(subscription.creation)
	).run(as_dict=True)
	return {(row.resource_id, row.resource_type, row.dimension or ""): row.subscription for row in rows}


def _meter_key(line: dict) -> tuple:
	return (line.get("subscription_resource"), line.get("resource_type"), line.get("dimension") or "")


def _count(first, last, left_out: set = frozenset()) -> int:
	"""The days from `first` to `last`, both included, that are not in `left_out`."""
	days = (last - first).days + 1
	return max(0, days - sum(1 for day in left_out if first <= day <= last))


def _scaled(lines: list[dict], days: _LineDays) -> list[dict]:
	"""Project the usage that has landed across the rest of the period.

	The result is an estimate even when the arithmetic is exact, because the days it
	covers have not happened — a customer who doubles their traffic tomorrow makes this
	wrong, and the label is what says so. A line with no day of usage yet has nothing to scale.
	"""
	out = []
	for line in lines:
		elapsed, total = days.get_elapsed_and_total(line)
		if elapsed > 0:
			out.append(_scaled_line(line, elapsed, total))
	return out


def _scaled_line(line: dict, elapsed: int, total: int) -> dict:
	factor = total / elapsed
	projected = dict(line)
	projected["quantity"] = frappe.utils.flt(line.get("quantity") * factor, 4)
	projected["amount"] = frappe.utils.flt(line.get("amount") * factor, 2)
	projected["basis"] = ESTIMATED
	projected["estimated_from"] = f"run rate over {elapsed} of {total} days"
	projected["derivation"] = {
		"mode": "Estimated",
		"why": "the month is part elapsed, so what has landed is projected across it",
		"observed_amount": frappe.utils.flt(line.get("amount"), 2),
		"elapsed_days": elapsed,
		"period_days": total,
		"arithmetic": f"{frappe.utils.flt(line.get('amount'), 2)} × {total} ÷ {elapsed}",
		"measured_basis": line.get("derivation"),
	}
	return projected


def _window(period_start, months: int = TRAILING_MONTHS):
	"""The whole months immediately before the period being projected."""
	end = frappe.utils.add_days(frappe.utils.get_first_day(period_start), -1)
	start = frappe.utils.get_first_day(frappe.utils.add_months(end, -(months - 1)))
	return start, end


def _from_trailing(
	team: str, clusters, period_start, days: _LineDays, months: int = TRAILING_MONTHS
) -> list[dict]:
	"""Average the trailing window's real, priced metered lines into one projected month, then take the period's share of it.

	A usage month gets the share of the period's days that no waiver takes off. A reported total gets the share
	from the first of the month to the period end, which is all of it when the period ends on the last day of the month.
	A meter that changed source in the window gives one averaged line for each source, and each line takes its own share.

	Averaging *amounts* rather than quantities is deliberate: the allowance is monthly, so
	each historical month has already had its own allowance applied by the real pricing
	path. Averaging raw quantity and deducting a single allowance would forgive usage the
	customer was actually billed for.
	"""
	start, end = _window(period_start, months)
	history = metered_line_items_for_clusters(team, clusters, start, end, explain=True)
	if not history:
		# No history is not zero usage — it is silence. Projecting a zero line would
		# assert something we do not know, so nothing is projected for this resource.
		return []

	merged: dict = {}
	observed: dict = {}
	measured_basis: dict = {}
	for line in history:
		key = tuple(line.get(f) for f in _KEY)
		measured_basis.setdefault(key, line.get("derivation"))
		agg = merged.setdefault(key, {**line, "quantity": 0.0, "amount": 0.0})
		agg["quantity"] += frappe.utils.flt(line.get("quantity"))
		agg["amount"] += frappe.utils.flt(line.get("amount"))
		observed[key] = observed.get(key, 0.0) + frappe.utils.flt(line.get("amount"))

	out = []
	for key, line in merged.items():
		share = days.get_share(line)
		line["quantity"] = frappe.utils.flt(line["quantity"] / months * share, 4)
		line["amount"] = frappe.utils.flt(line["amount"] / months * share, 2)
		line["basis"] = ESTIMATED
		line["estimated_from"] = f"{months}-month average to {end}"
		line["derivation"] = {
			"mode": "Estimated",
			"why": "the period has not started, so usage is inferred from what did happen",
			"window_from": str(start),
			"window_to": str(end),
			"months": months,
			"observed_total": frappe.utils.flt(observed[key], 2),
			"period_share": frappe.utils.flt(share, 4),
			"arithmetic": f"{frappe.utils.flt(observed[key], 2)} ÷ {months} × {frappe.utils.flt(share, 4)}",
			# Keep how the underlying usage was priced. Estimating the *quantity* does not
			# change where the *rate* comes from, and dropping it would make a live-priced
			# family look grandfathered — reporting that a price change misses usage it
			# actually reaches.
			"measured_basis": measured_basis.get(key),
			"rate_source": (measured_basis.get(key) or {}).get("rate_source"),
		}
		out.append(line)
	return out
