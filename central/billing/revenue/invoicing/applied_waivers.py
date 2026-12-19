# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The waiver rows of an invoice. `generate.rate_team_period` calls it for each period it rates."""

import frappe

from central.billing.revenue import waivers
from central.billing.revenue.invoicing.lines import plan_cases
from central.billing.revenue.usage_month import days_of
from central.billing.revenue.usage_month_rows import DOCTYPE as USAGE_MONTH

# The length of the Data field that keeps the service name on the invoice.
SERVICE_NAME_LENGTH = 140


def invoice_rows(team: str, start, end, changes=None, lock: bool = False) -> list[dict]:
	"""The waivers an invoice for `start` to `end` applies: one row for each waiver and subscription.

	1. A day that two waivers of one subscription cover counts on the older waiver.
	2. A row counts only the days on which it takes a charge off its subscription: a day a plan of it held, or a
	   day with usage that no invoice billed yet, which the usage recount leaves out. A waiver with none makes no row.
	3. The plan price of a row is what its days take off the subscription's plan lines. The rows of one
	   subscription add up to its plan lines with no waived day less its plan lines without its waived days."""
	rows = [row for row in _attributed(waivers.covering(team, start, end, lock), start, end) if row.dates]
	if not rows:
		return []
	rows = _charged(rows, plan_cases(team, start, end, _cumulative(rows), changes), start, end)
	if not rows:
		return []
	names = _service_names({row.subscription for row in rows})
	return [_invoice_row(row, start, end, names.get(row.subscription)) for row in rows]


def _attributed(rows: list, start, end) -> list:
	"""Each row with the days it takes off, `dates`: its days that no older waiver of its subscription covers."""
	seen: dict[str, set] = {}
	for row in rows:
		taken = seen.setdefault(row.subscription, set())
		row.dates = waivers.covered_days(row, start, end) - taken
		taken |= row.dates
	return rows


def _cumulative(rows: list) -> dict[str, list[set]]:
	"""For each subscription, the waived days to price: none, then those of its first row, then its first two, and on."""
	cases: dict[str, list[set]] = {}
	for row in rows:
		days = cases.setdefault(row.subscription, [set()])
		days.append(days[-1] | row.dates)
	return cases


def _charged(rows: list, plans: dict, start, end) -> list:
	"""The priced rows that take a charge off, each with only the days on which it does."""
	usage = _usage_days({row.subscription for row in rows}, start, end)
	_price(rows, plans)
	for row in rows:
		row.dates &= plans[row.subscription].days | usage.get(row.subscription, set())
	return [row for row in rows if row.dates]


def _price(rows: list, plans: dict) -> None:
	"""Set the plan price each row takes off: its subscription's plan lines without the days of its older rows,
	less those lines without its own days too."""
	position: dict[str, int] = {}
	for row in rows:
		index = position.get(row.subscription, 0)
		position[row.subscription] = index + 1
		totals = plans[row.subscription].totals
		row.price = frappe.utils.flt(totals[index] - totals[index + 1], 2)


def _usage_days(subscriptions: set, start, end) -> dict[str, set]:
	"""The days from `start` to `end` with usage of each subscription that no invoice billed or wrote off yet."""
	start, end = frappe.utils.getdate(start), frappe.utils.getdate(end)
	table = frappe.qb.DocType(USAGE_MONTH)
	rows = (
		frappe.qb.from_(table)
		.select(table.subscription, table.open_days)
		.where(table.subscription.isin(list(subscriptions)))
		.where(table.month == start.replace(day=1))
		.where(table.resource_type.isnotnull() & (table.open_days != 0))
	).run(as_dict=True)
	days: dict[str, set] = {}
	for row in rows:
		found = {start.replace(day=number) for number in days_of(frappe.utils.cint(row.open_days))}
		days.setdefault(row.subscription, set()).update(day for day in found if start <= day <= end)
	return days


def _invoice_row(row, start, end, service: str | None) -> dict:
	return {
		"waiver": row.waiver,
		"subscription": row.subscription,
		"service": (service or row.subscription)[:SERVICE_NAME_LENGTH],
		"from_date": max(row.from_date, frappe.utils.getdate(start)),
		"to_date": min(row.to_date, frappe.utils.getdate(end)),
		"days": len(row.dates),
		"plan_price_waived": row.price,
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
