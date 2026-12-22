# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
r"""Card Payment Method lifecycle (issue #05).

Adding a card is a two-step, gateway-mediated flow: the customer initiates
setup (Stripe SetupIntent -> client secret), confirms with the card on the
frontend, and the method is proven live by a **micro-charge captured and
immediately refunded** before it becomes `active`. A method is never trusted on
the API response alone.

    pending_validation --(micro-charge ok)--> active --(monthly expiry)--> expired
                       \--(micro-charge fail)--> failed

Cards are off-session and have no mandate ceiling (that is the UPI Autopay path,
see mandates.py). This module never imports a gateway SDK — it resolves the
adapter through the registry, keeping the gateway seam intact.
"""

from contextlib import contextmanager

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_email_address
from frappe.utils.translations import N_

from central.billing.doctype.billing_event import billing_event
from central.billing.gateways import capabilities
from central.billing.gateways.base import GatewayError, GatewayTimeout, GatewayUnsupported
from central.billing.payments import decline, instruments, setup_expiry, setup_lockout
from central.billing.states import record_event, transition

CARD_METHOD = "Card"


def _adapter(gateway: str):
	from central.billing.gateways.registry import get_adapter

	return get_adapter(frappe.get_doc("Payment Gateway", gateway))


def gateway_customer_info(team: str) -> "frappe._dict":
	"""Customer details for the gateway, sourced from the team's Billing Profile
	(name, email, phone) — NOT the Team doc, which carries no phone. The keys
	mirror what the adapters read off a Team-like object (`name` / `team` /
	`owner_user` / `phone`), so create_customer needs no change. Phone matters: Razorpay rejects a
	recurring order whose customer has no contact."""
	p = (
		frappe.db.get_value("Billing Profile", team, ["legal_name", "email", "phone"], as_dict=True)
		or frappe._dict()
	)
	return frappe._dict(
		name=p.legal_name or team,
		team=team,
		owner_user=p.email or _owner_email(team),
		phone=p.phone,
	)


def _owner_email(team: str) -> str | None:
	owner = frappe.db.get_value("Team", team, "owner_user")
	return owner and get_email_address(owner)


def ensure_gateway_customer(team: str, gateway: str, adapter, customer_id: str | None = None) -> str:
	"""A gateway customer id for the team — every recurring / off-session setup
	needs one. Razorpay rejects an order carrying a `token` without a customer;
	Stripe can save a card under an off-session SetupIntent but then can't charge
	it off-session unless it's attached to a customer.

	The id is stored per (team, gateway) in a Gateway Customer row and **committed
	the instant the customer is minted, before the order/SetupIntent that follows**.
	So if that later step fails (or the request rolls back) the customer is never
	orphaned and the next attempt reuses it — no gateway "fail/return existing"
	flag needed. A team can hold one row per gateway (multi-gateway fallback).
	"""
	if customer_id:
		return customer_id

	existing = frappe.db.get_value(
		"Gateway Customer", {"team": team, "gateway": gateway}, "gateway_customer_id"
	)
	if existing:
		return existing

	cid = adapter.create_customer(gateway_customer_info(team))  # external side-effect
	try:
		frappe.get_doc(
			{
				"doctype": "Gateway Customer",
				"team": team,
				"gateway": gateway,
				"adapter_key": frappe.db.get_value("Payment Gateway", gateway, "adapter_key"),
				"gateway_customer_id": cid,
			}
		).insert(ignore_permissions=True)
	except frappe.DuplicateEntryError:
		# A concurrent setup minted+stored one first — use the stored id (and let
		# the just-created duplicate at the gateway lie idle; harmless).
		return frappe.db.get_value(
			"Gateway Customer", {"team": team, "gateway": gateway}, "gateway_customer_id"
		)

	# Persist immediately so a failure in the rest of the request can't lose the id
	# (skipped under tests, where the row stays visible within the test transaction).
	if not frappe.in_test:
		frappe.db.commit()
	return cid


# A gateway that cannot charge a saved method later, such as PayPal, cannot save one.
UNSAVABLE_GATEWAY = N_(
	"This payment gateway can't save a payment method. Choose another one, or add credit instead."
)


