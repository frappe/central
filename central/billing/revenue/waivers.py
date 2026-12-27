# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import datetime

import frappe

DOCTYPE = "Billing Waiver"
ACTIVE = "Active"


def covering(team: str, start, end, lock: bool = False) -> list[frappe._dict]:
	"""Each subscription of the team's Active waivers that cover a day from `start` to `end`, oldest waiver first.

	This module is the one place that tells which days an incident waiver takes off a team's bill.
	A draft reads with `lock`, so it sees a waiver saved or cancelled after its transaction began. The forecast does not lock."""
	waiver = frappe.qb.DocType(DOCTYPE)
	row = frappe.qb.DocType("Billing Waiver Subscription")
	query = (
		frappe.qb.from_(waiver)
		.join(row)
		.on((row.parent == waiver.name) & (row.parenttype == DOCTYPE))
		.select(waiver.name.as_("waiver"), row.subscription, waiver.from_date, waiver.to_date, waiver.reason)
		.where(waiver.team == team)
		.where(waiver.status == ACTIVE)
		.where(waiver.from_date <= frappe.utils.getdate(end))
		.where(waiver.to_date >= frappe.utils.getdate(start))
		.orderby(waiver.creation)
		.orderby(waiver.name)
		.orderby(row.idx)
	)
	return (query.for_update() if lock else query).run(as_dict=True)


def waived_dates(team: str, start, end, lock: bool = False) -> dict[str, set[datetime.date]]:
	"""The waived days of each subscription of the team from `start` to `end`, both included. Overlapping waivers add up."""
	dates: dict[str, set[datetime.date]] = {}
	for row in covering(team, start, end, lock):
		dates.setdefault(row.subscription, set()).update(covered_days(row, start, end))
	return dates


def runs_without(dates: list[datetime.date], left_out: set) -> list[list[datetime.date]]:
	"""The `dates` not in `left_out`, in runs of consecutive days. A waived day leaves a gap between two runs."""
	runs: list[list[datetime.date]] = []
	for day in dates:
		if day in left_out:
			continue
		if runs and day - runs[-1][-1] == datetime.timedelta(days=1):
			runs[-1].append(day)
		else:
			runs.append([day])
	return runs


def covered_days(row, start, end) -> set[datetime.date]:
	"""The days of a waiver from `start` to `end`, both included."""
	first = max(row.from_date, frappe.utils.getdate(start))
	last = min(row.to_date, frappe.utils.getdate(end))
	return {first + datetime.timedelta(days=n) for n in range((last - first).days + 1)}
