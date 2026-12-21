# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from typing import NamedTuple

import frappe
from frappe.query_builder import Order
from frappe.utils import flt, get_datetime, get_first_day, getdate

from central.billing.catalog.subscriptions import (
	CLOSING_CHANGE_TYPES,
	active_segments,
	latest_segment_by_subscription,
)
from central.billing.doctype.invoice.invoice import is_owed, live_criterion
from central.billing.revenue.exchange_rates import to_inr

PAYING = "Paying"
OWING = "Owing"
NOT_CHARGED_YET = "Not Charged Yet"
FREE_CREDIT_ONLY = "Free Credit Only"
PAYER_STATES = (PAYING, OWING, NOT_CHARGED_YET, FREE_CREDIT_ONLY)

# Credit a customer bought with money, as against promotional credit.
PURCHASED_CREDIT = ("Top-up", "Payment Method")
# An invoice that tells how a team pays. Waived and Cancelled invoices tell nothing.
SETTLING_STATUSES = ("Outstanding", "Overdue", "Paid")


class Payer(NamedTuple):
	"""How a team pays: its state, and the share of its latest invoices that money paid."""

	state: str
	money_share: float


def payer_states(teams: set, at=None) -> dict[str, Payer]:
	"""The payer state of each team at `at`, or now, from its latest invoices: those of its latest month
	for a period that began before `at`.

	1. Owing when one of them is issued and unpaid and money paid none of it.
	2. Paying when money paid part of them.
	3. Not Charged Yet when the team has a payment method or bought credit.
	4. Free Credit Only.
	Money is a payment method, bought credit, the tax paid from bought credit and TDS."""
	if not teams:
		return {}
	latest = _latest_invoices(list(teams), at)
	can_pay = _teams_that_can_pay(list(teams))
	return {team: _payer(latest.get(team, []), team in can_pay) for team in teams}


def _payer(invoices: list, can_pay: bool) -> Payer:
	# A paid month-end invoice does not hide an unpaid cut of the same month.
	if any(is_owed(invoice) and not _money_paid(invoice) for invoice in invoices):
		return Payer(OWING, 0.0)
	share = money_share(invoices)
	if share:
		return Payer(PAYING, share)
	return Payer(NOT_CHARGED_YET if can_pay else FREE_CREDIT_ONLY, 0.0)


def money_share(invoices: list) -> float:
	"""The part of the invoices' total that money paid, from 0 to 1. Free credit and the unpaid rest count as 0."""
	total = sum(flt(invoice.total) for invoice in invoices)
	return sum(_money_paid(invoice) for invoice in invoices) / total if total > 0 else 0.0


def _money_paid(invoice) -> float:
	"""What money paid of the invoice, up to its total."""
	money = (
		flt(invoice.amount_paid)
		+ flt(invoice.advance_applied)
		+ flt(invoice.advance_tax_applied)
		+ flt(invoice.tds_amount)
	)
	return min(money, flt(invoice.total))


def _latest_invoices(teams: list, at) -> dict[str, list]:
	"""Each team's Billable invoices that are Outstanding, Overdue or Paid, with a total above 0, of its latest month,
	for a period that began before `at`.

	A cut and the month-end invoice after it both start in the month, so both count."""
	invoice = frappe.qb.DocType("Invoice")
	query = (
		frappe.qb.from_(invoice)
		.select(
			invoice.team,
			invoice.period_start,
			invoice.status,
			invoice.due_date,
			invoice.total,
			invoice.amount_paid,
			invoice.advance_applied,
			invoice.advance_tax_applied,
			invoice.tds_amount,
		)
		.where(invoice.team.isin(teams))
		.where(live_criterion(invoice))
		.where(invoice.status.isin(SETTLING_STATUSES))
		.where(invoice.total > 0)
		.orderby(invoice.period_start, order=Order.desc)
	)
	if at:
		query = query.where(invoice.period_start < getdate(at))
	latest: dict[str, list] = {}
	for row in query.run(as_dict=True):
		row.month = get_first_day(row.period_start)
		invoices = latest.setdefault(row.team, [])
		if not invoices or invoices[0].month == row.month:
			invoices.append(row)
	return latest


def _teams_that_can_pay(teams: list) -> set:
	"""Teams with an active payment method or credit they bought with money."""
	with_method = frappe.get_all(
		"Payment Method", filters={"team": ["in", teams], "status": "Active"}, pluck="team"
	)
	bought = frappe.get_all(
		"Credit Ledger Entry",
		filters={"team": ["in", teams], "entry_type": "Credit", "reference_type": ["in", PURCHASED_CREDIT]},
		pluck="team",
	)
	return {*with_method, *bought}


def run_rates_at(month, at=None) -> dict:
	"""Each team's open subscriptions at `at`, or now, as {team: {subscription: monthly list price in INR}}.

	This is the run rate: what the subscriptions would bill a month if every team paid in full."""
	never_live = _never_live()
	teams: dict = {}
	for segment in active_segments({}, during=(at, at) if at else None):
		if segment.subscription not in never_live:
			rate = flt(to_inr(segment.locked_rate, segment.currency, month))
			teams.setdefault(segment.team, {})[segment.subscription] = rate
	return teams


def _never_live() -> set:
	"""Disabled subscriptions with an open segment: ordered or deferred, never running.

	A closed month cannot tell when a subscription went live, so it counts one that a later
	month enabled from its Created change."""
	disabled = frappe.get_all("Subscription", filters={"enabled": 0}, pluck="name")
	latest = latest_segment_by_subscription(disabled)
	return {name for name, segment in latest.items() if segment.change_type not in CLOSING_CHANGE_TYPES}


def mrr_now(internal: set) -> dict:
	"""MRR and run rate of external teams now, in INR, with the run rate and team count of each payer state.

	MRR is each team's run rate times the money share of its latest invoices, so free credit counts as a discount."""
	rates = {team: sum(subscriptions.values()) for team, subscriptions in run_rates_at(_this_month()).items()}
	rates = {team: rate for team, rate in rates.items() if team not in internal and rate}
	payers = payer_states(set(rates))
	return payer_split(
		(rate, rate * payers[team].money_share, payers[team].state) for team, rate in rates.items()
	)


def payer_split(teams) -> dict:
	"""Sum (run rate, MRR, payer state) per team into MRR, run rate, and each state's run rate and team count."""
	figures = {"mrr": 0.0, "run_rate": 0.0}
	for state in PAYER_STATES:
		figures.update({state_field("run_rate", state): 0.0, state_field("teams", state): 0})
	for run_rate, mrr, state in teams:
		figures["mrr"] += flt(mrr)
		figures["run_rate"] += flt(run_rate)
		figures[state_field("run_rate", state)] += flt(run_rate)
		figures[state_field("teams", state)] += 1
	return {key: flt(value, 2) if isinstance(value, float) else value for key, value in figures.items()}


def state_field(prefix: str, state: str) -> str:
	"""The snapshot field of one payer state, such as `run_rate_not_charged_yet`."""
	return f"{prefix}_{frappe.scrub(state)}"


def _this_month():
	return get_first_day(get_datetime())
