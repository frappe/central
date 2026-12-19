# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import calendar
import datetime
from dataclasses import dataclass, field

import frappe
from frappe.query_builder import Case

from central.billing.doctype.billing_profile.billing_profile import get_team_currency
from central.billing.doctype.billing_run_team.billing_run_team import drafted_month_ends
from central.billing.doctype.invoice.invoice import bills_or_forgives_days
from central.billing.platform.jobs import each_isolated
from central.billing.revenue import usage_corrections, usage_fold, usage_month, usage_segments, waivers
from central.billing.revenue.exchange_rates import fix_month_rate
from central.billing.revenue.metering import metered_plan_for, rollup_terms
from central.billing.revenue.rollup_updates import recounted_allowance, rerated
from central.billing.revenue.usage_month_rows import DOCTYPE, month_of
from central.billing.revenue.usage_rating import billable_above_bundle, day_weight

WATERMARK = "usage_recount_watermark"
PAGE_SIZE = 200
# Past this many billed months, the recount stops and logs a warning.
MONTHS_AHEAD = 24
_SEPARATOR = "|"


@dataclass
class MonthCount:
	"""One usage month as a recount wrote it: the row that carries its rating, the days it counted and the days it left out as waived."""

	month: datetime.date
	carrier: str
	days: dict[str, int]
	quantity: float
	waived: dict[str, int] = field(default_factory=dict)


@dataclass
class Part:
	"""The days of a month one invoice bills: from `from_day` up to `last`."""

	month: datetime.date
	from_day: int
	last: datetime.date


@dataclass
class Counted:
	"""The rated month rows, the billed and the waived days as masks per month row, and the corrections that a draft billed."""

	months: list[str] = field(default_factory=list)
	days: dict[str, int] = field(default_factory=dict)
	waived: dict[str, int] = field(default_factory=dict)
	corrections: usage_corrections.Corrections = field(default_factory=usage_corrections.Corrections)

	def add(self, written: MonthCount) -> None:
		self.months.append(written.carrier)
		_merge(self.days, written.days)
		_merge(self.waived, written.waived)


def _merge(masks: dict[str, int], more: dict[str, int]) -> None:
	for name, mask in more.items():
		masks[name] = masks.get(name, 0) | mask


def recount_changed(now=None) -> int:
	"""Hourly: recompute the monthly figure of every subscription whose days changed since the last run."""
	from central.billing.revenue.invoicing.run import billing_queue

	now = frappe.utils.get_datetime(now) if now else frappe.utils.now_datetime()
	usage_fold.fold_stragglers()
	# Overlap the last run, so a day whose transaction committed after that scan is still seen.
	since = frappe.utils.add_to_date(frappe.db.get_default(WATERMARK) or "2000-01-01", minutes=-5)
	usage_segments.project_changed(since)
	months = sorted(_changed_months(since, now))
	for start in range(0, len(months), PAGE_SIZE):
		frappe.enqueue(
			"central.billing.revenue.usage_recount.recount_page",
			queue=billing_queue(),
			months=months[start : start + PAGE_SIZE],
		)
	frappe.db.set_default(WATERMARK, str(now))
	return len(months)


def recount_page(months: list[str]) -> None:
	each_isolated("Usage recount", "Subscription", months, _recount_encoded)


def recount_team(team: str, period_end) -> Counted:
	"""Recompute the team's usage of the month of `period_end` up to that day, and return what was counted."""
	month = month_of(period_end)
	counted = Counted()
	# Invoices are locked before month rows, in the order the hourly recount takes them, so the two never deadlock.
	_billing_periods(team, month, lock=True)
	# State meters keep segments, so their days are written from them before the days are counted.
	usage_segments.project_team(team, period_end)
	for subscription, resource_type, dimension in _unbilled_meters(team, period_end):
		written = recount_month(
			subscription, resource_type, month, drafting=True, dimension=dimension, through=period_end
		)
		# A month below zero bills nothing. Its days stay unbilled, so the credit goes into the next month.
		if written and written.month == month and written.quantity >= 0:
			counted.add(written)
	counted.corrections = usage_corrections.rate_open(team)
	return counted


