# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Commitment discount at invoice generation (issue #30).

A team-level Commitment is a fixed-bundle spend floor held for a term. While the
period's fixed-bundle spend meets the floor, the invoice's bundle spend is
discounted by `discount_pct`. The floor and the discount are measured on
fixed-bundle lines only (`resource_type == "bundle"`) — metered usage and
one-off add-ons are variable and bill at list. The discount reduces the taxable
base (see billing.py); it does not touch the line items or `subtotal`.

Breach detection + clawback is issue #31.
"""

import datetime
from dataclasses import dataclass

import frappe
from frappe.query_builder.functions import Count, Sum

from central.billing.doctype.invoice.invoice import CANCELLED
from central.billing.revenue.usage_rating import days_in_month
from central.billing.states import transition

BUNDLE = "bundle"


@dataclass
class BundleSpend:
	"""The fixed-bundle spend of some days of one month, and the commitment discount those days already got.

	`invoice_amount` is the part of the spend that the rated invoice bills. `plan_price_waived` is the plan price
	that incident waivers took off these days: it counts toward the floor, but no discount is given on it.
	`line_count` counts the bundle lines, and the plan lines that the waived subscriptions have with no waived day.
	"""

	amount: float
	invoice_amount: float
	line_count: int
	days: int
	start: datetime.date
	discount_given: float = 0.0
	plan_price_waived: float = 0.0


def active_commitment(team: str, on_date=None) -> dict | None:
	"""The team's Active commitment whose term covers `on_date` (default today).

	Returns the commitment fields, or None when the team has no active commitment
	in force for that date.
	"""
	on_date = frappe.utils.getdate(on_date) if on_date else frappe.utils.getdate()
	row = frappe.db.get_value(
		"Commitment",
		{"team": team, "status": "Active"},
		["name", "floor", "discount_pct", "term_months", "started_at"],
		as_dict=True,
	)
	if not row:
		return None
	if row.started_at:
		start = frappe.utils.getdate(row.started_at)
		end = frappe.utils.add_months(start, int(row.term_months or 0))
		if not (start <= on_date < end):
			return None
	return row


def fixed_bundle_spend(lines: list[dict]) -> float:
	"""Sum of the fixed-bundle line amounts (the floor/discount base)."""
	return frappe.utils.flt(sum(line["amount"] for line in lines if line.get("resource_type") == BUNDLE), 2)


def discount_enjoyed(team: str, since) -> float:
	"""Total commitment discount already applied to the team's invoices since a
	date — the amount a breach must repay (issue #31).
	"""
	rows = frappe.get_all(
		"Invoice",
		filters={"team": team, "period_start": [">=", since], "status": ["!=", "Cancelled"]},
		pluck="commitment_discount",
	)
	return frappe.utils.flt(sum(frappe.utils.flt(r) for r in rows), 2)


def is_floor_met(spend: BundleSpend, floor: float) -> bool:
	"""Whether the fixed-bundle spend and the plan price waived meet the monthly floor scaled to the days they cover.

	A whole month compares with the exact floor, so a monthly invoice never sees rounding drift.
	"""
	month_days = days_in_month(spend.start)
	floor = frappe.utils.flt(floor)
	amount = frappe.utils.flt(spend.amount + spend.plan_price_waived, 2)
	if spend.days == month_days:
		return amount >= floor

	# Each bundle line, and each plan line under the plan price waived, is rounded to 2 places on its own,
	# so allow half a minor unit per line.
	return amount + 0.005 * spend.line_count >= floor * spend.days / month_days


def resolve_commitment(
	team: str,
	lines: list[dict],
	period_start,
	period_end,
	plan_price_waived: float = 0.0,
	plan_lines_before_waiver: int = 0,
) -> dict:
	"""Discount and clawback for an invoice under the team's active commitment.

	1. A month-end invoice ends on the last day of its month. It judges the whole month: its own bundle lines
	   and those of the team's earlier live invoices of the month. The floor is scaled to the days they bill.
	   The plan price that incident waivers took off (`plan_price_waived` for this invoice) counts toward the floor.
	   The floor allows rounding for each plan line that the waived subscriptions have with no waived day
	   (`plan_lines_before_waiver` for this invoice).
	2. Any other invoice, such as a cut, judges only its own bundle lines and days.
	3. The commitment is the one active on the first day judged. With none, discount and clawback are 0.
	4. Floor met: discount = `discount_pct` of the billed bundle spend, less the commitment discount that the earlier
	   invoices of the month got, never below 0. So the month-end invoice makes up a discount a cut missed.
	   The discount is never more than the invoice's own bundle spend.
	5. Floor missed on a month-end invoice: no discount. The clawback repays the discount enjoyed since the
	   commitment started, a cut's discount included, and the commitment name comes back so the caller marks it
	   Breached.
	6. Floor missed on any other invoice: no discount, no clawback and no breach. Only a month-end invoice can
	   break a commitment.

	TODO(billing-group): a commitment is team-level, but with Billing-Group
	partitioning a team can receive several invoices in a period. Decided for v1:
	the commitment applies only to the consolidated invoice — group invoices bill
	at full rate, uncommitted. Revisit if partners need it to allocate across group
	invoices too. This runs per invoice on that invoice's own lines, so a group
	invoice's lines simply never see a discount today.
	"""
	result = {"discount": 0.0, "clawback": 0.0, "breach": None}
	is_month_end = _is_month_end(period_end)
	if is_month_end:
		spend = _month_spend(
			team, lines, period_start, period_end, plan_price_waived, plan_lines_before_waiver
		)
	else:
		spend = _invoice_spend(lines, period_start, period_end, plan_price_waived, plan_lines_before_waiver)

	commitment = active_commitment(team, spend.start)
	if not commitment:
		return result

	if is_floor_met(spend, commitment.floor):
		result["discount"] = _discount(spend, commitment.discount_pct)
	elif is_month_end:
		result["clawback"] = discount_enjoyed(team, commitment.started_at)
		result["breach"] = commitment.name
	return result


def mark_breached(commitment: dict) -> None:
	"""Flip a breached commitment to Breached so later periods get no discount.

	No-op when the period did not breach. Idempotent — invoice generation is
	idempotent per (team, period), so this never double-applies.
	"""
	if commitment.get("breach"):
		doc = frappe.get_doc("Commitment", commitment["breach"])
		transition(doc, "Breached", actor="scheduler", reason="commitment period breached")
		doc.save(ignore_permissions=True)


def _is_month_end(period_end) -> bool:
	"""Whether the period ends on the last day of its month."""
	period_end = frappe.utils.getdate(period_end)
	return period_end == frappe.utils.get_last_day(period_end)


def _days(period_start, period_end) -> int:
	"""The number of days of a period, both ends included."""
	return (frappe.utils.getdate(period_end) - frappe.utils.getdate(period_start)).days + 1


def _invoice_spend(
	lines: list[dict],
	period_start,
	period_end,
	plan_price_waived: float = 0.0,
	plan_lines_before_waiver: int = 0,
) -> BundleSpend:
	"""The fixed-bundle spend and the plan price waived of the invoice that is rated now."""
	amount = fixed_bundle_spend(lines)
	return BundleSpend(
		amount=amount,
		invoice_amount=amount,
		line_count=sum(1 for line in lines if line.get("resource_type") == BUNDLE) + plan_lines_before_waiver,
		days=_days(period_start, period_end),
		start=frappe.utils.getdate(period_start),
		plan_price_waived=frappe.utils.flt(plan_price_waived),
	)


def _month_spend(
	team: str,
	lines: list[dict],
	period_start,
	period_end,
	plan_price_waived: float = 0.0,
	plan_lines_before_waiver: int = 0,
) -> BundleSpend:
	"""The fixed-bundle spend and the plan price waived of this invoice and of the team's earlier live invoices of its month.

	A cancelled invoice is left out, so the days it forgave are not counted against the floor.
	"""
	spend = _invoice_spend(lines, period_start, period_end, plan_price_waived, plan_lines_before_waiver)
	if spend.start.day == 1:
		return spend

	for part in _earlier_parts(team, spend.start):
		spend.amount = frappe.utils.flt(spend.amount + frappe.utils.flt(part.amount), 2)
		spend.plan_price_waived = frappe.utils.flt(
			spend.plan_price_waived + frappe.utils.flt(part.plan_price_waived), 2
		)
		spend.line_count += part.line_count + frappe.utils.cint(part.plan_lines_before_waiver)
		spend.days += _days(part.period_start, part.period_end)
		spend.start = min(spend.start, frappe.utils.getdate(part.period_start))
		spend.discount_given = frappe.utils.flt(
			spend.discount_given + frappe.utils.flt(part.commitment_discount), 2
		)
	return spend


def _earlier_parts(team: str, period_start: datetime.date) -> list[dict]:
	"""The team's live invoices that end before `period_start` in its month, each with its bundle spend.

	One row for each invoice. An invoice with no bundle line still gives its days, its discount, its plan price waived
	and its plan lines before the waiver.
	"""
	invoice = frappe.qb.DocType("Invoice")
	item = frappe.qb.DocType("Invoice Line Item")
	is_bundle_line = (
		(item.parent == invoice.name) & (item.parenttype == "Invoice") & (item.resource_type == BUNDLE)
	)
	return (
		frappe.qb.from_(invoice)
		.left_join(item)
		.on(is_bundle_line)
		.select(
			invoice.period_start,
			invoice.period_end,
			invoice.commitment_discount,
			invoice.plan_price_waived,
			invoice.plan_lines_before_waiver,
			Sum(item.amount).as_("amount"),
			Count(item.name).as_("line_count"),
		)
		.where(invoice.team == team)
		.where(invoice.status != CANCELLED)
		.where(invoice.period_start >= frappe.utils.get_first_day(period_start))
		.where(invoice.period_end < period_start)
		.groupby(
			invoice.name,
			invoice.period_start,
			invoice.period_end,
			invoice.commitment_discount,
			invoice.plan_price_waived,
			invoice.plan_lines_before_waiver,
		)
		.run(as_dict=True)
	)


def _discount(spend: BundleSpend, discount_pct: float) -> float:
	"""`discount_pct` of the billed bundle spend, less the commitment discount its days already got.

	The result is never below 0. It is never more than the bundle spend of the rated invoice, so the discount
	does not decrease the other lines of that invoice.
	"""
	discount = frappe.utils.flt(
		spend.amount * frappe.utils.flt(discount_pct) / 100.0 - spend.discount_given, 2
	)
	return max(min(discount, spend.invoice_amount), 0.0)