def require_savable_gateway(gateway: str) -> None:
	"""Refuse to start saving a payment method on a gateway that cannot charge it later."""
	from central.billing.payments.collection_mode import is_off_session_gateway

	if not is_off_session_gateway(gateway):
		frappe.throw(_(UNSAVABLE_GATEWAY), frappe.ValidationError)


@contextmanager
def setup_gateway_errors(team: str, gateway: str):
	"""Turn a gateway failure at payment method setup into a message the customer can act on.

	1. Every gateway failure goes to the Error Log. Any other error passes through unchanged.
	2. A timeout asks the customer to try again in a few minutes.
	3. A gateway that cannot save a payment method says so, and alerts no one.
	4. A refusal also goes to the operators with the gateway's full message, because no
	   Payment Method exists yet to show it on, and tells the customer what to do next.
	"""
	try:
		yield
	except GatewayError as error:
		frappe.log_error(
			title=f"Payment method setup failed on {gateway}: {type(error).__name__}",
			reference_doctype="Billing Profile",
			reference_name=team,
		)
		if isinstance(error, GatewayTimeout):
			frappe.throw(
				_("We could not reach the payment provider. Try again in a few minutes."),
				frappe.ValidationError,
			)
		if isinstance(error, GatewayUnsupported):
			frappe.throw(_(UNSAVABLE_GATEWAY), frappe.ValidationError)
		_queue_setup_refusal_alert(team, gateway, str(error))
		frappe.throw(
			_(
				"We could not set up this payment method. Our team has been notified. Check that your billing details are correct and try again, or contact support."
			),
			frappe.ValidationError,
		)


def _queue_setup_refusal_alert(team: str, gateway: str, message: str) -> None:
	# Queued now, not after commit: the refusal rolls the request back.
	try:
		frappe.enqueue(
			"central.billing.payments.payments.send_setup_refusal_alert",
			team=team,
			gateway=gateway,
			message=message,
		)
	except Exception:
		frappe.log_error(title="Payment method setup refusal alert not queued")


def send_setup_refusal_alert(team: str, gateway: str, message: str) -> None:
	"""Send one setup refusal to the operators. A failed send goes to the Error Log."""
	from central.billing.platform.alerts import notify_operators

	alert = {
		"alert": "payment_method_setup_refused",
		"meaning": _("A payment gateway refused a payment method setup, so the customer could not add it."),
		"doctype": "Billing Profile",
		"subject": team,
		"team": team,
		"detail": _("Gateway {0}: {1}").format(gateway, message),
	}
	try:
		notify_operators(_("Billing: payment method setup refused"), [alert])
	except Exception:
		frappe.log_error(title="Payment method setup refusal alert not sent")


def initiate_payment_method_setup(team: str, gateway: str, gateway_customer_id: str | None = None) -> dict:
	"""Begin adding a card: open a SetupIntent and a pending Payment Method.

	Returns the client secret the frontend confirms the card against. No money
	moves here and the method is not yet usable.
	"""
	setup_lockout.check(team, frappe.session.user)
	_cancel_abandoned_setups(team, gateway)
	adapter = _adapter(gateway)
	with setup_gateway_errors(team, gateway):
		gateway_customer_id = ensure_gateway_customer(team, gateway, adapter, gateway_customer_id)
		currency = frappe.db.get_value("Billing Profile", team, "currency")
		ceiling = mandate_ceiling(team, gateway, currency)
		handles = adapter.setup_payment_method(
			team,
			{"customer_id": gateway_customer_id, "currency": currency, "max_amount": ceiling},
		)

	method = frappe.get_doc(
		{
			"doctype": "Payment Method",
			"team": team,
			"gateway": gateway,
			"method_type": CARD_METHOD,
			"status": "Pending Validation",
			"gateway_customer_id": gateway_customer_id,
			"setup_reference": handles.get("setup_intent_id"),
			"mandate_max_amount": ceiling,
			"mandate_currency": currency if ceiling else None,
		}
	).insert(ignore_permissions=True)

	return {**handles, "payment_method": method.name}