def stamp_invoice(counted: Counted, invoice: str, team: str) -> None:
	"""Mark the months, days and corrections the invoice billed, and the days it left out as waived."""
	if counted.months:
		table = frappe.qb.DocType(DOCTYPE)
		# What the line billed: the quantity above the allowance, never below zero.
		billed = Case().when(table.quantity > table.locked_allowance, table.quantity - table.locked_allowance)
		(
			frappe.qb.update(table)
			.set(table.invoice, invoice)
			.set(table.billed_quantity, billed.else_(0))
			.where(table.name.isin(counted.months) & table.invoice.isnull())
		).run()
	usage_month.stamp_days(counted.days, invoice, counted.waived)
	usage_corrections.stamp(counted.corrections, invoice, team)


def release_invoice(invoice: str) -> None:
	"""Give back the days of a cancelled invoice, so a later invoice bills them again, plan price and usage."""
	frappe.db.set_value("Invoice", invoice, "days_forgiven", 0, update_modified=False)
	table = frappe.qb.DocType(DOCTYPE)
	(
		frappe.qb.update(table)
		.set(table.invoice, None)
		.set(table.billed_quantity, 0)
		.where(table.invoice == invoice)
	).run()
	team, created = frappe.db.get_value("Invoice", invoice, ["team", "creation"])
	usage_month.release_days(invoice, team, created)
	usage_corrections.release(invoice, team)


def recount_month(
	subscription: str,
	resource_type: str,
	month,
	drafting: bool = False,
	dimension: str = "",
	through: datetime.date | str | None = None,
) -> MonthCount | None:
	"""Write the open part of the first open month at or after `month` from the days not yet billed, up to `through`."""
	# A billed or closed month is never recounted, so its late days go into the next open month.
	# The month a draft is billing stays open, even when an earlier draft of it billed nothing.
	meter = _meter(subscription, resource_type, dimension)
	if not meter:
		return None
	month = month_of(month)
	drafted = month if drafting else None
	closed = _closed_months(meter, keep_open=drafted)
	for _ in range(MONTHS_AHEAD):
		from_day = None if month in closed else _first_open_day(meter, month)
		if from_day:
			last = _last_counted_day(month, through)
			if from_day > last.day:
				# Invoices bill every day up to `through`, so the draft has no part of the month to count.
				return None
			part = Part(month, from_day, last)
			return _write_month(meter, part, closed, final=month == drafted)
		closed.add(month)
		month = _next_month(month)
	frappe.logger("billing").warning(f"Usage of {subscription} has no open month before {month}")
	return None


def _last_counted_day(month: datetime.date, through) -> datetime.date:
	"""The last day of the month a recount counts: `through` when it falls in the month, else the month's end."""
	if through and month_of(through) == month:
		return frappe.utils.getdate(through)
	return _month_end(month)


def _recount_encoded(encoded: str) -> MonthCount | None:
	# The dimension is last and may itself hold the separator.
	subscription, resource_type, month, dimension = encoded.split(_SEPARATOR, 3)
	return recount_month(subscription, resource_type, month, dimension=dimension)


def _meter(subscription: str, resource_type: str, dimension: str = ""):
	"""What a subscription's days of one resource type and dimension are counted with."""
	meter = frappe.db.get_value(
		DOCTYPE,
		{"subscription": subscription, "resource_type": resource_type, "dimension": dimension},
		["service", "meter", "unit", "aggregation", "subject"],
		as_dict=True,
		order_by="month desc",
	)
	if not meter:
		return None
	cost_currency = frappe.db.get_value(
		"Service Meter", {"parent": meter.service, "meter_key": meter.meter}, "cost_currency"
	)
	owner = frappe.db.get_value(
		"Subscription", subscription, ["team", "cluster", "service_subject", "server_id"], as_dict=True
	)
	return frappe._dict(
		meter,
		day_subject=meter.subject,
		subscription=subscription,
		resource_type=resource_type,
		team=owner.team,
		cluster=owner.cluster,
		# A server's backup bucket bills on the server's own subscription.
		subject=owner.service_subject or owner.server_id,
		on_server=not owner.service_subject and bool(owner.server_id),
		dimension=dimension,
		cost_currency=cost_currency,
	)


