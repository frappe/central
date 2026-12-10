# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.utils import add_days, format_date, now_datetime

from central.billing.payments.setup_lockout import FAILURE_EVENTS

# A team that has not paid or added a working method this many days after its first failure
# counts as lost. Customers and marketing uses the same window.
RECOVERY_DAYS = 30

# Alert this many days after the first failure, so an operator has time to reach the team.
RISK_AFTER_DAYS = 20


def first_payments_at_risk() -> list[dict]:
	"""A new team's first payment failed and it has not recovered. In a few days it counts as lost,
	so contact it now: ask it to pay another way or add another card."""
	now = now_datetime()
	first = _first_failures(before=add_days(now, -RISK_AFTER_DAYS))
	window_start = add_days(now, -RECOVERY_DAYS)
	open_teams = {team: failure for team, failure in first.items() if failure.failed_at >= window_start}
	recovered = _recovered_or_internal(list(open_teams))
	return [
		{
			"alert": "first_payment_at_risk",
			"doctype": "Team",
			"subject": team,
			"team": None,
			"detail": _detail(failure),
		}
		for team, failure in sorted(open_teams.items(), key=lambda item: item[1].failed_at)
		if team not in recovered
	]


def _first_failures(before) -> dict:
	"""The first failed setup, method check, top-up or invoice payment of each team, up to `before`."""
	event = frappe.qb.DocType("Billing Event")
	events = (
		frappe.qb.from_(event)
		.select(event.team, event.occurred_at.as_("failed_at"), event.reason.as_("code"))
		.where(event.event_type.isin(FAILURE_EVENTS) & (event.occurred_at < before))
		.run(as_dict=True)
	)
	attempts = frappe.get_all(
		"Payment Attempt",
		filters={"status": "Failed", "creation": ["<", before]},
		fields=["team", "creation as failed_at", "failure_code as code"],
	)
	first = {}
	for failure in sorted(events + attempts, key=lambda row: row.failed_at):
		if failure.team:
			first.setdefault(failure.team, failure)
	return first


def _recovered_or_internal(teams: list[str]) -> set[str]:
	"""Teams that paid money or added a working method at any time, and our own teams."""
	if not teams:
		return set()
	paid_invoices = frappe.get_all(
		"Invoice",
		filters={"team": ["in", teams], "status": "Paid", "invoice_type": "Billable"},
		or_filters={"amount_paid": [">", 0], "advance_applied": [">", 0]},
		pluck="team",
	)
	top_ups = frappe.get_all(
		"Credit Ledger Entry",
		filters={"team": ["in", teams], "entry_type": "Credit", "paid_in": 1},
		pluck="team",
	)
	methods = frappe.get_all(
		"Payment Method", filters={"team": ["in", teams], "validated_at": ["is", "set"]}, pluck="team"
	)
	internal = frappe.get_all(
		"Billing Profile", filters={"team": ["in", teams], "is_internal": 1}, pluck="team"
	)
	return set(paid_invoices) | set(top_ups) | set(methods) | set(internal)


def _detail(failure) -> str:
	lost_on = format_date(add_days(failure.failed_at, RECOVERY_DAYS))
	return (
		f"First payment failed on {format_date(failure.failed_at)} ({failure.code or 'no code'}). "
		f"Counts as lost on {lost_on}."
	)