def mandate_ceiling(team: str, gateway: str, currency: str | None) -> float | None:
	"""What a card mandate in this currency is registered for, or None where the
	rail needs no mandate.

	The customer authenticates once against this number and the bank enforces it,
	so it is the same ceiling the charge path checks: the regulatory limit on the
	rail, held down by the team's trust-tier cap plus its GST where that is lower.
	"""
	from central.billing.payments import mandates
	from central.billing.revenue import tax

	if not currency:
		return None
	ceiling = capabilities.silent_charge_ceiling(gateway, currency)
	if ceiling is None:
		return None
	cap = tax.with_output_tax(team, mandates.team_cap(team))
	return float(min(ceiling, cap)) if cap else float(ceiling)


def _cancel_abandoned_setups(team: str, gateway: str):
	"""Cancel the team's never-confirmed setups on this gateway before a fresh attempt.
	The rows stay for the setup funnel. What the gateway saved for them is released
	later, so a retry with the same card can finish first and keep the shared token."""
	for name in frappe.get_all(
		"Payment Method",
		filters={
			"team": team,
			"gateway": gateway,
			"status": "Pending Validation",
			"gateway_method_id": ["in", [None, ""]],
		},
		pluck="name",
	):
		method = frappe.get_doc("Payment Method", name)
		transition(method, "Cancelled", reason="setup abandoned")
		# Only billing code changes a method's status; the caller checked billing:manage.
		method.save(ignore_permissions=True)


class CardNotSaved(frappe.ValidationError):
	"""The gateway has not saved the card for this setup yet."""


class CardDeclinedAtSetup(CardNotSaved):
	"""The bank refused the card at setup. The message says why, for the customer."""


def confirm_payment_method(payment_method: str) -> Document:
	"""Confirm a card the customer saved at the gateway.

	1. The card is read from the gateway by the setup Central stored for this method;
	   nothing the browser sends decides the card, its label, its expiry or its mandate.
	2. A card saved to another gateway customer fails the method, and so does a card the
	   gateway cannot charge in the team's currency (on Stripe, a card issued in India for
	   a team not billed in INR, or a card issued outside India for a team billed in INR).
	   Neither is charged.
	3. The micro-charge validation runs; the method becomes Active only on success, and
	   the first active method for a team becomes its default.
	4. A method already past validation is returned as it is, so a repeated confirm
	   never charges the card again. The method is locked first, so the setup expiry
	   job and a confirm never both act on it. A card saved after its setup expired is
	   removed at the gateway.
	5. A card the bank refused at setup raises CardDeclinedAtSetup with the gateway's
	   reason. Nothing is written: the setup webhook records the failure, and the
	   method stays Pending Validation so the customer can try another card.
	"""
	method = frappe.get_doc("Payment Method", payment_method, for_update=True)
	if method.status != "Pending Validation":
		setup_expiry.queue_late_release(method)
		return method

	card = _adapter(method.gateway).read_saved_card(method.setup_reference) if method.setup_reference else {}
	if error := card.get("setup_error"):
		frappe.throw(
			decline.method_failure_message(
				error.get("failure_code"), error.get("decline_code"), method.method_type
			),
			CardDeclinedAtSetup,
		)
	if not card:
		frappe.throw(_("The card has not been saved yet. Finish adding it, then try again."), CardNotSaved)
	if failure := _get_card_refusal(card, method):
		method.card_network = card.get("brand")
		_fail_method(method, failure)
		setup_expiry.queue_late_release(method)
		return method

	method.update(_saved_card_fields(card, method))
	method.set_instrument_fingerprint(card.get("fingerprint"))
	method.save(ignore_permissions=True)

	check = _adapter(method.gateway).validate_payment_method(method)
	if not check.success:
		return _fail_method(method, check.failure)

	transition(method, "Active", actor=frappe.session.user)
	method.validated_at = frappe.utils.now_datetime()
	method.save(ignore_permissions=True)
	densify_priorities(method.team)
	method.reload()  # pick up priority / is_default set by densify
	return method


def _get_card_refusal(card: dict, method) -> dict | None:
	"""Why the saved card cannot be used for this method, found before any charge. None when it can."""
	if _is_saved_to_another_customer(card, method):
		return {
			"failure_code": "customer_mismatch",
			"failure_reason": "The card was saved to another gateway customer.",
		}
	currency = frappe.db.get_value("Billing Profile", method.team, "currency")
	if not capabilities.is_card_country_allowed(method.gateway, card.get("country"), currency):
		return {
			"failure_code": decline.CARD_COUNTRY_REFUSED
			if currency != "INR"
			else decline.FOREIGN_CARD_REFUSED,
			"failure_reason": f"{method.gateway} cannot charge a card issued in {card.get('country')} in {currency}.",
		}
	return instruments.get_pause_refusal(method.gateway, card.get("brand"))