def _write_month(meter, part: Part, closed: set, final: bool) -> MonthCount | None:
	"""Count the part's unbilled days and the late days of closed months onto its rated row.

	A day an incident waiver covers is left out, also when its value came after the invoice of the day's period."""
	month = part.month
	rows = usage_month.locked_meter_months(meter.subscription, meter.resource_type, meter.dimension, month)
	open_days = [day for row in rows for day in row.get_open_days() if _is_counted(day.day, part, closed)]
	days, left_out = _split_waived(meter, part, open_days, lock=final)
	currency = get_team_currency(meter.team)
	quantity = sum(day_weight(day) for day in days)
	bundle = _bundle(meter, days, quantity)
	counted = {
		**bundle,
		**_shared_terms(meter, part, bundle),
		"resource_id": meter.subject,
		"resource_type": meter.resource_type,
		"team": meter.team,
		"cluster": meter.cluster,
		"currency": currency,
		"quantity": quantity,
		"locked_terms": _cost_terms(meter, currency, month, final),
	}
	usage_month.drop_unbilled_parts(meter, month, keep=part.from_day)
	carrier = usage_month.carrier_of(meter, month, part.from_day)
	if not _rate(carrier, counted):
		return None
	return MonthCount(month, carrier.name, _masks(days), quantity, _masks(left_out))


def _split_waived(meter, part: Part, days: list, lock: bool) -> tuple[list, list]:
	"""The days to count, and the days an incident waiver of the meter's subscription leaves out.

	The late days of closed months come before the part, so the waivers are read from the first of `days`. A draft reads them with `lock`."""
	if not days:
		return [], []
	first = min(day.day for day in days)
	waived = waivers.waived_dates(meter.team, first, part.last, lock).get(meter.subscription, set())
	return [day for day in days if day.day not in waived], [day for day in days if day.day in waived]


def _masks(days: list) -> dict[str, int]:
	"""The days as a mask per month row."""
	masks: dict[str, int] = {}
	for day in days:
		masks[day.month_row] = masks.get(day.month_row, 0) | usage_month.bit(day.number)
	return masks


def _rate(carrier, counted: dict) -> str | None:
	"""Rate the month on its row and return the row, or None when there are no terms to bill it at."""
	now = frappe.utils.now_datetime()
	if not carrier.counted_at:
		terms = rollup_terms(counted)
		if not terms:
			return None
		updates = {
			"currency": terms["currency"],
			"cluster": terms["cluster"],
			**_first_allowance(terms, counted),
			**_first_rate(terms, counted),
			"resource_id": counted["resource_id"],
		}
	else:
		updates = {**rerated(carrier, counted["locked_terms"]), **_rerated_allowance(carrier, counted)}
	updates.update(quantity=counted["quantity"], counted_at=now)
	frappe.db.set_value(DOCTYPE, carrier.name, updates, update_modified=False)
	return carrier.name


def _shared_terms(meter, part: Part, bundle: dict) -> dict:
	"""What a part takes from a part of its month rated before it, and how much of the monthly allowance the other billed parts used.

	A daily bundle counts on each part's own days, so it takes only the rate, until an operator corrects the allowance."""
	rated, used = usage_month.rated_part_and_used(meter, part.month, part.from_day)
	is_shared = bool(rated) and (bool(rated.terms_corrected) or not bundle)
	return {
		"rated_part": rated,
		"month_allowance": rated.month_allowance if is_shared else None,
		"allowance_used": used,
	}


