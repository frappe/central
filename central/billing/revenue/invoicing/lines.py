# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The time-weighted line-item engine — fixed charges from Subscription Change
rate-snapshot segments. Shared by draft generation and the dashboard forecast.

Billing is daily by default: a date with no mid-day plan change bills a whole day
at a time, so a normal month reads as a handful of clean day lines and a full day
always costs one day's rate — the "daily cap".

A plan change bills the exact hours: on the date of a mid-day change, each plan
bills the hours it ran that date. The date a resource starts and the date it stops,
when mid-day, also bill by the hours it ran. Because a date is billed either daily
OR hourly — never both — the two passes partition the period and the total stays exact.
"""

from datetime import datetime, time, timedelta

import frappe
from frappe import _

from central.billing.catalog.subscriptions import _server_clusters
from central.billing.doctype.subscription_change.subscription_change import (
	CLOSING_CHANGE_TYPES,
	OPENING_CHANGE_TYPES,
	SEGMENT_CHANGE_TYPES,
)
from central.billing.revenue import waivers
from central.billing.revenue.invoicing import service_plans
from central.billing.revenue.usage_rating import days_in_month


def _dates_touched(start_dt: datetime, end_dt: datetime) -> list:
	"""Calendar dates the half-open [start, end) datetime interval overlaps."""
	out = []
	d = start_dt.date()
	while datetime.combine(d, time.min) < end_dt:
		out.append(d)
		d += timedelta(days=1)
	return out


def compute_line_items(
	team: str, cluster: str, period_start, period_end, explain: bool = False, changes=None
) -> list[dict]:
	"""Time-weighted fixed line items for one (team, cluster) over the billing month.

	Each `Created`/`Plan Changed`/`Resumed` Subscription-Change row opens a segment at
	its `locked_rate` snapshot that runs until the subscription's next change (or the
	period end). `Paused` and `Cancelled` rows close the prior segment and carry no rate. The
	date of a mid-day plan change bills hourly; all other dates bill daily.

	Single-cluster entry point, for `generate.rate_subscription_period`. It bills only
	subscriptions that have a cluster. The monthly run and the dashboard forecast use
	`team_line_items`, which also bills a service plan that has no server.
	"""
	subscriptions = frappe.get_all(
		"Subscription",
		filters={"team": team},
		fields=["name", "server_id", "vm_snapshot", "public_ip_server"],
	)
	# Resolve every subscription's cluster in one query per kind (not a get_value per
	# subscription), then keep only the subs that bill in this cluster.
	clusters = _subscription_clusters(subscriptions)
	subscriptions = [s for s in subscriptions if clusters.get(s.name) == cluster]
	if not subscriptions:
		return []

	# All these subscriptions' changes in one query, grouped by subscription — not a
	# query per subscription.
	changes_by_sub = _resolve_changes([s.name for s in subscriptions], changes)
	waived = waivers.waived_dates(team, period_start, period_end)

	bounds = _period_bounds(period_start, period_end)
	lines = []
	for sub in subscriptions:
		sub_changes = changes_by_sub.get(sub.name, [])
		lines += _subscription_lines(sub, cluster, sub_changes, bounds, explain, waived.get(sub.name, set()))
	# Assembled per subscription in whatever order the query returned them, which is
	# creation-desc — so a team's newest machine printed first and its oldest last.
	# One rule for the whole invoice instead.
	return _ordered(lines)


def team_line_items(
	team: str, period_start, period_end, explain: bool = False, changes=None, lock_waivers: bool = False
) -> list[dict]:
	"""Every fixed line item for a team across all the clusters it runs in, from ONE
	read of its subscriptions, their server clusters and their changes.

	The monthly run bills a team as one consolidated invoice, so it wants all the
	team's lines together. It reads the team once and tags each line with its own
	subscription's cluster. It also bills a service plan with no server, snapshot or
	public IP when the plan's category is Fixed (ADR 0031). `compute_line_items` does not.
	A day an incident waiver covers is left out of its subscription's lines. A draft reads the waivers with `lock_waivers`.
	"""
	plans = _team_plans(team, period_start, period_end, changes)
	waived = waivers.waived_dates(team, period_start, period_end, lock_waivers)
	lines = []
	for sub in plans.subscriptions:
		lines += _plan_lines(sub, plans, waived.get(sub.name, set()), explain)
	# Assembled per subscription in whatever order the query returned them, which is
	# creation-desc — so a team's newest machine printed first and its oldest last.
	return _ordered(lines)


class PlanLines:
	"""The plan lines of some subscriptions of a team in a period, from one read, with any days left out."""

	def __init__(self, team: str, period_start, period_end, names: list[str], changes=None):
		self.plans = _team_plans(team, period_start, period_end, changes, names=names)
		self.found = {sub.name: sub for sub in self.plans.subscriptions}

	def get_lines(self, name: str, left_out: set = frozenset()) -> list[dict]:
		"""The plan lines of the subscription `name` without its `left_out` days."""
		sub = self.found.get(name)
		return _plan_lines(sub, self.plans, left_out) if sub else []

	def get_total(self, name: str, left_out: set = frozenset()) -> float:
		return _total(self.get_lines(name, left_out))

	def get_days(self, name: str) -> set:
		"""The days a plan of the subscription held in the period."""
		return _plan_days(self.get_lines(name), self.plans.bounds)


def _plan_days(lines: list[dict], b) -> set:
	"""The days that plan lines with no day left out bill. A monthly line bills each day of the period."""
	days = set()
	for line in lines:
		if line["unit"] == "month":
			days.update(_dates_touched(b.period_start_dt, b.period_end_excl_dt))
		else:
			days.update(_dates_touched(line["period_from"], line["period_to"]))
	return days


def _team_plans(team: str, period_start, period_end, changes=None, names: list | None = None) -> frappe._dict:
	"""The team's subscriptions, or only `names`, with their clusters, intervals and changes, read once."""
	filters = {"team": team} if names is None else {"team": team, "name": ["in", names]}
	subscriptions = frappe.get_all(
		"Subscription",
		filters=filters,
		fields=["name", "plan", "server_id", "service_subject", "vm_snapshot", "public_ip_server"],
	)
	return frappe._dict(
		subscriptions=subscriptions,
		clusters=_subscription_clusters(subscriptions),
		intervals=service_plans.fixed_intervals(subscriptions),
		changes=_resolve_changes([s.name for s in subscriptions], changes),
		bounds=_period_bounds(period_start, period_end),
	)