def _is_saved_to_another_customer(card: dict, method) -> bool:
	return bool(
		card.get("customer") and method.gateway_customer_id and card["customer"] != method.gateway_customer_id
	)


def _saved_card_fields(card: dict, method) -> dict:
	"""The method's card fields, as the gateway saved the card."""
	brand = card.get("brand")
	return {
		"gateway_method_id": card["payment_method"],
		"gateway_mandate_id": card.get("mandate") or method.gateway_mandate_id,
		"card_network": brand,
		"display_label": f"{brand or 'Card'} ···· {card['last4']}" if card.get("last4") else brand,
		"expiry_month": card.get("exp_month"),
		"expiry_year": card.get("exp_year"),
	}


def _fail_method(method, failure: dict) -> Document:
	method.record_failure(failure)
	transition(
		method,
		"Failed",
		actor=frappe.session.user,
		reason=method.failure_code,
		payload={"decline_code": method.decline_code},
	)
	# Only billing code changes a method's status; the caller checked billing:manage.
	method.save(ignore_permissions=True)
	setup_lockout.note_failure(method.team, method.owner, method.failure_code, method.decline_code)
	return method


def densify_priorities(team: str):
	"""Renumber a team's **active** methods into dense `priority` (0,1,2,…) by
	current order and mirror `is_default` = (priority == 0). The single place that
	defines the charge fallback order; idempotent.

	Only Active methods belong in the order — they're the ones billing charges
	(see collection.ordered_methods). A method still validating (Pending
	Validation) or that failed must never rank or be the default, so non-active
	methods are pushed past the active ones with `is_default` cleared."""
	active = frappe.get_all(
		"Payment Method",
		filters={"team": team, "status": "Active"},
		order_by="priority asc, creation asc",
		pluck="name",
	)
	for i, name in enumerate(active):
		frappe.db.set_value(
			"Payment Method",
			name,
			{"priority": i, "is_default": 1 if i == 0 else 0},
			update_modified=False,
		)
	# Demote everything that isn't active so it can't sit in the fallback order or
	# masquerade as the primary; park its priority after the active tail.
	non_active = frappe.get_all(
		"Payment Method",
		filters={"team": team, "status": ["not in", ["Active", "Cancelled", "Removed"]]},
		order_by="creation asc",
		pluck="name",
	)
	for j, name in enumerate(non_active):
		frappe.db.set_value(
			"Payment Method",
			name,
			{"priority": len(active) + j, "is_default": 0},
			update_modified=False,
		)


def set_default_payment_method(payment_method: str) -> Document:
	"""Make this the team's primary (priority 0). Only an active method can be."""
	method = frappe.get_doc("Payment Method", payment_method)
	if method.status != "Active":
		frappe.throw(_("Only an active payment method can be the primary."), frappe.ValidationError)
	# Sort it ahead of everyone, then re-densify resolves the rest.
	frappe.db.set_value("Payment Method", method.name, "priority", -1, update_modified=False)
	densify_priorities(method.team)
	return frappe.get_doc("Payment Method", method.name)


def reorder_payment_methods(team: str, ordered: list | str) -> dict:
	"""Set the fallback order from a top-first list of method names."""
	if isinstance(ordered, str):
		ordered = frappe.parse_json(ordered)
	# A filter in place of a name would make set_value update every matching row.
	if not isinstance(ordered, list) or not all(isinstance(name, str) for name in ordered):
		frappe.throw(_("Send the payment methods as a list of names."), frappe.ValidationError)
	owned = frappe.get_all("Payment Method", filters={"team": team, "name": ("in", ordered)}, pluck="name")
	if set(owned) != set(ordered):
		frappe.throw(_("Method does not belong to this team."), frappe.ValidationError)
	for i, name in enumerate(ordered):
		frappe.db.set_value("Payment Method", name, "priority", i, update_modified=False)
	densify_priorities(team)
	return {"team": team, "ordered": ordered}