def _first_rate(terms: dict, counted: dict) -> dict:
	"""The rate a part is first rated at: the rate of a part of its month rated before it, so a month bills at one rate."""
	rated = counted["rated_part"]
	if rated:
		return {"locked_rate": rated.locked_rate, "rate_date": rated.rate_date}
	return {"locked_rate": terms["rate"], "rate_date": terms.get("rate_date")}


def _first_allowance(terms: dict, counted: dict) -> dict:
	"""The allowance a part is first rated with, and the monthly allowance it keeps for later parts and reissues.

	1. A part of a month that another part rated first shares the monthly allowance that part kept, and an operator's correction of it.
	2. On a daily bundle the terms already carry the counted bundle, and it is the part's own allowance.
	3. Otherwise the plan's allowance is the month's."""
	kept, rated = counted["month_allowance"], counted["rated_part"]
	if kept is None:
		# The part shares no allowance, so what the other parts used does not lower it.
		allowance = frappe.utils.flt(terms["allowance"])
		return {"month_allowance": allowance, "locked_allowance": max(0.0, allowance)}
	return {
		"month_allowance": kept,
		"locked_allowance": _allowance_left(kept, counted),
		"terms_corrected": rated.terms_corrected,
	}


def _rerated_allowance(carrier, counted: dict) -> dict:
	"""The allowance a rated part gets again: the bundle a recount counted, or what the other billed parts left of the monthly allowance.

	A whole month that no other part shares gets all of its monthly allowance, the one it was first rated with.
	An operator's corrected allowance replaces the daily bundle, so a corrected part gets what is left of it."""
	if "counted_allowance" in counted and not carrier.terms_corrected:
		return recounted_allowance(counted)
	return {"locked_allowance": _allowance_left(carrier.month_allowance, counted)}


def _allowance_left(month_allowance: float, counted: dict) -> float:
	"""The monthly allowance less what the month's other billed parts used, never below zero."""
	return max(0.0, frappe.utils.flt(month_allowance) - counted["allowance_used"])


def _is_counted(day: datetime.date, part: Part, closed: set) -> bool:
	"""Whether a part counts an open day: a late day of a closed month, or a day of its month up to its last."""
	if month_of(day) == part.month:
		return day <= part.last
	return month_of(day) in closed


def _first_open_day(meter, month: datetime.date) -> int | None:
	"""The first day of the month that no invoice of the team bills, or None when they bill every day."""
	# Invoices are locked before month rows, as a draft does, so a draft is waited for and its invoice is read.
	periods = _billing_periods(meter.team, month, lock=True)
	table = frappe.qb.DocType(DOCTYPE)
	(
		frappe.qb.from_(table)
		.select(table.name)
		.where(
			(table.subscription == meter.subscription)
			& (table.resource_type == meter.resource_type)
			& (table.dimension == meter.dimension)
			& (table.month == month)
		)
		.for_update()
	).run()
	return _open_day(periods, month)


def _closed_months(meter, keep_open: datetime.date | None) -> set[datetime.date]:
	"""Months whose every day an invoice of the team bills or forgives, and months whose run drafted the team."""
	# A day that lands after the run drafted its month goes on the next one. The month a draft bills stays open.
	ended = {month_of(on) for on in drafted_month_ends(meter.team)}
	periods = _billing_periods(meter.team)
	billed = {month_of(end) for _, end in periods if _open_day(periods, month_of(end)) is None}
	return billed | (ended - {keep_open})


def _billing_periods(team: str, month: datetime.date | None = None, lock: bool = False) -> list[tuple]:
	"""The periods of the team's invoices whose days no later invoice bills, only those with days of `month` when it is given.

	1. A live invoice bills its days.
	2. A cancelled invoice marked Days Forgiven forgives them. A cancel that gives the days back clears the mark."""
	invoice = frappe.qb.DocType("Invoice")
	query = (
		frappe.qb.from_(invoice)
		.select(invoice.period_start, invoice.period_end)
		.where((invoice.team == team) & bills_or_forgives_days(invoice))
	)
	if month:
		query = query.where((invoice.period_start <= _month_end(month)) & (invoice.period_end >= month))
	if lock:
		# A locking read sees an invoice that a draft committed after this transaction began.
		query = query.for_update()
	return query.run()


