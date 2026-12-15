# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Per-team admin views: a single team's full billing picture, retention/metrics
rollups, the team table, and the delinquency / payment-failure drill-downs.
"""

import frappe
from frappe import _

from central.api.models.billing_admin import (
	BillingMetrics,
	CreditAdjustmentResponse,
	DelinquentTeam,
	MandateAuthorisationRefund,
	PaymentFailure,
	Retention,
	SetupLockClearedResponse,
	TeamBilling,
	TeamRollup,
	TeamStanding,
)
from central.billing.api.admin._shared import (
	_STANDING_RANK,
	_active_segments,
	_plan_monthly_inr,
	_server_cluster_map,
	_team_currency,
	_to_inr,
)
from central.billing.authz import require_operator
from central.billing.doctype.invoice.invoice import owed_filters
from central.billing.revenue import credits


def _with_cluster(subs: list[dict]) -> list[dict]:
	"""Stamp each subscription row with its region, resolved through its server_id
	(cluster lives on the Virtual Machine now, not the Subscription)."""
	clusters = _server_cluster_map([s.server_id for s in subs])
	for s in subs:
		s.cluster = clusters.get(s.server_id)
	return subs


@frappe.whitelist()
def get_team_billing(team: str) -> TeamBilling:
	"""Team lookup — any team's full billing picture (admin only).

	Amounts here are in the team's OWN billing currency (not INR-normalised) —
	this is the record-level view, so €/$ teams read in their real currency.
	"""
	require_operator()
	currency = _team_currency(team)
	return TeamBilling(
		team=team,
		currency=currency,
		tier=frappe.db.get_value("Billing Profile", team, "trust_tier") or "—",
		subscriptions=_with_cluster(
			frappe.get_all(
				"Subscription",
				filters={"team": team},
				fields=["name", "plan", "server_id", "account_standing"],
			)
		),
		invoices=frappe.get_all(
			"Invoice",
			filters={"team": team},
			fields=["name", "status", "total", "amount_paid", "currency", "period_end"],
			order_by="period_start desc",
		),
		payment_attempts=frappe.get_all(
			"Payment Attempt",
			filters={"team": team},
			fields=["name", "status", "amount", "currency", "gateway", "failure_code", "resolved_by"],
			order_by="creation desc",
		),
		credit_balance=frappe.utils.flt(credits.get_balance(team)["balance"]),
	)


@frappe.whitelist(methods=["POST"])
def adjust_team_credits(
	team: str, amount: float, entry_type: str, currency: str | None = None, note: str | None = None
) -> CreditAdjustmentResponse:
	"""Manual wallet correction for any team — operator only. The one HTTP door to
	`credits.adjust_credits`; the primitive itself is not whitelisted."""
	require_operator()
	try:
		return CreditAdjustmentResponse(
			**credits.adjust_credits(team, amount, entry_type, currency=currency, note=note)
		)
	except credits.InsufficientCredits as error:
		# The ledger raises this without a message, so Desk would show nothing.
		frappe.throw(str(error), credits.InsufficientCredits, title=_("Not enough credit"))


@frappe.whitelist()
def get_retention() -> Retention:
	"""Customer retention snapshot: active vs at-risk vs churned, and a retention
	rate. A team is churned when its only standing is suspended; at-risk when
	past_due; retained otherwise."""
	require_operator()
	standing = {}
	for s in frappe.get_all("Subscription", fields=["team", "account_standing"]):
		cur = standing.get(s.team, "Current")
		standing[s.team] = (
			s.account_standing
			if _STANDING_RANK.get(s.account_standing, 0) > _STANDING_RANK.get(cur, 0)
			else cur
		)
	total = len(standing)
	active = sum(1 for v in standing.values() if v == "Current")
	at_risk = sum(1 for v in standing.values() if v == "Past Due")
	churned = sum(1 for v in standing.values() if v == "Suspended")
	return Retention(
		total_teams=total,
		active=active,
		at_risk=at_risk,
		churned=churned,
		retention_rate=round((total - churned) / total, 3) if total else 0,
		active_rate=round(active / total, 3) if total else 0,
		teams=[TeamStanding(team=t, standing=v) for t, v in sorted(standing.items())],
	)


@frappe.whitelist()
def get_metrics() -> BillingMetrics:
	"""Headline reports: team counts, on-time vs delinquent, failures, MRR."""
	require_operator()
	subs = _with_cluster(
		frappe.get_all(
			"Subscription", fields=["team", "plan", "server_id", "account_standing", "billing_cycle"]
		)
	)
	teams, mrr = {}, 0.0
	for s in subs:
		rate = _plan_monthly_inr(s.plan, s.cluster)
		mrr += rate / 12 if s.billing_cycle == "Annual" else rate
		cur = teams.get(s.team, "Current")
		teams[s.team] = (
			s.account_standing
			if _STANDING_RANK.get(s.account_standing, 0) > _STANDING_RANK.get(cur, 0)
			else cur
		)

	on_time = sum(1 for st in teams.values() if st == "Current")
	team_count = len(teams)
	return BillingMetrics(
		team_count=team_count,
		paying_on_time=on_time,
		delinquent=team_count - on_time,  # past_due or suspended
		suspended=sum(1 for st in teams.values() if st == "Suspended"),
		payment_failures=frappe.db.count("Payment Attempt", {"status": "Failed"}),
		mrr=frappe.utils.flt(mrr, 2),
		active_subscriptions=len(subs),
	)


@frappe.whitelist()
def list_teams() -> list[TeamRollup]:
	"""Per-team rollup: standing, tier, MRR, resources, open invoices, credit."""
	require_operator()
	teams = {}
	for s in _with_cluster(
		frappe.get_all(
			"Subscription", fields=["team", "plan", "server_id", "account_standing", "billing_cycle"]
		)
	):
		t = teams.setdefault(
			s.team, {"team": s.team, "standing": "Current", "mrr": 0.0, "subscriptions": 0, "resources": 0}
		)
		rate = _plan_monthly_inr(s.plan, s.cluster)
		t["mrr"] += rate / 12 if s.billing_cycle == "Annual" else rate
		t["subscriptions"] += 1
		if _STANDING_RANK.get(s.account_standing, 0) > _STANDING_RANK.get(t["standing"], 0):
			t["standing"] = s.account_standing
	for seg in _active_segments():
		if seg.team in teams:
			teams[seg.team]["resources"] += 1
	rows = []
	for t in teams.values():
		currency = _team_currency(t["team"])
		t["mrr"] = frappe.utils.flt(t["mrr"], 2)
		t["tier"] = frappe.db.get_value("Billing Profile", t["team"], "trust_tier") or "—"
		t["open_invoices"] = frappe.db.count("Invoice", [*owed_filters(), ["team", "=", t["team"]]])
		t["invoices"] = frappe.db.count("Invoice", {"team": t["team"]})
		# Credit normalised to INR so the whole row reads on one (INR-equiv.) axis.
		t["credit_balance"] = frappe.utils.flt(
			_to_inr(credits.get_balance(t["team"])["balance"], currency), 2
		)
		t["currency"] = currency
		rows.append(TeamRollup(**t))
	return sorted(rows, key=lambda r: r.mrr, reverse=True)


@frappe.whitelist()
def get_payment_failures(limit: int = 50) -> list[PaymentFailure]:
	"""Drill-down: which charges are failing and why."""
	require_operator()
	rows = frappe.get_all(
		"Payment Attempt",
		filters={"status": "Failed"},
		fields=[
			"name",
			"team",
			"invoice",
			"amount",
			"currency",
			"gateway",
			"failure_code",
			"failure_reason",
			"creation",
		],
		order_by="creation desc",
		limit=limit,
	)
	return [PaymentFailure(**row) for row in rows]


@frappe.whitelist()
def get_delinquent_teams() -> list[DelinquentTeam]:
	"""Drill-down: who is past_due/suspended + their outstanding invoices."""
	require_operator()
	seen, rows = set(), []
	for s in frappe.get_all(
		"Subscription",
		filters=[["account_standing", "in", ["Past Due", "Suspended"]]],
		fields=["team", "account_standing"],
	):
		if s.team in seen:
			continue
		seen.add(s.team)
		overdue = frappe.get_all(
			"Invoice",
			filters=[*owed_filters(), ["team", "=", s.team]],
			fields=["name", "status", "total", "amount_paid", "due_date"],
			order_by="due_date asc",
		)
		rows.append(
			DelinquentTeam(
				team=s.team,
				standing=s.account_standing,
				outstanding=frappe.utils.flt(
					sum(frappe.utils.flt(i.total) - frappe.utils.flt(i.amount_paid) for i in overdue), 2
				),
				invoices=overdue,
			)
		)
	return rows


@frappe.whitelist(methods=["POST"])
def clear_setup_lock(team: str) -> SetupLockClearedResponse:
	"""Let a team that failed too many setups or top-ups try again now (operator only)."""
	require_operator()
	from central.billing.payments import setup_lockout

	setup_lockout.clear(team)
	return SetupLockClearedResponse(
		team=team, cleared_at=frappe.db.get_value("Billing Profile", team, "setup_lock_cleared_at")
	)


@frappe.whitelist(methods=["POST"])
def refund_mandate_authorisation(payment_method: str) -> MandateAuthorisationRefund:
	"""Refund a mandate's authorisation payment now, when it is still owed (operator only)."""
	require_operator()
	from central.billing.payments import mandate_refunds

	mandate_refunds.refund_owed_authorisation(payment_method)
	return MandateAuthorisationRefund(
		**frappe.db.get_value(
			"Payment Method",
			payment_method,
			["authorisation_refunded_at", "authorisation_refund_error"],
			as_dict=True,
		)
	)