def remove_payment_method(payment_method: str) -> dict:
	"""Remove a payment method and re-densify so the team keeps a dense, primary-
	first order (or none if it was the last).

	The row is kept as Removed, not deleted: its Payment Attempts and Webhook Events
	link to it, and the payment history must keep that link. Removed methods are not
	listed and are never charged.

	A live mandate is revoked at the gateway FIRST. Removing only our row would leave a
	standing debit permission alive at the bank while the customer believes they
	have withdrawn it — the one failure here that costs them money rather than
	convenience. If the gateway refuses the revoke we keep the row, so the method
	the customer can still see is the one the bank still honours.
	"""
	from central.billing.payments import mandates
	from central.billing.payments.mandate_status import LIVE_METHOD_STATUSES

	method = frappe.get_doc("Payment Method", payment_method, for_update=True)
	revoked = False
	is_live_mandate = method.method_type == mandates.MANDATE_METHOD and method.status in LIVE_METHOD_STATUSES
	if is_live_mandate and method.gateway_method_id:
		method = mandates.cancel_mandate(payment_method)
		revoked = True

	transition(method, "Removed", actor=frappe.session.user, reason="removed by the customer")
	method.is_default = 0
	method.save(ignore_permissions=True)
	densify_priorities(method.team)
	new_default = frappe.db.get_value(
		"Payment Method", {"team": method.team, "priority": 0, "status": "Active"}, "name"
	)
	return {"deleted": payment_method, "new_default": new_default, "mandate_revoked": revoked}


def expire_payment_methods(now=None) -> dict:
	"""Monthly scheduler: flip cards past their expiry month to `expired`.

	A card is valid through the end of its printed expiry month; the day after,
	it is no longer chargeable.
	"""
	from central.billing.platform import notifications
	from central.billing.platform.jobs import each_isolated

	today = frappe.utils.getdate(now or frappe.utils.now_datetime())
	due = [
		m.name
		for m in frappe.get_all(
			"Payment Method",
			filters={"method_type": CARD_METHOD, "status": "Active"},
			fields=["name", "expiry_month", "expiry_year"],
		)
		if m.expiry_year
		and m.expiry_month
		and frappe.utils.get_last_day(f"{int(m.expiry_year):04d}-{int(m.expiry_month):02d}-01") < today
	]

	def expire(name: str) -> str:
		method = frappe.get_doc("Payment Method", name)
		transition(method, "Expired", actor="scheduler", reason="card expiry date passed")
		# The daily job runs as the system with no session user to check.
		method.save(ignore_permissions=True)
		notifications.notify(
			method.team,
			"Card Expiry",
			context={"label": method.display_label or "Card"},
			reference_doctype="Payment Method",
			reference_name=name,
		)
		return name

	return {"expired": each_isolated("Card expiry", "Payment Method", due, expire)}


CARD_DETACHED_EVENT = "payment_method.detached"
CARD_SETUP_FAILED_EVENT = "setup_intent.setup_failed"
CARD_SAVED_EVENT = "setup_intent.succeeded"
CARD_EVENTS = (CARD_DETACHED_EVENT, CARD_SETUP_FAILED_EVENT, CARD_SAVED_EVENT)


def apply_payment_method_event(event_name: str) -> dict:
	"""Record a card event from the gateway on the Payment Method it is about.

	A card detached at the gateway can no longer be charged, so it is cancelled and
	drops out of the charge order. A failed card setup is recorded on the card with the
	gateway's reason. The card stays Pending Validation: the customer can retry on the
	same setup, so one failed try does not fail the card. A finished card setup is
	confirmed like the browser confirm, card check included, so a customer who closes
	the page after saving the card still gets it. Any other card or setup event
	(created, requires_action) is ignored.
	"""
	from central.billing.payments import charges

	event = frappe.get_doc("Webhook Event", event_name)
	if event.event_type not in CARD_EVENTS:
		charges._mark_event(event, "Ignored")
		return {"handled": False, "reason": "not_a_card_event"}

	payload = frappe.parse_json(event.raw_payload) if event.raw_payload else {}
	gateway_object = (payload.get("data") or {}).get("object") or {}
	is_detached = event.event_type == CARD_DETACHED_EVENT
	method = _find_event_method(event.gateway, gateway_object.get("id"), is_detached)
	if not method:
		charges._mark_event(event, "Ignored")
		return {"handled": False, "reason": "no_matching_method"}

	event.payment_method = method
	if is_detached:
		result = _cancel_detached(method)
	elif event.event_type == CARD_SAVED_EVENT:
		result = confirm_payment_method(method).status
	else:
		result = _note_setup_failure(method, gateway_object)
	charges._mark_event(event, "Processed")
	return {"handled": True, "result": result, "payment_method": method}


