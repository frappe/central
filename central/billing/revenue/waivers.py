# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import datetime

import frappe

DOCTYPE = "Billing Waiver"
ACTIVE = "Active"
# The Data field that keeps the service name on the invoice.
MAXIMUM_SERVICE = 140


def covering(team: str, start, end) -> list[frappe._dict]:
	"""Each subscription of the team's Active waivers that cover a day from `start` to `end`, oldest waiver first.

	This module is the one place that tells which days an incident waiver takes off a team's bill.

	With no `start`, every waiver that starts by `end` is read."""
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
		.orderby(waiver.creation)
		.orderby(waiver.name)
		.orderby(row.idx)
	)
	if start:
		query = query.where(waiver.to_date >= frappe.utils.getdate(start))
	return query.run(as_dict=True)


def waived_dates(team: str, start, end) -> dict[str, set[datetime.date]]:
	"""The waived days of each subscription of the team from `start` to `end`, both included. Overlapping waivers add up."""
	dates: dict[str, set[datetime.date]] = {}
	for row in covering(team, start, end):
		dates.setdefault(row.subscription, set()).update(_days(row, start, end))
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


def invoice_rows(team: str, start, end, changes=None) -> list[dict]:
	"""The waivers an invoice for `start` to `end` applies: one row for each waiver and subscription.

	1. A day that two waivers of one subscription cover counts on the older waiver.
	2. The plan price of a row is what its days take off the subscription's plan lines. The rows of one
	   subscription add up to its plan lines with no waived day less its plan lines without its waived days."""
	from central.billing.revenue.invoicing.lines import plan_totals

	rows = [row for row in _attributed(covering(team, start, end), start, end) if row.dates]
	if not rows:
		return []
	cases = _cumulative(rows)
	totals = plan_totals(team, start, end, cases, changes)
	names = _service_names({row.subscription for row in rows})
	position: dict[str, int] = {}
	out = []
	for row in rows:
		index = position.get(row.subscription, 0)
		position[row.subscription] = index + 1
		amounts = totals[row.subscription]
		price = frappe.utils.flt(amounts[index] - amounts[index + 1], 2)
		out.append(_invoice_row(row, start, end, price, names.get(row.subscription)))
	return out


def _days(row, start, end) -> set[datetime.date]:
	"""The days of a waiver from `start` to `end`, both included."""
	first = max(row.from_date, frappe.utils.getdate(start)) if start else row.from_date
	last = min(row.to_date, frappe.utils.getdate(end))
	return {first + datetime.timedelta(days=n) for n in range((last - first).days + 1)}


def _attributed(rows: list, start, end) -> list:
	"""Each row with the days it takes off, `dates`: its days that no older waiver of its subscription covers."""
	seen: dict[str, set] = {}
	for row in rows:
		taken = seen.setdefault(row.subscription, set())
		row.dates = _days(row, start, end) - taken
		taken |= row.dates
	return rows


def _cumulative(rows: list) -> dict[str, list[set]]:
	"""For each subscription, the waived days to price: none, then those of its first row, then its first two, and on."""
	cases: dict[str, list[set]] = {}
	for row in rows:
		days = cases.setdefault(row.subscription, [set()])
		days.append(days[-1] | row.dates)
	return cases


def _invoice_row(row, start, end, price: float, service: str | None) -> dict:
	return {
		"waiver": row.waiver,
		"subscription": row.subscription,
		"service": (service or row.subscription)[:MAXIMUM_SERVICE],
		"from_date": max(row.from_date, frappe.utils.getdate(start)),
		"to_date": min(row.to_date, frappe.utils.getdate(end)),
		"days": len(row.dates),
		"plan_price_waived": price,
		"reason": row.reason,
	}


def _service_names(subscriptions: set) -> dict[str, str]:
	"""The name a reader knows each subscription by: its plan's title, and its server's when it has one."""
	subscription = frappe.qb.DocType("Subscription")
	plan = frappe.qb.DocType("Plan")
	server = frappe.qb.DocType("Virtual Machine")
	rows = (
		frappe.qb.from_(subscription)
		.left_join(plan)
		.on(plan.name == subscription.plan)
		.left_join(server)
		.on(server.name == subscription.server_id)
		.select(
			subscription.name,
			subscription.plan,
			subscription.service_subject,
			subscription.server_id,
			plan.title.as_("plan_title"),
			server.title.as_("server_title"),
		)
		.where(subscription.name.isin(list(subscriptions)))
	).run(as_dict=True)
	return {row.name: _service_name(row) for row in rows}


def _service_name(row) -> str:
	what = row.plan_title or row.plan or row.service_subject
	where = row.server_title or row.server_id
	return " · ".join(part for part in (what, where) if part)
