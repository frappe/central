# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The fixed lines of a service plan that has a price and no server (ADR 0031).
`lines.team_line_items` calls it for each team."""

from datetime import timedelta

import frappe

from central.billing.doctype.subscription_change.subscription_change import CLOSING_CHANGE_TYPES
from central.billing.revenue import waivers

# A Fixed category with this interval bills the plan held when the period ends, for its days of the month.
MONTHLY = "Monthly"


def fixed_intervals(subscriptions: list) -> dict[str, str]:
	"""The category's `billing_interval` of each service plan subscription whose plan is in a
	Fixed category, by subscription. A subscription on a Metered category is left out. A
	subscription with a server, snapshot or public IP is left out too, also when its cluster
	is not known: it bills only in its cluster."""
	subscriptions = [s for s in subscriptions if not _has_server_resource(s)]
	interval_of = _fixed_plan_intervals({s.plan for s in subscriptions if s.plan})
	return {s.name: interval_of[s.plan] for s in subscriptions if s.plan in interval_of}


def _fixed_plan_intervals(plans: set) -> dict[str, str]:
	"""The category's `billing_interval` of each plan among `plans` in a Fixed category."""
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
	return {row.name: row.billing_interval or "" for row in rows}


def _has_server_resource(sub) -> bool:
	"""True when the subscription bills a server, a snapshot or a public IP."""
	return bool(sub.server_id or sub.vm_snapshot or sub.public_ip_server)


def month_lines(sub, changes: list, bounds, explain: bool = False, waived: set = frozenset()) -> list[dict]:
	"""The price of the plan held when the period ends, at its locked rate, for the period's share of the UTC month.

	1. A whole month bills the full price. An invoice cut before the month ends bills its days
	   at the price of the plan held at the cut, and the next invoice bills the rest of the month.
	2. A plan whose end took effect before the period ended bills nothing for that period.
	3. The month is UTC, because the services count a plan's allowance by the UTC month.
	4. A `waived` day bills nothing. Each run of the other days is a line of its own, so its dates stay true.
	"""
	from central.billing.revenue.usage_ledger import utc_day_start

	period_end = utc_day_start(bounds.pe + timedelta(days=1))
	held = _held_before(changes, period_end)
	if not held:
		return []
	days = [bounds.ps + timedelta(days=number) for number in range((bounds.pe - bounds.ps).days + 1)]
	return [_month_line(sub, held, run, bounds, explain) for run in waivers.runs_without(days, waived)]


def _month_line(sub, held, run: list, bounds, explain: bool) -> dict:
	"""The plan's price for the share of the month that one run of days makes up."""
	from central.billing.revenue.usage_ledger import utc_day_start

	rate = frappe.utils.flt(held.locked_rate)
	share = len(run) / bounds.day_units
	line = {
		"subscription_resource": sub.server_id or sub.service_subject,
		"plan": held.new_value,
		"cluster": None,
		"resource_type": "bundle",
		"unit": "month",
		# The share of the month, rounded. The amount bills the exact share; the accounting sync sends quantity 1.
		"quantity": frappe.utils.flt(share, 4),
		"rate": rate,
		"days": None if share == 1 else len(run),
		"hours": None,
		"period_from": utc_day_start(run[0]),
		"period_to": utc_day_start(run[-1] + timedelta(days=1)),
		"amount": frappe.utils.flt(rate * share, 2),
	}
	if explain:
		line["derivation"] = {
			"mode": "Monthly",
			"why": "the plan's category bills the price of the plan held when the period ends, for its days of the month",
			"rate_locked_at": str(held.effective_at),
			"locked_rate": rate,
			"days": len(run),
			"days_in_month": bounds.day_units,
			"period_ends_at": str(utc_day_start(bounds.pe + timedelta(days=1))),
		}
	return line


def _held_before(changes: list, moment):
	"""The change that opened the plan held just before `moment`, or None when no plan was held
	then. `changes` is in effective order."""
	before = [change for change in changes if frappe.utils.get_datetime(change.effective_at) < moment]
	if not before or before[-1].change_type in CLOSING_CHANGE_TYPES or before[-1].locked_rate is None:
		return None
	return before[-1]