def _plan_lines(sub, plans, waived: set, explain: bool = False) -> list[dict]:
	"""One subscription's fixed lines, without its `waived` days."""
	sub_changes = plans.changes.get(sub.name, [])
	if sub.name in plans.clusters:
		return _subscription_lines(sub, plans.clusters[sub.name], sub_changes, plans.bounds, explain, waived)
	if plans.intervals.get(sub.name) == service_plans.MONTHLY:
		return service_plans.month_lines(sub, sub_changes, plans.bounds, explain, waived)
	if sub.name in plans.intervals:
		# A service plan with no server that bills by time, as a server's plan does.
		return _subscription_lines(sub, None, sub_changes, plans.bounds, explain, waived)
	return []


def _total(lines: list[dict]) -> float:
	return frappe.utils.flt(sum(line["amount"] for line in lines), 2)


def _subscription_clusters(subscriptions: list) -> dict[str, str]:
	"""Map each subscription to the cluster it bills in: its server's, its snapshot's, or the
	server's whose public IPv4 it bills. A service subscription has none: it bills through
	metered usage, and through a fixed line when its plan has a price (ADR 0031)."""
	from central.billing.catalog.snapshots import snapshot_regions

	servers = _server_clusters([s.server_id or s.public_ip_server for s in subscriptions])
	snapshots = snapshot_regions([s.vm_snapshot for s in subscriptions])
	clusters = {}
	for sub in subscriptions:
		cluster = servers.get(sub.server_id or sub.public_ip_server) or snapshots.get(sub.vm_snapshot)
		if cluster:
			clusters[sub.name] = cluster
	return clusters


