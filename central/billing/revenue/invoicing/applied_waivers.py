# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The waiver rows of an invoice. `generate.rate_team_period` calls it for each period it rates."""

from dataclasses import dataclass, field

import frappe

from central.billing.catalog.commitments import BUNDLE
from central.billing.revenue import waivers
from central.billing.revenue.invoicing.lines import PlanLines
from central.billing.revenue.usage_month_days import open_usage_days

# The length of the Data field that keeps the service name on the invoice.
SERVICE_NAME_LENGTH = 140


@dataclass
class InvoiceWaivers:
	"""The waiver rows of an invoice, and the plan lines that its subscriptions with a plan price waived have with no
	waived day. The commitment floor allows rounding for each of those lines."""

	rows: list[dict] = field(default_factory=list)
	plan_lines_before_waiver: int = 0


def invoice_rows(team: str, start, end, changes=None, lock: bool = False) -> InvoiceWaivers:
	"""The waivers an invoice for `start` to `end` applies: one row for each run of consecutive days of a waiver
	and subscription.

	1. A day that two waivers of one subscription cover counts on the older waiver.
	2. A row counts only the days on which it takes a charge off its subscription: a day a plan of it held, or a
	   day with usage that no invoice billed yet, which the usage recount leaves out. A waiver with none makes no row.
	3. The days that a waiver counts on a subscription make one row for each run of consecutive days.
	4. The plan price of a row is what its days take off the subscription's plan lines after the days of the rows
	   before it: the rows of older waivers, then the earlier runs. The rows of one subscription add up to its plan
	   lines with no waived day less its plan lines without its waived days.
	5. `plan_lines_before_waiver` counts the plan lines with no day left out of each subscription whose rows take
	   a plan price off."""
	rows = [row for row in _attributed(waivers.covering(team, start, end, lock), start, end) if row.dates]
	if not rows:
		return InvoiceWaivers()
	plans = PlanLines(team, start, end, list({row.subscription for row in rows}), changes)
	rows = _runs(_charged(rows, plans, start, end))
	if not rows:
		return InvoiceWaivers()
	_price(rows, plans)
	names = _service_names({row.subscription for row in rows})
	return InvoiceWaivers(
		rows=[_invoice_row(row, names.get(row.subscription)) for row in rows],
		plan_lines_before_waiver=_plan_lines_before_waiver(rows, plans),
	)


def _attributed(rows: list, start, end) -> list:
	"""Each row with the days it takes off, `dates`: its days that no older waiver of its subscription covers."""
	seen: dict[str, set] = {}
	for row in rows:
		taken = seen.setdefault(row.subscription, set())
		row.dates = waivers.covered_days(row, start, end) - taken
		taken |= row.dates
	return rows


def _charged(rows: list, plans: PlanLines, start, end) -> list:
	"""The rows that take a charge off, each with only the days on which it does."""
	subscriptions = {row.subscription for row in rows}
	usage = open_usage_days(subscriptions, start, end)
	charged = {name: plans.get_days(name) | usage.get(name, set()) for name in subscriptions}
	for row in rows:
		row.dates &= charged[row.subscription]
	return [row for row in rows if row.dates]


def _runs(rows: list) -> list:
	"""Each row as one row for each run of its consecutive days, in date order."""
	return [
		frappe._dict(row, dates=set(run))
		for row in rows
		for run in waivers.runs_without(sorted(row.dates), set())
	]


def _price(rows: list, plans: PlanLines) -> None:
	"""Set the plan price each row takes off: its subscription's plan lines without the days of the rows before it,
	less those lines without its own days too."""
	before: dict[str, tuple[set, float]] = {}
	for row in rows:
		days, total = before.get(row.subscription) or (set(), plans.get_total(row.subscription))
		days = days | row.dates
		rest = plans.get_total(row.subscription, days)
		row.price = frappe.utils.flt(total - rest, 2)
		before[row.subscription] = (days, rest)


def _plan_lines_before_waiver(rows: list, plans: PlanLines) -> int:
	"""The plan lines that the subscriptions with a plan price waived have with no waived day."""
	waived = {row.subscription for row in rows if row.price > 0}
	return sum(1 for name in waived for line in plans.get_lines(name) if line["resource_type"] == BUNDLE)


def _invoice_row(row, service: str | None) -> dict:
	return {
		"waiver": row.waiver,
		"subscription": row.subscription,
		"service": (service or row.subscription)[:SERVICE_NAME_LENGTH],
		"from_date": min(row.dates),
		"to_date": max(row.dates),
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
