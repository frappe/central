# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

from central.billing.states import transition

# Stripe reports a mandate that can no longer be debited as `inactive`. Razorpay reports a
# token the bank refused as `rejected`, and one the customer revoked as `cancelled`. Either
# way the method cannot be charged off-session.
DEAD_MANDATE_STATUSES = ("inactive", "cancelled", "canceled", "revoked", "expired", "rejected")
# Razorpay's status for a token the bank registered, the only one a recurring charge works on.
CONFIRMED_TOKEN = "confirmed"
PAUSED_TOKEN = "paused"
# The methods whose token can still change at the gateway.
LIVE_METHOD_STATUSES = ("Pending Validation", "Active", "Paused")


def _live_methods_for_mandate(mandate_id: str) -> list[str]:
	"""The live Payment Methods a gateway's mandate id refers to, oldest first. Stripe keeps
	it in gateway_mandate_id; Razorpay has no separate mandate id and reuses the recurring
	token, gateway_method_id, for the same purpose. Several methods can share one token."""
	method = frappe.qb.DocType("Payment Method")
	rows = (
		frappe.qb.from_(method)
		.select(method.name)
		.where((method.gateway_mandate_id == mandate_id) | (method.gateway_method_id == mandate_id))
		.where(method.status.isin(LIVE_METHOD_STATUSES))
		.orderby(method.creation)
		.run()
	)
	return [row[0] for row in rows]


def read_mandate_event(payload: dict) -> tuple[str | None, str]:
	"""The mandate id and its lower-case status. Razorpay sends the token as
	`payload.token.entity`; Stripe sends the mandate as `data.object`."""
	token = ((payload.get("payload") or {}).get("token") or {}).get("entity")
	if token:
		return token.get("id"), _lower(token.get("recurring_details"))
	mandate = (payload.get("data") or {}).get("object") or {}
	return mandate.get("id"), _lower(mandate)


def _lower(entity: dict | None) -> str:
	return ((entity or {}).get("status") or "").lower()


def apply_mandate_event(event_name: str) -> dict:
	"""Bring every live Payment Method that holds the mandate or token an event names in line
	with it. The answer reports the oldest of them."""
	from central.billing.payments import charges

	event = frappe.get_doc("Webhook Event", event_name)
	payload = frappe.parse_json(event.raw_payload) if event.raw_payload else {}
	mandate_id, status = read_mandate_event(payload)

	methods = _live_methods_for_mandate(mandate_id) if mandate_id else []
	if not methods:
		charges._mark_event(event, "Ignored")
		return {"handled": False, "reason": "no_method_for_mandate"}
	results = [apply_mandate_status(method, status, actor="webhook") for method in methods]
	event.payment_method = methods[0]
	charges._mark_event(event, "Processed")
	return {"handled": True, "result": results[0], "payment_method": methods[0]}


def apply_mandate_status(payment_method: str, status: str, actor: str) -> str:
	"""Follow the mandate's status at the gateway, and say what changed.

	1. A closed method (Failed, Cancelled, Expired) does not change.
	2. A dead mandate retires the method and asks the team to act, because the next charge cannot run.
	3. A paused token pauses an Active method, and a confirmed one resumes a Paused method.
	4. A confirmed token activates a Razorpay setup that waited for the bank.
	5. Any other status changes nothing."""
	method = frappe.get_doc("Payment Method", payment_method, for_update=True)
	if method.status not in LIVE_METHOD_STATUSES:
		return "method_already_closed"
	if status in DEAD_MANDATE_STATUSES:
		return _retire(method, status, actor)
	if status == PAUSED_TOKEN and method.status == "Active":
		return _move(method, "Paused", actor, "mandate_paused", "mandate paused at the gateway")
	if status == CONFIRMED_TOKEN:
		return _confirm(method, actor)
	return "mandate_still_live"


def _confirm(method, actor: str) -> str:
	"""Resume a paused method, or finish a setup that waited for its token."""
	from central.billing.gateways.registry import get_adapter
	from central.billing.payments import mandates

	if method.status == "Paused":
		return _move(method, "Active", actor, "mandate_resumed", "mandate resumed at the gateway")
	if method.status != "Pending Validation" or not method.authorisation_payment_id:
		return "mandate_still_live"
	adapter = get_adapter(frappe.get_doc("Payment Gateway", method.gateway))
	payment = adapter.get_payment(method.authorisation_payment_id)
	method = mandates.activate_proven_mandate(method.name, payment, actor=actor)
	return "mandate_confirmed" if method.status == "Active" else "mandate_still_pending"


def _move(method, status: str, actor: str, result: str, reason: str) -> str:
	transition(method, status, actor=actor, reason=reason)
	# Only billing code moves a method's status; a webhook or job has no session user to check.
	method.save(ignore_permissions=True)
	return result


def _retire(method, status: str, actor: str) -> str:
	"""Fail a token the bank refused, cancel one that was revoked, and ask the team for another method.
	A paused method can only be cancelled."""
	from central.billing.payments import collection_mode

	target = "Failed" if status == "rejected" and method.status != "Paused" else "Cancelled"
	transition(method, target, actor=actor, reason=f"mandate {status} at the gateway")
	method.reauth_required = 1
	# Only billing code moves a method's status; a webhook or job has no session user to check.
	method.save(ignore_permissions=True)
	collection_mode.trip(method.team, "mandate_failed")
	return "mandate_revoked"


def recheck_mandate_tokens() -> list:
	"""Read every live Razorpay token once a day. It catches a token event that never
	arrived, or one that arrived before the method stored its token."""
	from central.billing.platform.jobs import each_isolated

	gateways = frappe.get_all("Payment Gateway", filters={"adapter_key": "Razorpay"}, pluck="name")
	if not gateways:
		return []
	names = frappe.get_all(
		"Payment Method",
		filters={
			"gateway": ["in", gateways],
			"status": ["in", LIVE_METHOD_STATUSES],
			"gateway_method_id": ["is", "set"],
			"gateway_customer_id": ["is", "set"],
		},
		pluck="name",
	)
	return each_isolated("recheck_mandate_tokens", "Payment Method", names, _recheck_token)


def _recheck_token(payment_method: str) -> str:
	from central.billing.gateways.registry import get_adapter

	gateway, customer, token = frappe.db.get_value(
		"Payment Method", payment_method, ["gateway", "gateway_customer_id", "gateway_method_id"]
	)
	adapter = get_adapter(frappe.get_doc("Payment Gateway", gateway))
	status, _reason = adapter.get_token_state(customer, token)
	return apply_mandate_status(payment_method, status, actor="scheduler")