def _ordered(lines: list[dict]) -> list[dict]:
	"""Grouped by machine, chronological within each.

	A resize chain only means anything against one server, so ordering purely by
	time shuffles several servers' lines together and destroys the sequence. Within
	a machine the whole-day line for a date sorts ahead of that date's hourly
	slivers, which is the order they happened in.
	"""
	return sorted(
		lines,
		key=lambda ln: (
			ln.get("subscription_resource") or "",
			ln.get("period_from") or datetime.max,
			ln.get("unit") == "hour",
		),
	)


def _period_bounds(period_start, period_end):
	"""The period's date range and its daily/hourly denominators, computed once and
	shared across every subscription instead of recomputed per (team, cluster) call.

	A rate is monthly, so a day is a share of the period's calendar month. An invoice for
	part of a month then bills only its own days, not the whole month's rate."""
	ps = frappe.utils.getdate(period_start)
	pe = frappe.utils.getdate(period_end)
	if pe < ps or (pe.year, pe.month) != (ps.year, ps.month):
		frappe.throw(
			_("A billing period must lie inside one calendar month, not {0} to {1}.").format(ps, pe),
			frappe.ValidationError,
		)
	day_units = days_in_month(ps)  # daily denominator
	return frappe._dict(
		ps=ps,
		pe=pe,
		period_start_dt=datetime.combine(ps, time.min),
		period_end_excl_dt=datetime.combine(pe + timedelta(days=1), time.min),
		day_units=day_units,
		hour_units=day_units * 24,  # hourly denominator
	)


def _subscription_lines(
	sub, cluster: str | None, changes: list, b, explain: bool = False, waived: set = frozenset()
) -> list[dict]:
	"""The daily/hourly fixed lines for one subscription in one cluster.

	Splits the subscription's rate-snapshot changes into billable segments, marks the
	dates of mid-day plan changes as hourly, then bills each date either daily or
	hourly — never both — so the two passes partition the period and the total stays exact.
	A `waived` date bills nothing: no whole day, and no hours on a start, stop or resize date.
	"""
	segs = _segments(sub, cluster, changes, b)
	hourly_dates = {s["start"].date() for s in segs if s["resized_mid_day"]}
	not_daily = hourly_dates | waived

	lines = []
	for s in segs:
		partial = _partial_days(s, not_daily)
		# Each run of days is a line of its own, so a waived gap keeps every line's dates true.
		for run in waivers.runs_without(_owned_dates(s, b), not_daily | partial.keys()):
			lines.append(_daily_line(s, len(run), b.day_units, explain, run))
		lines.extend(_partial_day_lines(s, partial, b, explain))
		lines.extend(_resize_day_lines(s, segs, hourly_dates - waived, b, explain))

	# Grouped by server, chronological within each. A resize chain only means
	# anything against one machine, so sorting purely by time would shuffle three
	# servers' lines together and destroy the sequence it was meant to show.
	return _ordered(lines)


def _segments(sub, cluster: str | None, changes: list, b) -> list[dict]:
	"""The subscription's billable segments, clamped to the period."""
	segs = []
	for i, change in enumerate(changes):
		if change.change_type in CLOSING_CHANGE_TYPES or change.locked_rate is None:
			continue  # closing marker or no rate snapshot — not a billable segment
		following = changes[i + 1] if i + 1 < len(changes) else None
		seg = _segment(sub, cluster, change, following, b)
		if seg:
			segs.append(seg)
	return segs


