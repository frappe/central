# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The waiver rows of an invoice. `generate.rate_team_period` calls it for each period it rates."""

import frappe

from central.billing.revenue import waivers
from central.billing.revenue.invoicing.lines import plan_totals

# The length of the Data field that keeps the service name on the invoice.
SERVICE_NAME_LENGTH = 140


def invoice_rows(team: str, start, end, changes=None, lock: bool = False) -> list[dict]:
	"""The waivers an invoice for `start` to `end` applies: one row for each waiver and subscription.

	1. A day that two waivers of one subscription cover counts on the older waiver.
	2. The plan price of a row is what its days take off the subscription's plan lines. The rows of one
	   subscription add up to its plan lines with no waived day less its plan lines without its waived days."""
	rows = [row for row in _attributed(waivers.covering(team, start, end, lock), start, end) if row.dates]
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


def _invoice_row(row, start, end, price: float, service: str | None) -> dict:
	return {
		"waiver": row.waiver,
		"subscription": row.subscription,
		"service": (service or row.subscription)[:SERVICE_NAME_LENGTH],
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
