# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""UPI Autopay mandate lifecycle (issue #08).

A mandate is authorised for the team's trust-tier cap plus its GST, held to the
₹15,000 silent-debit ceiling, so a bill at the cap fits. The customer can choose a
lower limit when the team is allowed to, and the bank can confirm a lower one. A tier promotion that raises the
ceiling requires customer re-consent (re-authorisation) on a mandate registered at
the old ceiling; until then the team is held at it. A mandate with a chosen or a
bank-set limit is not asked again. Only `UPI Autopay` methods are re-authorised here.

This module never imports a gateway SDK directly — it resolves an adapter
through the registry, keeping the gateway seam intact (see gateways/base.py).
"""

import math

import frappe
from frappe import _

from central.billing.doctype.billing_profile.billing_profile import normalize_phone, usable_phone
from central.billing.gateways.base import GatewayError, MandateState, TokenState
from central.billing.gateways.capabilities import regulatory_ceiling
from central.billing.payments import instruments, mandate_refunds, payments, setup_lockout
from central.billing.payments.decline import (
	CARD_COUNTRY_REFUSED,
	ORDER_MISMATCH,
	PAYMENT_NOT_AUTHORISED,
	SIGNATURE_INVALID,
	TOKEN_REFUSED,
	TOKEN_REFUSED_REASON,
)
from central.billing.payments.mandate_status import ENDED_MANDATE_STATUSES
from central.billing.revenue import tax
from central.billing.states import record_event, transition

MANDATE_METHOD = "UPI Autopay"
CARD_METHOD = "Card"

# UPI Autopay recurring ceiling (merchant-category-code limit): a recurring UPI
# payment for this MCC cannot exceed Rs. 1,00,000. Above this the mandate would
# fail at charge time, so we block UPI setup and steer the team to a card.
UPI_RECURRING_MAX = 100000

# Razorpay recurring-card token ceiling, per currency — cards are exempt from the UPI MCC
# limit, but Razorpay still caps an INR token's max_amount at Rs. 10,00,000 (100,000,000
# paise, the value the adapter multiplies up to). Going above it makes order.create reject
# the mandate with "The max amount may not be greater than 100000000". USD is our own
# choice: the most one auto-pay charge of a USD card may take.
CARD_TOKEN_MAX = {"INR": 1000000, "USD": 10000}

# A setup order authorises one unit (₹1 or US$1: 100 in minor units); its payment carries the token.
SETUP_AUTHORISATION_MINOR_UNITS = 100
# Setup orders auto-capture, so the captured payment is the one that is refunded.
SETUP_PROOF_EVENTS = ("payment.captured",)
# Why a UPI setup ended before the hourly job: its checkout cannot be reopened.
CLOSED_CHECKOUT_REASON = "checkout closed"
REPLACED_SETUP_REASON = "replaced by a new setup"
LIMIT_LOWERED_EVENT = "Mandate Limit Lowered"
# A team's own UPI limit choice on its billing profile. Default follows Billing Settings.
UPI_LIMIT_CHOICES = {"Allowed": True, "Fixed": False}


def team_cap(team: str):
	"""Current trust-tier monthly cap for a team (0 when no tier exists yet)."""
	from central.billing.catalog.entitlements import get_team_caps

	return get_team_caps(team).max_spend or 0


def upi_mandate_ceiling(team: str, gateway: str) -> int:
	"""The most a new UPI Autopay mandate can have. Razorpay registers whole rupees only, so the
	ceiling is rounded down to what the token will carry."""
	return math.floor(payments.mandate_ceiling(team, gateway, "INR"))


def is_upi_limit_choice_allowed(team: str) -> bool:
	"""Whether the team's customer can set a UPI Autopay limit below the maximum.

	1. Allowed on the team's billing profile allows it.
	2. Fixed on the team's billing profile refuses it.
	3. Default, or no billing profile, follows Billing Settings."""
	from central.billing import settings

	choice = frappe.db.get_value("Billing Profile", team, "upi_limit_choice")
	if choice in UPI_LIMIT_CHOICES:
		return UPI_LIMIT_CHOICES[choice]
	return settings.is_upi_limit_choice_allowed_by_default()


def last_invoice_amount(team: str):
	"""Most recent invoice total for the team (0 when none) — used to predict
	whether a recurring charge would breach the UPI limit."""
	rows = frappe.get_all(
		"Invoice", filters={"team": team}, fields=["total"], order_by="creation desc", limit=1
	)
	return frappe.utils.flt(rows[0].total) if rows else 0.0


def upi_eligibility(team: str) -> dict:
	"""Whether UPI Autopay is usable for a team, given the Rs. 1,00,000 recurring
	limit. Blocked when the trust-tier cap with GST, or the last invoice, would breach it."""
	cap = tax.with_output_tax(team, team_cap(team))
	last = last_invoice_amount(team)
	reason = None
	if cap >= UPI_RECURRING_MAX:
		reason = _(
			"Your spend cap with GST (₹{0}) is at or above the ₹{1} UPI Autopay recurring limit. Set up a card instead."
		).format(f"{cap:,.0f}", f"{UPI_RECURRING_MAX:,.0f}")
	elif last >= UPI_RECURRING_MAX:
		reason = _(
			"Your last invoice (₹{0}) is at or above the ₹{1} UPI Autopay recurring limit. Set up a card instead."
		).format(f"{last:,.0f}", f"{UPI_RECURRING_MAX:,.0f}")
	return {
		"eligible": reason is None,
		"reason": reason,
		"cap": cap,
		"last_invoice": last,
	}


def _adapter(gateway: str):
	from central.billing.gateways.registry import get_adapter

	return get_adapter(frappe.get_doc("Payment Gateway", gateway))


def _prefill(team: str) -> dict:
	"""Contact details to pre-populate the Razorpay Checkout sheet so the customer
	isn't re-asked for the name/email/phone we already hold. Razorpay does NOT
	auto-fill these from `customer_id` in recurring mode, so Checkout must be handed
	an explicit `prefill` block. Only non-empty values are included."""
	p = (
		frappe.db.get_value("Billing Profile", team, ["legal_name", "email", "phone"], as_dict=True)
		or frappe._dict()
	)
	out = {}
	if p.legal_name:
		out["name"] = p.legal_name
	if p.email:
		out["email"] = p.email
	if p.phone:
		out["contact"] = p.phone
	return out


def _ensure_customer(team: str, gateway: str, adapter, customer_id: str | None = None) -> str:
	"""Reuse-or-create a gateway customer for a mandate setup. Recurring orders
	need a customer (see payments.ensure_gateway_customer for the why); shared so
	the card-lifecycle (#05) and mandate (#08) paths provision identically."""
	return payments.ensure_gateway_customer(team, gateway, adapter, customer_id)


def _require_card_contact(
	team: str, gateway: str, adapter, customer_id: str, contact: str | None = None
) -> str:
	"""Ensure the customer for a Razorpay *card* mandate carries a contact (phone) —
	without it Razorpay errors "The contact field is required for recurring links".
	(UPI Autopay does not need one, so this is only called from the card path.)
	Returns the customer id to use for the order, which may differ from the input
	(see _switch_to_existing_customer).

	The phone is optional on the billing profile, so the dashboard collects it inline
	at card setup when missing and passes it here. Use the inline `contact` else the
	profile's phone; persist an inline one back to the profile (asked once); sync
	name/email/contact onto the (possibly reused / older, contactless) customer.
	"""
	if frappe.db.get_value("Payment Gateway", gateway, "adapter_key") != "Razorpay":
		return customer_id
	p = (
		frappe.db.get_value(
			"Billing Profile", team, ["legal_name", "email", "phone", "country"], as_dict=True
		)
		or frappe._dict()
	)
	phone = _card_phone(team, p, contact)

	try:
		adapter.update_customer(
			customer_id, {"name": p.legal_name or team, "team": team, "email": p.email, "contact": phone}
		)
		return customer_id
	except Exception as e:
		if "already exists" not in str(e).lower():
			raise
		return _switch_to_existing_customer(team, gateway, adapter, customer_id)


def _card_phone(team: str, profile, contact: str | None) -> str:
	"""The inline `contact`, else the profile's phone. Throws when there is neither."""
	contact = _inline_phone(contact, profile.country)
	phone = contact or str(profile.phone or "").strip()
	if not phone:
		frappe.throw(
			_("A phone number is required to set up automatic payments on this card."),
			frappe.ValidationError,
		)
	# An inline-provided phone is saved to the profile so it's collected only once.
	# Saved BEFORE the recovery path so gateway_customer_info() carries it.
	if contact and contact != str(profile.phone or ""):
		frappe.db.set_value("Billing Profile", team, "phone", contact)
	return phone


def _inline_phone(contact: str | None, country: str | None) -> str:
	"""An inline phone, held to the same rule as one entered on the profile."""
	contact = str(contact or "").strip()
	return normalize_phone(contact, country) if contact else contact


def _switch_to_existing_customer(team: str, gateway: str, adapter, customer_id: str) -> str:
	"""Razorpay enforces (email, contact) uniqueness per merchant. If a different
	customer already owns this identity (e.g. our stored customer was minted
	contactless and the real one already carries the phone), the edit fails
	"Customer already exists for the merchant". Swallowing it would leave a
	contactless customer and the order would then fail "contact required".
	Instead, fetch the customer that already has (email, contact) — create with
	fail_existing returns it now that the phone is on the profile — and repoint
	our stored row so the recurring order uses the contact-bearing customer."""
	corrected = adapter.create_customer(payments.gateway_customer_info(team))
	if corrected and corrected != customer_id:
		frappe.db.set_value(
			"Gateway Customer",
			{"team": team, "gateway": gateway},
			"gateway_customer_id",
			corrected,
		)
		return corrected
	return customer_id


def setup_mandate(
	team: str,
	gateway: str,
	customer_id: str | None = None,
	is_default: int = 0,
	max_amount: float | None = None,
) -> dict:
	"""Begin UPI Autopay authorisation at `max_amount`, or at the ceiling
	`upi_mandate_ceiling` gives when the customer chose no limit.

	Refuses a team above the UPI recurring limit (cap or last invoice >= Rs. 1,00,000),
	a limit below the ceiling from a team that cannot choose one, and a limit that is
	not whole rupees from ₹1 to the ceiling.
	Returns the Razorpay Checkout handles and the pending Payment Method. No money moves.
	"""
	elig = upi_eligibility(team)
	if not elig["eligible"]:
		frappe.throw(elig["reason"], frappe.ValidationError)

	ceiling = upi_mandate_ceiling(team, gateway)
	limit = _registered_limit(team, max_amount, ceiling)
	_settle_replaced_setups(team, gateway)
	# Settling a replaced setup can record the failure that starts the wait.
	setup_lockout.check(team, frappe.session.user)
	adapter = _adapter(gateway)
	with payments.setup_gateway_errors(team, gateway):
		customer_id = _ensure_customer(team, gateway, adapter, customer_id)
		# UPI Autopay carries no customer contact — no phone needed here.
		handles = adapter.setup_payment_method(
			team, {"method": "upi", "max_amount": limit, "customer_id": customer_id}
		)

	method = frappe.get_doc(
		{
			"doctype": "Payment Method",
			"team": team,
			"gateway": gateway,
			"method_type": MANDATE_METHOD,
			"status": "Pending Validation",
			"card_network": "UPI",
			"mandate_max_amount": limit,
			"has_chosen_limit": int(limit < ceiling),
			"mandate_currency": "INR",
			"gateway_customer_id": customer_id,
			"setup_reference": handles.get("order_id"),
			"is_default": is_default,
		}
	).insert(ignore_permissions=True)

	return {**handles, "payment_method": method.name, "prefill": _prefill(team)}


def _registered_limit(team: str, max_amount: float | None, ceiling: int) -> float:
	"""The limit a new mandate is registered at. The ceiling itself is not a choice, so a team
	that cannot choose a limit may still send it."""
	if max_amount is None or frappe.utils.flt(max_amount) == ceiling:
		return ceiling
	if not is_upi_limit_choice_allowed(team):
		frappe.throw(
			_("Your team cannot set a UPI Autopay limit. The mandate uses the maximum of ₹{0}.").format(
				f"{ceiling:,.0f}"
			),
			frappe.ValidationError,
		)
	return _chosen_limit(max_amount, ceiling)


def _chosen_limit(max_amount: float, ceiling: float) -> float:
	"""The limit the customer chose. Razorpay takes whole rupees only, so a fraction is refused, not cut."""
	limit = frappe.utils.flt(max_amount)
	if limit != int(limit) or not 1 <= limit <= ceiling:
		frappe.throw(
			_("Enter a mandate limit from ₹1 to ₹{0}.").format(f"{ceiling:,.0f}"),
			frappe.ValidationError,
		)
	return limit


def settle_closed_checkout(payment_method: str):
	"""Settle a UPI setup whose checkout the customer closed. Central never opens its order
	again, so it ends now unless Razorpay shows it approved. A card setup is left to the
	hourly job. Returns the method."""
	from central.billing.payments import setup_expiry

	if frappe.db.get_value("Payment Method", payment_method, "method_type") == MANDATE_METHOD:
		setup_expiry.settle_setup_now(payment_method, CLOSED_CHECKOUT_REASON, actor=frappe.session.user)
	return frappe.get_doc("Payment Method", payment_method)


def _settle_replaced_setups(team: str, gateway: str) -> None:
	"""Settle the team's unfinished UPI setups before a new one: their checkout is closed. One
	the gateway cannot be read for now is left to the hourly job, so the new setup still starts."""
	from central.billing.payments import setup_expiry

	for name in frappe.get_all(
		"Payment Method",
		filters={
			"team": team,
			"gateway": gateway,
			"method_type": MANDATE_METHOD,
			"status": "Pending Validation",
		},
		pluck="name",
	):
		try:
			setup_expiry.settle_setup_now(name, REPLACED_SETUP_REASON, actor=frappe.session.user)
		except GatewayError as error:
			frappe.logger("billing").warning(f"setup {name} not settled before a new one: {error}")


def setup_card(
	team: str,
	gateway: str,
	customer_id: str | None = None,
	contact: str | None = None,
	fallback_reason: str | None = None,
) -> dict:
	"""Begin a Razorpay recurring-card authorisation (no UPI MCC limit).

	Same Checkout → token → recurring-charge machinery as a UPI mandate, but on
	the card rail. A Razorpay card mandate needs the customer to have a contact;
	`contact` is the phone the dashboard collects inline when the profile has none.
	Returns the client-side handles plus the pending Payment Method name.
	"""
	setup_lockout.check(team, frappe.session.user)
	currency = _card_currency(team)
	adapter = _adapter(gateway)
	with payments.setup_gateway_errors(team, gateway):
		customer_id = _ensure_customer(team, gateway, adapter, customer_id)
		# May return a different (contact-bearing) customer if the held one collided.
		customer_id = _require_card_contact(team, gateway, adapter, customer_id, contact=contact)
		handles = adapter.setup_payment_method(
			team,
			{
				"method": "card",
				"currency": currency,
				"max_amount": CARD_TOKEN_MAX[currency],
				"customer_id": customer_id,
			},
		)

	method = frappe.get_doc(
		{
			"doctype": "Payment Method",
			"team": team,
			"gateway": gateway,
			"method_type": CARD_METHOD,
			"status": "Pending Validation",
			"mandate_currency": currency,
			# Where no law caps a silent debit (USD), the token's own limit is the one that binds.
			"mandate_max_amount": CARD_TOKEN_MAX[currency] if not regulatory_ceiling(currency) else None,
			"gateway_customer_id": customer_id,
			"fallback_reason": fallback_reason,
			"card_network": "RuPay" if fallback_reason == "Rupay" else None,
			"setup_reference": handles.get("order_id"),
		}
	).insert(ignore_permissions=True)

	# _require_card_contact has already persisted any inline phone onto the profile,
	# so _prefill picks it up here.
	return {**handles, "payment_method": method.name, "prefill": _prefill(team)}


def _card_currency(team: str) -> str:
	"""The team's billing currency, which a Razorpay card is saved in: INR, or USD behind Stripe."""
	currency = frappe.db.get_value("Billing Profile", team, "currency") or "INR"
	if currency not in CARD_TOKEN_MAX:
		frappe.throw(
			_("Cards billed in {0} are not saved through Razorpay.").format(currency), frappe.ValidationError
		)
	return currency


def confirm_mandate(payment_method: str, callback: dict):
	"""Confirm the Razorpay Checkout callback that authorised the mandate.

	1. The checkout-callback signature must be valid (it binds the order and payment ids).
	2. The callback's order must be the authorisation order Central opened for this method.
	3. The payment, read from Razorpay, must belong to that order and this method's
	   customer, and must be authorised or captured. The token is read from it, never
	   taken from the browser.
	A new active mandate retires any sibling active mandate for the same team+gateway
	(the re-authorisation case), so the higher ceiling cleanly supersedes.
	A method already past validation is returned as it is, so a repeated callback
	neither activates a refused mandate nor refunds an authorisation twice. The method
	is locked first, so the setup expiry job and a confirm never both act on it. A
	mandate authorised after its setup expired has its payment refunded and its token
	cancelled; the method stays Expired.
	"""
	from central.billing.payments import setup_expiry

	method = frappe.get_doc("Payment Method", payment_method, for_update=True)
	if method.status != "Pending Validation":
		setup_expiry.queue_late_release(method)
		return method
	adapter = _adapter(method.gateway)

	if not adapter.verify_payment_signature(callback):
		return _refuse_mandate(method, SIGNATURE_INVALID, "The checkout signature is invalid.")
	if not method.setup_reference or callback.get("razorpay_order_id") != method.setup_reference:
		return _refuse_mandate(method, ORDER_MISMATCH, "The callback is for another order.")
	payment = adapter.get_payment(callback.get("razorpay_payment_id"))
	if not _is_mandate_payment(method, payment):
		return _refuse_mandate(method, PAYMENT_NOT_AUTHORISED, "The payment does not authorise this mandate.")
	return _activate_mandate(method, adapter, payment, actor=frappe.session.user)


def activate_proven_mandate(payment_method: str, payment: dict, actor: str):
	"""Activate a mandate from the gateway's own setup payment, without the browser.
	A payment that does not match the setup is logged and not acted on."""
	from central.billing.payments import setup_expiry

	method = frappe.get_doc("Payment Method", payment_method, for_update=True)
	if method.status != "Pending Validation":
		_settle_late_proof(method, payment)
		return method
	if not is_proven_setup_payment(method, payment):
		frappe.logger("billing").warning(
			f"mandate {method.name} not activated: payment {payment.get('id')} does not match its setup"
		)
		return method
	reason = _reason_not_to_activate(method, payment["token_id"])
	if reason:
		return setup_expiry.expire_and_release(method.name, reason, actor=actor) or method
	return _activate_mandate(method, _adapter(method.gateway), payment, actor=actor)


def activate_confirmed_mandate(method, actor: str, *, confirmed_limit: float | None):
	"""Activate a setup that waited for its bank, once its token can be charged, at the
	`confirmed_limit` the token carries. Central checked the payment and the token it stores
	when it captured the authorisation, so the payment is not read again: the hourly refund job can have
	refunded it since.

	The caller locks the method and checks that it is Pending Validation with its stored proof."""
	from central.billing.payments import setup_expiry

	reason = _reason_not_to_activate(method, method.gateway_method_id)
	if reason:
		return setup_expiry.expire_and_release(method.name, reason, actor=actor) or method
	if failure := instruments.get_setup_pause_refusal(method):
		return _refuse_paused_network(method, failure)

	keep_confirmed_limit(method, confirmed_limit)
	_make_active(method, actor)
	mandate_refunds.queue_owed_refund(method)
	method.reload()
	return method


def _reason_not_to_activate(method, token_id: str) -> str | None:
	"""Why a proven setup must not become Active, or None. The browser confirm does not ask."""
	if _has_live_method_on_token(method, token_id):
		# The customer retried and finished another setup on the same token first.
		return "another payment method already holds this token"
	if _has_newer_mandate(method):
		# The customer chose another UPI mandate after starting this one; the newest choice wins.
		return "a newer mandate was confirmed after this setup started"
	return None


def _has_newer_mandate(method) -> bool:
	"""True when the team has an Active UPI mandate on this gateway, validated after this
	setup started. Activating this one would retire it. Cards coexist, so they never count."""
	return method.method_type == MANDATE_METHOD and bool(
		frappe.db.exists(
			"Payment Method",
			{
				"team": method.team,
				"gateway": method.gateway,
				"method_type": MANDATE_METHOD,
				"status": "Active",
				"validated_at": [">=", method.creation],
				"name": ["!=", method.name],
			},
		)
	)


def _settle_late_proof(method, payment: dict) -> None:
	"""Give back the authorisation of a setup that is no longer pending. An Active mandate confirmed
	before the capture still owes its refund; a released setup is released."""
	from central.billing.payments import setup_expiry

	if method.status == "Active" and method.gateway_method_id == payment.get("token_id"):
		if is_proven_setup_payment(method, payment):
			mandate_refunds.queue_authorisation_refund(method, payment)
		return
	setup_expiry.queue_late_release(method)


def _has_live_method_on_token(method, token_id: str) -> bool:
	"""True when another Active or pending method on the gateway already holds the token."""
	return bool(
		frappe.db.exists(
			"Payment Method",
			{
				"gateway": method.gateway,
				"gateway_method_id": token_id,
				"status": ["in", ["Active", "Pending Validation"]],
				"name": ["!=", method.name],
			},
		)
	)


def apply_setup_payment_event(event) -> str | None:
	"""Activate the mandate a captured setup payment proves. The method, or None when the
	payment is for no setup of ours."""
	if event.event_type not in SETUP_PROOF_EVENTS:
		return None
	payload = frappe.parse_json(event.raw_payload) if event.raw_payload else {}
	payment = ((payload.get("payload") or {}).get("payment") or {}).get("entity") or {}
	if not payment.get("order_id"):
		return None
	name = frappe.db.get_value(
		"Payment Method", {"gateway": event.gateway, "setup_reference": payment["order_id"]}
	)
	if name:
		activate_proven_mandate(name, payment, actor="webhook")
	return name


def is_proven_setup_payment(method, payment: dict) -> bool:
	"""True when the payment is this setup's captured authorisation (₹1 or US$1), for this team's customer."""
	return (
		_is_mandate_payment(method, payment)
		# Only a captured payment can be refunded, and the refund is always queued.
		and payment.get("status") == "captured"
		and bool(method.gateway_customer_id)
		and round(frappe.utils.flt(payment.get("amount"))) == SETUP_AUTHORISATION_MINOR_UNITS
		and (payment.get("currency") or "").upper() == (method.mandate_currency or "INR")
		and _notes_team(payment) in (None, method.team)
	)


def _notes_team(payment: dict) -> str | None:
	notes = payment.get("notes")
	return (notes.get("team") or None) if isinstance(notes, dict) else None


def _activate_mandate(method, adapter, payment: dict, actor: str):
	"""Make the mandate Active on its token and refund the authorisation payment.

	Razorpay charges a token only after the bank confirms it. Until then the method stays
	Pending Validation with its token stored, so the token webhook, the setup expiry job or
	the daily token check can activate it. A token the bank refused fails the method."""
	method.gateway_method_id = payment["token_id"]
	method.authorisation_payment_id = payment["id"]
	method.display_label = _mandate_label(method, payment)
	method.card_network = (
		instruments.network_name((payment.get("card") or {}).get("network")) or method.card_network
	)
	method.set_instrument_fingerprint(adapter.read_instrument_fingerprint(payment))
	if failure := instruments.get_setup_pause_refusal(method):
		return _refuse_paused_network(method, failure)
	if _is_domestic_card_outside_inr(method, payment):
		return _refuse_and_release(method, CARD_COUNTRY_REFUSED, "An India-issued card can pay only in INR.")
	token = _read_token_state(method, adapter)
	if token.state in ENDED_MANDATE_STATUSES:
		_refuse_mandate(method, TOKEN_REFUSED, token.reason or TOKEN_REFUSED_REASON)
		mandate_refunds.queue_authorisation_refund(method, payment)
		return method
	# The payer's contact is known only now. A method activated later has no payment to read it from.
	_fill_profile_contact(method.team, payment)
	if token.state != MandateState.CHARGEABLE:
		# Only billing code changes a method; the caller checked billing:manage or is the system.
		method.save(ignore_permissions=True)
		return method

	keep_confirmed_limit(method, token.max_amount)
	_make_active(method, actor)
	mandate_refunds.queue_authorisation_refund(method, payment)
	method.reload()
	return method


def _refuse_paused_network(method, failure: dict):
	"""Fail a setup whose network was paused on its gateway, then give back its ₹1 and its
	token. A setup started before the pause is refused too, so a pause holds at once."""
	return _refuse_and_release(method, failure["failure_code"], failure["failure_reason"])


def _is_domestic_card_outside_inr(method, payment: dict) -> bool:
	"""Whether a card issued in India is being saved in another currency. Indian cards pay
	only in INR, as on Stripe (`capabilities.is_card_country_allowed`)."""
	if method.method_type != CARD_METHOD or (method.mandate_currency or "INR") == "INR":
		return False
	if "international" not in payment:
		frappe.logger("billing").warning(
			f"setup {method.name}: payment {payment.get('id')} has no international flag"
		)
	return payment.get("international") is False


def _refuse_and_release(method, failure_code: str, reason: str):
	"""Fail a setup Central refuses, then give back its authorisation and its token."""
	from central.billing.payments import setup_expiry

	_refuse_mandate(method, failure_code, reason)
	setup_expiry.queue_late_release(method)
	return method


def _make_active(method, actor: str) -> None:
	"""Activate the method on its stored token and put it in the team's charge order."""
	transition(method, "Active", actor=actor)
	method.validated_at = frappe.utils.now_datetime()
	method.reauth_required = 0
	# Only billing code changes a method; the caller checked billing:manage or is the system.
	method.save(ignore_permissions=True)

	# A re-authorised UPI mandate supersedes the old one; cards coexist as backups
	# (the fallback list, #28), so only retire siblings for UPI mandates.
	if method.method_type == MANDATE_METHOD:
		_retire_superseded_mandates(method)
	payments.densify_priorities(method.team)  # slot the new method into the fallback order


def has_stored_setup_proof(method) -> bool:
	"""True when the method stores the token and the authorisation payment Central checked at capture."""
	return bool(method.gateway_method_id and method.authorisation_payment_id)


def _fill_profile_contact(team: str, payment: dict) -> None:
	"""Keep the phone and email the payer gave Razorpay at authorisation, where the billing
	profile has none. A mandate debit must send both. A phone the gateways refuse is not kept."""
	if not frappe.db.exists("Billing Profile", team):
		return
	profile = frappe.get_doc("Billing Profile", team)
	missing = _missing_contact(profile, payment)
	if not missing:
		return

	profile.update(missing)
	# A stored field that fails validation must not undo a mandate the gateway registered.
	profile.save_as_system("fill the payer's contact from a confirmed mandate")


def _missing_contact(profile, payment: dict) -> dict:
	"""The payer's email and usable phone, each only where the profile has none."""
	missing = {}
	if not profile.email and payment.get("email"):
		missing["email"] = payment.get("email")
	phone = None if profile.phone else usable_phone(str(payment.get("contact") or ""), profile.country)
	if phone:
		missing["phone"] = phone
	return missing


def _is_mandate_payment(method, payment: dict) -> bool:
	"""Whether the payment is an authorisation on this method's order and customer, with a token."""
	return (
		payment.get("order_id") == method.setup_reference
		and payment.get("status") in ("authorized", "captured")
		and bool(payment.get("token_id"))
		and (not method.gateway_customer_id or payment.get("customer_id") == method.gateway_customer_id)
	)


def _mandate_label(method, payment: dict) -> str:
	"""How the customer recognises the mandate: the UPI ID, or the card's network and last four digits."""
	card = payment.get("card") or {}
	if card.get("last4"):
		return f"{card.get('network') or 'Card'} ···· {card['last4']}"
	if payment.get("vpa"):
		return f"{method.method_type} · {payment['vpa']}"
	return method.method_type


def _read_token_state(method, adapter) -> TokenState:
	"""The token as the gateway reads it. MandateState.WAITING when it cannot be read now, so the method waits."""
	try:
		return adapter.get_token_state(method.gateway_customer_id, method.gateway_method_id)
	except GatewayError as error:
		frappe.logger("billing").warning(
			f"mandate {method.name} waits: its token could not be read ({error})"
		)
		return TokenState(MandateState.WAITING)


def keep_confirmed_limit(method, confirmed_limit: float | None) -> None:
	"""Keep the lower limit the bank confirmed on a UPI mandate's token, and tell the team once.
	The stored limit is never raised from the token, so a repeated read changes nothing.
	A bank-set limit ends any re-authorisation, because the bank does not allow a higher one.
	The caller holds the method's lock and saves it."""
	from central.billing.platform import notifications

	requested = frappe.utils.flt(method.mandate_max_amount)
	if method.method_type != MANDATE_METHOD or not confirmed_limit or confirmed_limit >= requested:
		return

	method.mandate_max_amount = confirmed_limit
	method.has_chosen_limit = 1
	method.reauth_required = 0
	record_event(
		method,
		LIMIT_LOWERED_EVENT,
		category="Payment Method",
		payload={"requested_limit": requested, "confirmed_limit": confirmed_limit},
	)
	notifications.notify(
		method.team,
		LIMIT_LOWERED_EVENT,
		context={"requested": f"{requested:,.0f}", "confirmed": f"{confirmed_limit:,.0f}"},
		reference_doctype="Payment Method",
		reference_name=method.name,
	)


def _refuse_mandate(method, failure_code: str, reason: str):
	"""Fail the method and return it. It does not raise, so the failure is not rolled back."""
	method.record_failure({"failure_code": failure_code, "failure_reason": reason})
	transition(method, "Failed", actor=frappe.session.user, reason=failure_code)
	# Only billing code changes a method's status; the caller checked billing:manage.
	method.save(ignore_permissions=True)
	return method


def cancel_mandate(payment_method: str):
	"""Revoke the UPI Autopay token at the gateway and mark the method cancelled."""
	method = frappe.get_doc("Payment Method", payment_method)
	if method.gateway_method_id:
		_adapter(method.gateway).cancel_mandate(
			method.gateway_method_id, customer_reference=method.gateway_customer_id
		)
	transition(method, "Cancelled", actor=frappe.session.user, reason="mandate revoked")
	method.save(ignore_permissions=True)
	return method


def reauthorise_mandate(payment_method: str) -> dict:
	"""Start a fresh authorisation at the ceiling a new mandate gets.

	The flagged mandate is still charged, up to its own maximum, until the new one
	is confirmed and supersedes it.
	"""
	method = frappe.get_doc("Payment Method", payment_method)
	return setup_mandate(method.team, method.gateway, customer_id=method.gateway_customer_id)


def has_reauth_below(team: str, amount: float) -> bool:
	"""Whether an active mandate that awaits re-authorisation has a maximum below `amount`."""
	return bool(
		frappe.get_all(
			"Payment Method",
			filters={
				"team": team,
				"method_type": MANDATE_METHOD,
				"status": "Active",
				"reauth_required": 1,
				"mandate_max_amount": ["<", amount],
			},
			limit=1,
		)
	)


def reconcile_mandates_to_cap(team: str):
	"""After a tier change, flag/clear re-authorisation on active mandates.

	An active mandate below the ceiling a new mandate would get needs re-consent
	(it is still charged, up to its own maximum). A mandate that already covers
	it, e.g. after a demotion, is cleared. A mandate whose limit the customer or
	their bank set below the ceiling is left as it is. The team is asked once, when
	a mandate is first flagged. Returns the mandates newly flagged.
	"""
	flagged = []
	for method in frappe.get_all(
		"Payment Method",
		filters={"team": team, "method_type": MANDATE_METHOD, "status": "Active", "has_chosen_limit": 0},
		fields=["name", "gateway", "mandate_max_amount", "reauth_required"],
	):
		if upi_mandate_ceiling(team, method.gateway) <= (method.mandate_max_amount or 0):
			frappe.db.set_value("Payment Method", method.name, "reauth_required", 0)
		elif _has_claimed_reauth(method.name):
			flagged.append(method.name)
			_ask_to_reauthorise(team, method.name)
	return flagged


def _has_claimed_reauth(payment_method: str) -> bool:
	"""Flag the mandate for re-authorisation unless another run did it first. Only the run
	whose update changes the row asks the team, so two overlapping runs send one notice."""
	method = frappe.qb.DocType("Payment Method")
	frappe.qb.update(method).set(method.reauth_required, 1).where(method.name == payment_method).where(
		method.reauth_required == 0
	).run()
	return frappe.db._cursor.rowcount == 1


def _ask_to_reauthorise(team: str, payment_method: str):
	"""Tell the team a mandate needs authorising again."""
	from central.billing.platform import notifications

	notifications.notify(
		team, "Mandate Reauth", reference_doctype="Payment Method", reference_name=payment_method
	)


def _retire_superseded_mandates(new_method):
	"""Cancel older active mandates for the same team+gateway once a new mandate
	(typically a re-authorisation at a higher ceiling) goes active."""
	siblings = frappe.get_all(
		"Payment Method",
		filters={
			"team": new_method.team,
			"gateway": new_method.gateway,
			"method_type": MANDATE_METHOD,
			"status": "Active",
			"name": ["!=", new_method.name],
		},
		pluck="name",
	)
	for name in siblings:
		cancel_mandate(name)