def _segment(sub, cluster: str | None, change, following, b) -> dict | None:
	"""One change's billable segment, clamped to the period, or None outside it."""
	opened_at = frappe.utils.get_datetime(change.effective_at)
	seg_end_dt = frappe.utils.get_datetime(following.effective_at) if following else b.period_end_excl_dt
	start = max(opened_at, b.period_start_dt)
	end = min(seg_end_dt, b.period_end_excl_dt)
	if start >= b.period_end_excl_dt or end <= b.period_start_dt:
		return None  # no overlap with this month
	return {
		"start": start,
		"end": end,
		# When the rate was actually locked, before any clamping to this billing
		# window. `start` answers "what does this month bill"; this answers "when
		# was this price set", which is what grandfathering turns on.
		"opened_at": opened_at,
		"rate": frappe.utils.flt(change.locked_rate),
		"locked_currency": change.get("currency"),
		"plan": change.new_value,
		# A service plan with no server bills against its service subject (ADR 0031).
		"server": sub.server_id or sub.get("service_subject"),
		"cluster": cluster,
		# A resize that lands inside the period and not on midnight splits its date
		# between two plans, so that date bills by the hour.
		"resized_mid_day": change.change_type == "Plan Changed"
		and start == opened_at
		and start.time() != time.min,
		# The resource began or ended its life in this segment, not just a config. A
		# segment always ends at the next change, so a stop after a resize closes it too.
		"opens": change.change_type in OPENING_CHANGE_TYPES,
		"closes": bool(following) and following.change_type in CLOSING_CHANGE_TYPES,
	}


_PARTIAL_DAY = "the resource started or stopped during this date, so the date bills the hours it ran"


def _owned_dates(seg: dict, b) -> list:
	"""Whole dates the segment covers from their start: its own start date up to, but not
	including, the date it ends on."""
	d, last = max(seg["start"].date(), b.ps), min(seg["end"].date(), b.pe + timedelta(days=1))
	dates = []
	while d < last:
		dates.append(d)
		d += timedelta(days=1)
	return dates


def _partial_days(seg: dict, left_out: set) -> dict:
	"""The date a resource started and the date it stopped, when either was mid-day,
	mapped to the window of that date it ran. A date in `left_out` is left out: a
	plan-change date already bills by the hour, and a waived date bills nothing."""
	out = {}
	start, end = seg["start"], seg["end"]
	if seg["opens"] and start.time() != time.min:
		out[start.date()] = (start, min(end, datetime.combine(start.date() + timedelta(days=1), time.min)))
	if seg["closes"] and end.time() != time.min:
		out[end.date()] = (max(start, datetime.combine(end.date(), time.min)), end)
	return {day: window for day, window in out.items() if day not in left_out}


def _partial_day_lines(seg: dict, partial: dict, b, explain: bool) -> list[dict]:
	"""This segment's real hours on the mid-day date it started or stopped."""
	lines = []
	for day, (lo, hi) in partial.items():
		hours = (hi - lo).total_seconds() / 3600.0
		lines.append(_hourly_line(seg, hours, b.hour_units, day, explain, window=(lo, hi), why=_PARTIAL_DAY))
	return lines


def _resize_day_lines(seg: dict, segs: list, hourly_dates: set, b, explain: bool) -> list[dict]:
	"""This segment's real hours on each plan-change date it touches."""
	lines = []
	for day in _dates_touched(seg["start"], seg["end"]):
		if day not in hourly_dates:
			continue
		day_start = max(seg["start"], datetime.combine(day, time.min))
		day_end = min(seg["end"], datetime.combine(day + timedelta(days=1), time.min))
		hours = (day_end - day_start).total_seconds() / 3600.0
		if hours <= 0:
			continue
		# Which configs shared this date is the whole explanation for why it went
		# hourly, so carry them rather than leaving the reader to infer it.
		touching = [
			{
				"from": str(other["start"]),
				"to": str(other["end"]),
				"rate": other["rate"],
				"plan": other["plan"],
			}
			for other in segs
			if day in _dates_touched(other["start"], other["end"])
		]
		lines.append(
			_hourly_line(seg, hours, b.hour_units, day, explain, touching, window=(day_start, day_end))
		)
	return lines


def _resolve_changes(subscription_names: list[str], changes=None) -> dict:
	"""Where the rate-snapshot segments come from.

	The run reads them from Subscription Change, which is the only source there is. A
	projection may supply its own — the real rows plus a hypothetical resize, say — so
	that an invented change is rated by exactly the code that rates a real one, resize
	days and all. `changes` is either a ready-made mapping or a callable taking the
	subscription names; absent, nothing changes.
	"""
	if changes is None:
		return _changes_by_subscription(subscription_names)
	if callable(changes):
		return changes(subscription_names)
	return changes