def _open_day(periods: list[tuple], month: datetime.date) -> int | None:
	"""The first day of the month that none of `periods` covers, or None when they cover every day."""
	last = _month_end(month)
	billed = {
		day
		for start, end in periods
		if start <= last and end >= month
		for day in range(max(start, month).day, min(end, last).day + 1)
	}
	return next((day for day in range(1, last.day + 1) if day not in billed), None)


def _changed_months(since, now) -> set[str]:
	table = frappe.qb.DocType(DOCTYPE)
	rows = (
		frappe.qb.from_(table)
		.select(table.subscription, table.resource_type, table.month, table.dimension)
		.distinct()
		.where(
			(table.changed_at > since)
			& (table.changed_at <= now)
			& table.resource_type.isnotnull()
			& (table.open_days != 0)
		)
	).run()
	return {
		_SEPARATOR.join((subscription, resource_type, f"{frappe.utils.getdate(on):%Y-%m-01}", dimension))
		for subscription, resource_type, on, dimension in rows
	}


def _unbilled_meters(team: str, period_end) -> set[tuple]:
	table = frappe.qb.DocType(DOCTYPE)
	return set(
		(
			frappe.qb.from_(table)
			.select(table.subscription, table.resource_type, table.dimension)
			.distinct()
			.where(
				(table.team == team)
				& (table.open_days != 0)
				& (table.month <= month_of(period_end))
				& table.resource_type.isnotnull()
			)
		).run()
	)


def _cost_terms(meter, currency: str, month: datetime.date, final: bool) -> frappe._dict | None:
	"""A meter that counts money bills that amount, converted at the month's rate, with no allowance."""
	if not meter.cost_currency:
		return None
	found = fix_month_rate(meter.cost_currency, currency, month, final=final)
	return frappe._dict(
		team=meter.team,
		cluster=meter.cluster,
		currency=currency,
		allowance=0,
		rate=found.rate,
		rate_date=found.rate_date if found.fixed else None,
		is_converted=meter.cost_currency != currency,
	)


def _next_month(month: datetime.date) -> datetime.date:
	return _month_end(month) + datetime.timedelta(days=1)


def _bundle(meter, days: list, quantity: float) -> dict:
	"""The month's bundle as the rollup's allowance, or nothing where its terms set the allowance."""
	# A meter that records a daily bundle is billed by it, by design: it replaces a plan's
	# monthly allowance, so a plan that ran part of the month or changed mid-month bills its days.
	if any(frappe.utils.flt(day.included) for day in days):
		return {"counted_allowance": quantity - billable_above_bundle(days, quantity)}
	# A live-priced server meter has no allowance of its own, and one that has carried a daily
	# bundle was billed by it, so a bundle gone to none clears either.
	if meter.on_server and (_is_live(meter.resource_type) or _has_carried_bundle(meter)):
		return {"counted_allowance": 0}
	return {}


def _has_carried_bundle(meter) -> bool:
	"""Whether any day of the meter, billed or not, recorded a bundle."""
	return bool(
		frappe.db.exists(
			DOCTYPE,
			{
				"subscription": meter.subscription,
				"resource_type": meter.resource_type,
				"dimension": meter.dimension,
				"carries_bundle": 1,
			},
		)
	)


def _is_live(resource_type: str) -> bool:
	"""Whether the resource's metered family reads its rate live."""
	plan = metered_plan_for(resource_type)
	return bool(plan and plan.pricing_mode == "Live")


def _month_end(month: datetime.date) -> datetime.date:
	return month.replace(day=calendar.monthrange(month.year, month.month)[1])
