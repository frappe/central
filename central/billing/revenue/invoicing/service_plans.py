# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The fixed lines of a service plan that has a price and no server (ADR 0031).

A team can subscribe to a service's own plan, such as an AI plan or a bundle. Its subscription
has no server, snapshot or public IP, so it has no cluster. When the plan's category is Fixed,
it still bills its price: by time when the category leaves `billing_interval` blank, Hourly or
Daily, as a server's plan does, or once for the month when it says Monthly. A Metered category
never gets a fixed line: its `locked_rate` is a unit rate, and it bills only through usage.
"""

from datetime import timedelta

import frappe

from central.billing.doctype.subscription_change.subscription_change import CLOSING_CHANGE_TYPES

# A Fixed category with this interval bills the plan held when the month ends.
MONTHLY = "Monthly"


def fixed_intervals(subscriptions: list) -> dict[str, str]:
	"""The category's `billing_interval` of each subscription whose plan is in a Fixed category,
	by subscription. Subscriptions on a Metered category are left out."""
	plans = {s.plan for s in subscriptions if s.plan}
	if not plans:
		return {}
	plan, category = frappe.qb.DocType("Plan"), frappe.qb.DocType("Plan Category")
	rows = (
		frappe.qb.from_(plan)
		.join(category)
		.on(plan.category == category.name)
		.select(plan.name, category.billing_interval)
		.where(plan.name.isin(list(plans)) & (category.billing_type == "Fixed"))
		.run(as_dict=True)
	)
	interval_of = {row.name: row.billing_interval or "" for row in rows}
	return {s.name: interval_of[s.plan] for s in subscriptions if s.plan in interval_of}


def month_lines(sub, changes: list, bounds, explain: bool = False) -> list[dict]:
	"""The full price of the plan held when the UTC month ends, at its locked rate, never split
	by days.

	1. Only the invoice that ends on the month's last day carries it. An invoice for part of a
	   month leaves it to the month-end invoice, so the price is charged once.
	2. A plan whose end took effect before the month ended bills nothing for that month.
	3. The month is UTC, because the services count a plan's allowance by the UTC month.
	"""
	from central.billing.revenue.usage_ledger import utc_day_start

	if bounds.pe != frappe.utils.get_last_day(bounds.pe):
		return []
	month_end = utc_day_start(bounds.pe + timedelta(days=1))
	held = _held_before(changes, month_end)
	if not held:
		return []
	rate = frappe.utils.flt(held.locked_rate)
	line = {
		"subscription_resource": sub.server_id or sub.service_subject,
		"plan": held.new_value,
		"cluster": None,
		"resource_type": "bundle",
		"unit": "month",
		"quantity": 1,
		"rate": rate,
		"days": None,
		"hours": None,
		"period_from": utc_day_start(frappe.utils.get_first_day(bounds.pe)),
		"period_to": month_end,
		"amount": frappe.utils.flt(rate, 2),
	}
	if explain:
		line["derivation"] = {
			"mode": "Monthly",
			"why": "the plan's category bills the full price of the plan held when the month ends",
			"rate_locked_at": str(held.effective_at),
			"locked_rate": rate,
			"month_ends_at": str(month_end),
		}
	return [line]


def _held_before(changes: list, moment):
	"""The change that opened the plan held just before `moment`, or None when no plan was held
	then. `changes` is in effective order."""
	before = [change for change in changes if frappe.utils.get_datetime(change.effective_at) < moment]
	if not before or before[-1].change_type in CLOSING_CHANGE_TYPES or before[-1].locked_rate is None:
		return None
	return before[-1]
