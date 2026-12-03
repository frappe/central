# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import functools

import frappe
from frappe import _

from central.billing.doctype.billing_profile.billing_profile import get_team_currency
from central.billing.doctype.payment_attempt.payment_attempt import in_flight_condition
from central.billing.platform.jobs import each_isolated
from central.billing.states import transition

# A Paused card still holds a mandate at the bank, so it is replaced too.
REPLACED_STATUSES = ("Active", "Paused")


def is_replacement_needed(currency: str | None, gateway: str | None, status: str | None) -> bool:
	"""Whether this method is a Stripe INR card that the team must add again on Razorpay (ADR 0029)."""
	return currency == "INR" and gateway == "Stripe" and status in REPLACED_STATUSES


def queue_replacement(method) -> None:
	"""Queue the retirement of the team's Stripe INR cards when a Razorpay INR method
	becomes Active. The Stripe call runs after this transaction commits."""
	if not (
		method.has_value_changed("status") and method.status == "Active" and method.gateway == "Razorpay"
	):
		return
	if get_team_currency(method.team) != "INR":
		return
	if not _stripe_methods(method.team):
		return
	frappe.enqueue(
		"central.billing.payments.method_replacement.replace_stripe_methods",
		team=method.team,
		enqueue_after_commit=True,
		job_id=f"replace-stripe-inr-{method.team}",
		deduplicate=True,
	)


def replace_stripe_methods(team: str) -> list[str]:
	"""Retire every Stripe INR card of a team that has an Active Razorpay method, and make
	that Razorpay method the primary. A card Stripe refuses to detach stays Active, with an
	Error Log on it, and the daily sweep tries it again."""
	replacement = _razorpay_method(team)
	if not replacement:
		return []
	retire = functools.partial(_retire, replacement=replacement)
	retired = [
		name
		for name in each_isolated(
			"Stripe INR card replacement", "Payment Method", _stripe_methods(team), retire
		)
		if name
	]
	if retired:
		from central.billing.payments import payments

		payments.set_default_payment_method(replacement)
	return retired


def run_replacement_sweep() -> list:
	"""Daily: queue the replacement again for INR teams that still hold a Stripe card next to
	an Active Razorpay method, after a refused detach or a charge that was under way."""
	method = frappe.qb.DocType("Payment Method")
	profile = frappe.qb.DocType("Billing Profile")
	# A payment method is added only with a complete Billing Profile, so its currency is
	# set and the fallbacks of get_team_currency do not apply to these teams.
	inr_stripe_teams = (
		frappe.qb.from_(method)
		.join(profile)
		.on(profile.name == method.team)
		.select(method.team)
		.distinct()
		.where(_stripe_card_condition(method))
		.where(profile.currency == "INR")
		.run(pluck=True)
	)
	razorpay_teams = frappe.get_all(
		"Payment Method", filters={"gateway": "Razorpay", "status": "Active"}, pluck="team", distinct=True
	)
	teams = sorted(set(inr_stripe_teams) & set(razorpay_teams))
	return each_isolated("Stripe INR card replacement sweep", "Team", teams, replace_stripe_methods)


def _retire(name: str, replacement: str) -> str | None:
	method = frappe.get_doc("Payment Method", name, for_update=True)
	if method.status not in REPLACED_STATUSES or _has_open_attempt(name):
		return None

	if method.gateway_method_id:
		from central.billing.gateways.registry import get_adapter

		# Detaching the card ends its India e-mandate at Stripe. A refusal raises, so the
		# method stays Active and is never shown as removed while the bank holds a mandate.
		get_adapter(frappe.get_doc("Payment Gateway", method.gateway)).remove_saved_method(
			method.gateway_method_id, customer_reference=method.gateway_customer_id
		)
	transition(method, "Cancelled", reason=_("Replaced by {0} on Razorpay").format(replacement))
	method.is_default = 0
	method.save(ignore_permissions=True)  # a system job acts for the team
	method.add_comment(
		"Comment", _("Detached at Stripe and replaced by Razorpay method {0} (ADR 0029).").format(replacement)
	)
	return name


def _stripe_card_condition(method):
	"""Condition on the Payment Method table: a Stripe card this module retires."""
	return (method.gateway == "Stripe") & method.status.isin(REPLACED_STATUSES)


def _stripe_methods(team: str) -> list[str]:
	method = frappe.qb.DocType("Payment Method")
	return (
		frappe.qb.from_(method)
		.select(method.name)
		.where(method.team == team)
		.where(_stripe_card_condition(method))
		.run(pluck=True)
	)


def _razorpay_method(team: str) -> str | None:
	return frappe.db.get_value(
		"Payment Method",
		{"team": team, "gateway": "Razorpay", "status": "Active"},
		"name",
		order_by="priority asc, creation desc",
	)


def _has_open_attempt(method: str) -> bool:
	"""Detaching the card while a charge on it is in flight would fail that charge."""
	attempt = frappe.qb.DocType("Payment Attempt")
	return bool(
		frappe.qb.from_(attempt)
		.select(attempt.name)
		.where(attempt.payment_method == method)
		.where(in_flight_condition(attempt))
		.limit(1)
		.run()
	)
