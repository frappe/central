import frappe
from frappe.query_builder.functions import Min
from frappe.utils import add_months, flt, get_datetime, get_first_day

from central.billing.catalog.subscriptions import latest_segment_by_subscription
from central.billing.report._economics import BilledMonth
from central.billing.report._month_figures import month_invoices
from central.billing.report._mrr import OWING, payer_states, run_rates_at
from central.billing.report._revenue import NOT_REVENUE_STATUSES, is_revenue
from central.billing.revenue.exchange_rates import to_inr

BRIDGE_FIELDS = ("new_server_mrr", "removed_server_mrr", "upgrade_mrr", "downgrade_mrr")
MONEY_FIELDS = ("billed", "cash_paid", "paid_by_free_credit", "cost")


SMALL, MEDIUM, LARGE = "Small", "Medium", "Large"


def size_limits(rates: dict, internal: set) -> tuple[float, float] | None:
	"""Where Medium and Large start: the plan prices one third and two thirds up the list of
	distinct monthly prices external teams subscribe to, in INR. A bigger plan moves them up by
	itself. None, and every team Small, while fewer than 3 prices are live."""
	prices = sorted(
		{
			round(rate)
			for team, subscriptions in rates.items()
			if team not in internal
			for rate in subscriptions.values()
			if rate > 0
		}
	)
	if len(prices) < 3:
		return None
	return prices[len(prices) // 3], prices[2 * len(prices) // 3]


def customer_size(run_rate: float, limits: tuple[float, float] | None) -> str | None:
	"""Small, Medium or Large by the team's run rate against `limits`, or None with no run rate."""
	if not run_rate:
		return None
	if limits and run_rate >= limits[1]:
		return LARGE
	return MEDIUM if limits and run_rate >= limits[0] else SMALL


class MonthMovement:
	"""How each team's MRR moved from the start of one month to its end, or to now for the open month.

	MRR is the run rate times the money share of the team's latest invoices at each end. The server
	bridge stays on the run rate. Both ends turn into INR at the rate of the month."""

	def __init__(self, month, at=None):
		self.start = get_first_day(month)
		self.at = get_datetime(at) if at else None
		self.before = run_rates_at(self.start, get_datetime(self.start))
		self.after = run_rates_at(self.start, self.at)
		teams = set(self.before) | set(self.after)
		self.payers_before = payer_states(teams, self.start)
		self.payers_after = payer_states(teams, self.at)
		self.suspended = _suspended_teams(self.start, add_months(self.start, 1))
		self.had_mrr = _teams_with_mrr_before(self.start)
		self.closed_by = self._closing_changes()

	def teams(self, internal: set) -> set:
		"""External teams with a run rate at either end."""
		teams = (self.before.keys() | self.after.keys()) - internal
		return {
			team for team in teams if self._run_rate(self.before, team) or self._run_rate(self.after, team)
		}

	def state(self, team: str) -> dict:
		before, after = self.before.get(team, {}), self.after.get(team, {})
		run_rate, run_rate_last = sum(after.values()), sum(before.values())
		mrr = run_rate * _share(self.payers_after, team)
		last = run_rate_last * _share(self.payers_before, team)
		payer = self.payers_after.get(team)
		return {
			"mrr": flt(mrr, 2),
			"mrr_last_month": flt(last, 2),
			"run_rate": flt(run_rate, 2),
			"run_rate_last_month": flt(run_rate_last, 2),
			"payer_state": payer.state if payer else None,
			"subscriptions": len(after),
			"movement": movement(last, mrr, team in self.had_mrr),
			"churn_reason": self._churn_reason(team, before, run_rate) if last and not mrr else None,
			**{field: flt(value, 2) for field, value in bridge(before, after).items()},
		}

	def _closing_changes(self) -> dict:
		"""The change that closed each subscription open at the start and gone at the end."""
		after = {name for rates in self.after.values() for name in rates}
		gone = [name for rates in self.before.values() for name in rates if name not in after]
		change = frappe.qb.DocType("Subscription Change")
		cutoff = (change.effective_at < self.at) if self.at else None
		return latest_segment_by_subscription(gone, before=cutoff)

	def _churn_reason(self, team: str, before: dict, run_rate: float) -> str:
		"""Why a team that paid at the start pays nothing at the end."""
		if team in self.suspended:
			return "Non-payment"
		if run_rate:
			return "Non-payment" if self.payers_after[team].state == OWING else "Free Credit"
		return self._closed_reason(before)

	def _closed_reason(self, before: dict) -> str:
		"""Paused when every subscription that billed at the start is paused, else Cancelled."""
		changes = [self.closed_by[name].change_type for name in before if name in self.closed_by]
		return "Paused" if changes and all(change == "Paused" for change in changes) else "Cancelled"

	@staticmethod
	def _run_rate(ends: dict, team: str) -> float:
		return sum(ends.get(team, {}).values())


def _share(payers: dict, team: str) -> float:
	payer = payers.get(team)
	return payer.money_share if payer else 0.0


def bridge(before: dict, after: dict) -> dict:
	"""The MRR a team gained or lost from new servers, removed servers, upgrades and downgrades."""
	moved = dict.fromkeys(BRIDGE_FIELDS, 0.0)
	for subscription in before.keys() | after.keys():
		_add_move(moved, before.get(subscription), after.get(subscription))
	return moved


def _add_move(moved: dict, before: float | None, after: float | None) -> None:
	if before is None:
		moved["new_server_mrr"] += after
	elif after is None:
		moved["removed_server_mrr"] += before
	elif after > before:
		moved["upgrade_mrr"] += after - before
	else:
		moved["downgrade_mrr"] += before - after


def movement(last: float, mrr: float, had_mrr: bool) -> str | None:
	if not last and not mrr:
		return None
	if not last:
		return "Reactivated" if had_mrr else "New"
	if not mrr:
		return "Churned"
	if mrr == last:
		return "Flat"
	return "Expansion" if mrr > last else "Contraction"


def _suspended_teams(start, end) -> set:
	subscriptions = frappe.get_all(
		"Billing Event",
		filters={
			"subject_doctype": "Subscription",
			"to_state": "Suspended",
			"occurred_at": ["between", [start, end]],
		},
		pluck="subject",
	)
	if not subscriptions:
		return set()
	return set(frappe.get_all("Subscription", filters={"name": ["in", subscriptions]}, pluck="team"))


def _teams_with_mrr_before(month) -> set:
	return set(
		frappe.get_all(
			"Customer Month", filters={"month": ["<", month], "mrr": [">", 0]}, pluck="team", distinct=True
		)
	)


def team_money(month, internal: set) -> dict:
	"""What each external team was billed for `month`, what it paid in cash and in free credit, and what it cost us."""
	billed = BilledMonth({"month": month})
	teams: dict = {}
	for line in billed.lines:
		if line.team not in internal:
			row = teams.setdefault(line.team, dict.fromkeys(MONEY_FIELDS, 0.0))
			row["billed"] += flt(line.revenue_inr)
			row["cost"] += flt(line.cost_inr)
	for invoice in month_invoices(billed.start):
		if is_revenue(invoice.status, invoice.team, internal):
			_add_payment(
				teams.setdefault(invoice.team, dict.fromkeys(MONEY_FIELDS, 0.0)), invoice, billed.start
			)
	return {team: {field: flt(value, 2) for field, value in row.items()} for team, row in teams.items()}


def _add_payment(row: dict, invoice, month) -> None:
	advance = flt(invoice.advance_applied)
	row["cash_paid"] += flt(to_inr(flt(invoice.amount_paid) + advance, invoice.currency, month))
	row["paid_by_free_credit"] += flt(to_inr(flt(invoice.credit_applied) - advance, invoice.currency, month))


def first_paid_months(teams: set) -> dict:
	"""The cohort of each team: the 1st of the first month with an invoice it paid in cash.
	A month-end invoice after a cut starts later in the month."""
	if not teams:
		return {}
	invoice = frappe.qb.DocType("Invoice")
	first_starts = (
		frappe.qb.from_(invoice)
		.select(invoice.team, Min(invoice.period_start))
		.where(invoice.team.isin(list(teams)))
		.where(invoice.invoice_type == "Billable")
		.where(invoice.status.notin(NOT_REVENUE_STATUSES))
		.where(invoice.amount_paid + invoice.advance_applied > 0)
		.groupby(invoice.team)
		.run()
	)
	return {team: get_first_day(start) for team, start in first_starts}