def _changes_by_subscription(subscription_names: list[str]) -> dict:
	"""Every billable-segment change for these subscriptions in one query, grouped by
	subscription and kept in (effective_at, creation) order — the order the segment
	builder in `compute_line_items` depends on."""
	if not subscription_names:
		return {}
	rows = frappe.get_all(
		"Subscription Change",
		filters={
			"subscription": ["in", subscription_names],
			"change_type": ["in", SEGMENT_CHANGE_TYPES],
		},
		fields=["subscription", "change_type", "new_value", "locked_rate", "currency", "effective_at"],
		# Secondary sort on creation so changes sharing an effective_at (e.g. a
		# same-instant provision then cancel) order deterministically by when they were
		# recorded — otherwise a Cancelled could sort ahead of its Created.
		order_by="effective_at asc, creation asc",
	)
	grouped: dict = {}
	for r in rows:
		grouped.setdefault(r.subscription, []).append(r)
	return grouped


def _daily_line(seg: dict, days: int, day_units: int, explain: bool = False, billed_dates=None) -> dict:
	line = {
		"subscription_resource": seg["server"],
		"plan": seg["plan"],
		"cluster": seg["cluster"],
		"resource_type": "bundle",
		"unit": "day",
		"quantity": 1,
		"rate": seg["rate"],
		"locked_currency": seg["locked_currency"],
		"days": days,
		"hours": None,
		# The window this line actually billed. Without it a resized month is a list
		# of durations with no order and no "when" — six lines saying "13 day(s)"
		# and "16 hour(s)" that the reader has to reassemble into a sequence.
		"period_from": datetime.combine(min(billed_dates), time.min) if billed_dates else None,
		"period_to": datetime.combine(max(billed_dates) + timedelta(days=1), time.min)
		if billed_dates
		else None,
		"amount": frappe.utils.flt(days * seg["rate"] / day_units, 2),
	}
	if explain:
		line["derivation"] = {
			"mode": "Daily",
			"why": "the config was held for these whole dates, so whole days are billed",
			"segment_from": str(seg["start"]),
			"segment_to": str(seg["end"]),
			"rate_locked_at": str(seg["opened_at"]),
			"locked_rate": seg["rate"],
			"days": days,
			"day_units": day_units,
			"dates": [str(d) for d in (billed_dates or [])],
			"arithmetic": f"{days} ÷ {day_units} × {seg['rate']}",
		}
	return line


def _hourly_line(
	seg: dict,
	hours: float,
	hour_units: int,
	charge_date,
	explain: bool = False,
	touching=None,
	window=None,
	why=None,
) -> dict:
	line = {
		"subscription_resource": seg["server"],
		"plan": seg["plan"],
		"cluster": seg["cluster"],
		"resource_type": "bundle",
		"unit": "hour",
		"quantity": 1,
		"rate": seg["rate"],
		"locked_currency": seg["locked_currency"],
		"days": None,
		"hours": frappe.utils.flt(hours, 2),
		"charge_date": charge_date,
		"period_from": window[0] if window else None,
		"period_to": window[1] if window else None,
		"amount": frappe.utils.flt(hours * seg["rate"] / hour_units, 2),
	}
	if explain:
		line["derivation"] = {
			"mode": "Hourly",
			"why": why or "the plan changed during this date, so each plan bills the hours it ran",
			"charge_date": str(charge_date),
			"segment_from": str(seg["start"]),
			"segment_to": str(seg["end"]),
			"rate_locked_at": str(seg["opened_at"]),
			"locked_rate": seg["rate"],
			"hours": frappe.utils.flt(hours, 2),
			"hour_units": hour_units,
			"dates": [str(charge_date)],
			"configs_on_this_date": touching or [],
			"arithmetic": f"{frappe.utils.flt(hours, 2)} ÷ {hour_units} × {seg['rate']}",
		}
	return line