def _find_event_method(gateway: str, object_id: str | None, is_detached: bool) -> str | None:
	"""The method a card event is about. A detach names the card. A setup event names
	the SetupIntent: an in-app setup keeps it as its setup reference, and a hosted setup
	keeps the Checkout Session there and the SetupIntent apart."""
	if not object_id:
		return None
	if is_detached:
		return frappe.db.get_value("Payment Method", {"gateway": gateway, "gateway_method_id": object_id})
	return frappe.db.get_value(
		"Payment Method", {"gateway": gateway, "setup_reference": object_id}
	) or frappe.db.get_value("Payment Method", {"gateway": gateway, "setup_intent_id": object_id})


def _cancel_detached(payment_method: str) -> str:
	method = frappe.get_doc("Payment Method", payment_method, for_update=True)
	if method.status not in ("Active", "Paused"):
		return method.status

	transition(method, "Cancelled", actor="webhook", reason="detached at the gateway")
	method.is_default = 0
	method.save(ignore_permissions=True)
	densify_priorities(method.team)
	return "Cancelled"


def note_setup_payment_failure(gateway: str, order_id: str | None, decline: dict) -> str | None:
	"""Keep a declined authorisation payment (a Razorpay mandate order) on the method it
	was for. Returns the method, or None when the order is not a setup of ours."""
	if not order_id:
		return None
	name = frappe.db.get_value(
		"Payment Method", {"gateway": gateway, "setup_reference": order_id, "status": "Pending Validation"}
	)
	if name:
		record_setup_failure(name, decline)
	return name


def _note_setup_failure(payment_method: str, setup_intent: dict) -> str:
	error = setup_intent.get("last_setup_error") or {}
	record_setup_failure(
		payment_method,
		{
			"failure_code": error.get("code") or "setup_failed",
			"decline_code": error.get("decline_code"),
			"failure_reason": error.get("message"),
			"raw": error,
		},
	)
	return "noted"


def record_setup_failure(payment_method: str, decline: dict) -> None:
	"""Keep a failed try on a setup the customer can still retry, so it stays Pending. A try
	already recorded, by its webhook or by a read of the setup, is not counted again. A setup
	that ended meanwhile, by a closed checkout or a webhook, is left as it is."""
	method = frappe.get_doc("Payment Method", payment_method, for_update=True)
	if method.status != "Pending Validation" or _has_recorded_failure(method, decline):
		return

	method.record_failure(decline)
	record_event(
		method,
		setup_lockout.SETUP_FAILED_EVENT,
		reason=method.failure_code,
		outcome=billing_event.FAILED,
		payload={"decline_code": method.decline_code, "gateway_response": decline.get("raw")},
	)
	# The webhook runs as the system, and only billing code writes a method's failure.
	method.save(ignore_permissions=True)
	setup_lockout.note_failure(method.team, method.owner, method.failure_code, method.decline_code)


def _has_recorded_failure(method: Document, failure: dict) -> bool:
	"""Whether a setup failure Billing Event of this method already holds this failure, by
	the gateway's payment id. Webhooks can come out of order, so the last answer is not enough."""
	payment_id = (failure.get("raw") or {}).get("id")
	if not payment_id:
		return False

	payloads = frappe.get_all(
		"Billing Event",
		filters={
			"subject_doctype": method.doctype,
			"subject": method.name,
			"event_type": setup_lockout.SETUP_FAILED_EVENT,
		},
		pluck="payload",
	)
	responses = [
		(frappe.parse_json(payload) or {}).get("gateway_response") for payload in payloads if payload
	]
	return any(response.get("id") == payment_id for response in responses if response)
