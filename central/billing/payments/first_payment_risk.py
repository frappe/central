# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from typing import NamedTuple

import frappe
from frappe.query_builder.functions import IfNull, Min
from frappe.utils import add_days, format_date, get_datetime, now_datetime

from central.billing.payments.setup_lockout import SETUP_FAILED_EVENT, TOP_UP_DECLINED_EVENT

# A team that has not paid or added a working method this many days after its first failure
# counts as lost. Customers and marketing uses the same window.
RECOVERY_DAYS = 30

# Alert this many days after the first failure, so an operator has time to reach the team.
RISK_AFTER_DAYS = 20


class Source(NamedTuple):
	"""A query of team rows, the time column to read, and the failure code column if any."""

	query: object
	table: object
	at: object
	code: object = None


def first_payments_at_risk() -> list[dict]:
	"""A new team's first payment failed and it has not recovered. In a few days it counts as lost,
	so contact it now: ask it to pay another way or add another card.

	It follows the workbook query `billing-first-payment-journey-query`: an alert is a team whose
	journey is "Window still open" and whose first failure is RISK_AFTER_DAYS old or more."""
	now = now_datetime()
	failures = _first_failures_between(add_days(now, -RECOVERY_DAYS), add_days(now, -RISK_AFTER_DAYS))
	settled = _settled_teams(failures)
	return [
		{
			"alert": "first_payment_at_risk",
			"doctype": "Team",
			"subject": failure.team,
			"team": None,
			"detail": _detail(failure),
		}
		for failure in sorted(failures.values(), key=lambda failure: failure.failed_at)
		if failure.team not in settled
	]


def _first_failures_between(since, until) -> dict:
	"""The first failure of each team whose first failure is after `since` and not after `until`."""
	sources = _failure_sources()
	in_window = {}
	for source in sources:
		rows = (
			source.query.select(source.table.team, source.at.as_("failed_at"), source.code.as_("code"))
			.where(source.table.team.isnotnull() & (source.at > since) & (source.at <= until))
			.run(as_dict=True)
		)
		for row in rows:
			if row.team not in in_window or row.failed_at < in_window[row.team].failed_at:
				in_window[row.team] = row

	# A team that failed before `since` too has its first failure outside the window.
	first = _earliest_by_team(sources, list(in_window))
	return {team: row for team, row in in_window.items() if first[team] >= row.failed_at}


def _failure_sources() -> list[Source]:
	"""The failures of the journey query."""
	event = frappe.qb.DocType("Billing Event")
	attempt = frappe.qb.DocType("Payment Attempt")
	method_failed = (event.subject_doctype == "Payment Method") & (
		(event.event_type == SETUP_FAILED_EVENT) | (event.to_state == "Failed")
	)
	top_up_declined = (event.subject_doctype == "Top-up Order") & (event.event_type == TOP_UP_DECLINED_EVENT)
	return [
		Source(
			frappe.qb.from_(event).where(method_failed | top_up_declined),
			event,
			event.occurred_at,
			event.reason,
		),
		Source(
			frappe.qb.from_(attempt).where(attempt.status == "Failed"),
			attempt,
			IfNull(attempt.completed_at, attempt.creation),
			attempt.failure_code,
		),
	]


def _settled_teams(failures: dict) -> set[str]:
	"""Teams the journey does not count as "Window still open", in this order:
	1. Our own teams, which are not billed directly.
	2. Teams that paid money or validated a method before the first failure or within RECOVERY_DAYS of it."""
	teams = list(failures)
	if not teams:
		return set()

	internal = frappe.get_all(
		"Billing Profile", filters={"team": ["in", teams], "is_internal": 1}, pluck="team"
	)
	first_settled = _earliest_by_team(_recovery_sources(), teams)
	recovered = {
		team
		for team, failure in failures.items()
		if team in first_settled and first_settled[team] <= add_days(failure.failed_at, RECOVERY_DAYS)
	}
	return set(internal) | recovered


def _recovery_sources() -> list[Source]:
	"""Money paid and payment methods validated, as the journey query counts them."""
	invoice = frappe.qb.DocType("Invoice")
	credit = frappe.qb.DocType("Credit Ledger Entry")
	method = frappe.qb.DocType("Payment Method")
	paid_invoices = frappe.qb.from_(invoice).where(
		(invoice.status == "Paid")
		& (invoice.invoice_type == "Billable")
		& ((invoice.amount_paid > 0) | (invoice.advance_applied > 0))
	)
	paid_in_credit = frappe.qb.from_(credit).where((credit.entry_type == "Credit") & (credit.paid_in == 1))
	return [
		Source(paid_invoices, invoice, invoice.paid_at),
		Source(paid_in_credit, credit, credit.creation),
		Source(frappe.qb.from_(method), method, method.validated_at),
	]


def _earliest_by_team(sources: list[Source], teams: list[str]) -> dict:
	"""The earliest time per team across the sources. One grouped query per source."""
	earliest = {}
	if not teams:
		return earliest
	for source in sources:
		rows = (
			source.query.select(source.table.team, Min(source.at))
			.where(source.table.team.isin(teams) & source.at.isnotnull())
			.groupby(source.table.team)
			.run()
		)
		for team, at in rows:
			at = get_datetime(at)
			earliest[team] = min(at, earliest.get(team, at))
	return earliest


def _detail(failure) -> str:
	lost_on = format_date(add_days(failure.failed_at, RECOVERY_DAYS))
	return (
		f"First payment failed on {format_date(failure.failed_at)} ({failure.code or 'no code'}). "
		f"Counts as lost on {lost_on}."
	)
