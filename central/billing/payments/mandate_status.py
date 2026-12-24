# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

from central.billing.gateways.base import MandateState, TokenState
from central.billing.payments.decline import TOKEN_REFUSED, TOKEN_REFUSED_REASON
from central.billing.states import transition

# A mandate in either status cannot be charged off-session again.
ENDED_MANDATE_STATUSES = (MandateState.REFUSED, MandateState.REVOKED)
# The methods whose token can still change at the gateway.
LIVE_METHOD_STATUSES = ("Pending Validation", "Active", "Paused")


def _live_methods_for_mandate(mandate_id: str, gateway: str) -> list[str]:
	"""The live Payment Methods of `gateway` a mandate id refers to, oldest first. Stripe keeps
	it in gateway_mandate_id; Razorpay has no separate mandate id and reuses the recurring
	token, gateway_method_id, for the same purpose. Several methods can share one token."""
	method = frappe.qb.DocType("Payment Method")
	rows = (
		frappe.qb.from_(method)
		.select(method.name)
		.where(method.gateway == gateway)
		.where((method.gateway_mandate_id == mandate_id) | (method.gateway_method_id == mandate_id))
		.where(method.status.isin(LIVE_METHOD_STATUSES))
		.orderby(method.creation)
		.run()
	)
	return [row[0] for row in rows]


def apply_mandate_event(event_name: str) -> dict:
	"""Bring every live Payment Method that holds the mandate or token an event names in line
	with the mandate as the gateway reports it now. The event only names the mandate, because
	anyone who holds the webhook secret can sign a body. The answer reports the oldest method."""
	from central.billing.gateways.registry import adapter_class
	from central.billing.payments import charges

	event = frappe.get_doc("Webhook Event", event_name)
	payload = frappe.parse_json(event.raw_payload) if event.raw_payload else {}
	adapter_key = frappe.db.get_value("Payment Gateway", event.gateway, "adapter_key")
	mandate_id, _token = adapter_class(adapter_key).mandate_from_event(payload)

	methods = _live_methods_for_mandate(mandate_id, event.gateway) if mandate_id else []
	if not methods:
		charges._mark_event(event, "Ignored")
		return {"handled": False, "reason": "no_method_for_mandate"}
	adapter = charges.adapter_for(event.gateway)
	results = [follow_gateway_mandate(adapter, method) for method in methods]
	event.payment_method = methods[0]
	charges._mark_event(event, "Processed")
	return {"handled": True, "result": results[0], "payment_method": methods[0]}


def follow_gateway_mandate(adapter, payment_method: str) -> str:
	"""Read the method's mandate or token at the gateway and follow its status. Raises
	GatewayError when it cannot be read now, so the event stays Failed and is retried."""
	method = frappe.db.get_value(
		"Payment Method",
		payment_method,
		["gateway_customer_id", "gateway_method_id", "gateway_mandate_id"],
		as_dict=True,
	)
	return apply_mandate_status(payment_method, adapter.get_mandate_state(method), actor="webhook")


def apply_mandate_status(payment_method: str, token: TokenState, actor: str) -> str:
	"""Follow the mandate's state at the gateway, and say what changed.

	1. A closed method (Failed, Cancelled, Expired) does not change.
	2. A refused or revoked mandate retires the method, because the next charge cannot run.
	3. A paused mandate pauses an Active method, and a chargeable one resumes a Paused method.
	4. A chargeable token activates a Razorpay setup that waited for the bank, at the limit
	   the bank confirmed on the token.
	5. A chargeable token on an Active or Paused method keeps a lower limit the bank set.
	6. Any other status changes nothing."""
	method = frappe.get_doc("Payment Method", payment_method, for_update=True)
	if method.status not in LIVE_METHOD_STATUSES:
		return "method_already_closed"
	if token.state in ENDED_MANDATE_STATUSES:
		return _retire(method, token.state, actor, token.reason)
	if token.state == MandateState.PAUSED and method.status == "Active":
		return _move(method, "Paused", actor, "mandate_paused", "mandate paused at the gateway")
	if token.state == MandateState.CHARGEABLE:
		return _confirm(method, actor, token.max_amount)
	return "mandate_still_live"


def _confirm(method, actor: str, confirmed_limit: float | None) -> str:
	"""Resume a paused method, or finish a setup that waited for its token. The setup is
	activated from the payment and token checked at capture, never from the live payment.
	A live mandate keeps a lower limit the bank set on its token."""
	from central.billing.payments import mandates

	if method.status == "Paused":
		mandates.keep_confirmed_limit(method, confirmed_limit)
		return _move(method, "Active", actor, "mandate_resumed", "mandate resumed at the gateway")
	if method.status == "Active":
		return _keep_live_limit(method, confirmed_limit)
	if not mandates.has_stored_setup_proof(method):
		return "mandate_still_live"
	method = mandates.activate_confirmed_mandate(method, actor=actor, confirmed_limit=confirmed_limit)
	return "mandate_confirmed" if method.status == "Active" else "mandate_still_pending"


def _keep_live_limit(method, confirmed_limit: float | None) -> str:
	"""Keep the lower limit the bank set on an Active mandate's token. Save only on a change."""
	from central.billing.payments import mandates

	stored_limit = method.mandate_max_amount
	mandates.keep_confirmed_limit(method, confirmed_limit)
	if method.mandate_max_amount != stored_limit:
		# Only billing code changes a method; a webhook or job has no session user to check.
		method.save(ignore_permissions=True)
	return "mandate_still_live"


def _move(method, status: str, actor: str, result: str, reason: str) -> str:
	transition(method, status, actor=actor, reason=reason)
	# Only billing code moves a method's status; a webhook or job has no session user to check.
	method.save(ignore_permissions=True)
	return result


def _retire(method, status: MandateState, actor: str, reason: str | None) -> str:
	"""Retire a method whose mandate ended.

	1. A refused token keeps TOKEN_REFUSED and the bank's reason, so the customer reads why.
	2. A refused token fails the method; a revoked one, or any paused method, is cancelled.
	3. A method that was Active or Paused needs authorising again.
	4. The team goes to Action Required only when that method was its last Active one."""
	from central.billing.payments import collection_mode

	was_charged = method.status in ("Active", "Paused")
	if status == MandateState.REFUSED:
		method.record_failure(
			{"failure_code": TOKEN_REFUSED, "failure_reason": reason or TOKEN_REFUSED_REASON}
		)
	target = "Failed" if status == MandateState.REFUSED and method.status != "Paused" else "Cancelled"
	transition(method, target, actor=actor, reason=f"mandate {status} at the gateway")
	method.reauth_required = int(was_charged)
	# Only billing code moves a method's status; a webhook or job has no session user to check.
	method.save(ignore_permissions=True)

	if was_charged and not collection_mode.has_chargeable_method(method.team):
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
	return each_isolated("recheck_mandate_tokens", "Payment Method", names, recheck_token)


def recheck_token(payment_method: str) -> str:
	"""Read the method's token at the gateway and follow its status. Raises GatewayError when
	the token cannot be read now."""
	from central.billing.gateways.registry import get_adapter

	gateway, customer, token = frappe.db.get_value(
		"Payment Method", payment_method, ["gateway", "gateway_customer_id", "gateway_method_id"]
	)
	adapter = get_adapter(frappe.get_doc("Payment Gateway", gateway))
	return apply_mandate_status(payment_method, adapter.get_token_state(customer, token), actor="scheduler")
