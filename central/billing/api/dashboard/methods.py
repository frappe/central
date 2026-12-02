# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Payment-method dashboard endpoints: list/options, card + Razorpay-recurring
setup, and fallback-order management. Gateway secrets are never returned.
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from central.billing import authz
from central.billing.api.dashboard._shared import (
	_add_method_gateway,
	_card_gateway,
	_enabled_gateway_for_currency,
	_named_gateway,
	_require_billing_setup,
	_require_manage,
	_resolve_team,
	_team_currency,
)
from central.billing.doctype.payment_method.payment_method import without_expired_setups
from central.billing.payments import decline


@frappe.whitelist()
def list_payment_methods(team: str | None = None) -> list[dict]:
	"""Payment methods — display fields only; gateway secrets are never returned.

	Hides Cancelled methods, ones still mid-setup (Pending Validation) and setups
	that expired unfinished: until a card clears the micro-charge it isn't usable,
	isn't in the charge order, and would only confuse the list (it has no
	label/expiry yet). A card that expired after use stays listed."""
	team = _resolve_team(team)
	rows = frappe.get_all(
		"Payment Method",
		filters={"team": team, "status": ["not in", ["Cancelled", "Pending Validation"]]},
		fields=[
			"validated_at",
			"name",
			"method_type",
			"status",
			"display_label",
			"is_default",
			"priority",
			"reauth_required",
			"expiry_month",
			"expiry_year",
			"mandate_max_amount",
			"mandate_currency",
		],
		order_by="priority asc, creation asc",
	)
	listed = without_expired_setups(rows)
	for row in listed:
		del row["validated_at"]
	return listed


@frappe.whitelist()
def get_payment_method_options(team: str | None = None) -> dict:
	"""What the team can set up, resolved from their billing currency (ADR 0023).

	The customer picks an instrument and the instrument picks the gateway. Stripe
	takes everything a Stripe India account can carry — here, a Visa or Mastercard
	mandate — and Razorpay takes what it cannot: UPI Autopay, and card mandates on
	RuPay, Amex and Diners. An INR team therefore sees three tiles; elsewhere there
	is only the card.

	This is the **mandate** surface: what can be saved and debited later. Wallet
	recharge is a different surface with its own instruments (netbanking tops up a
	wallet but cannot be saved), served by `create_topup_order`.

	`instruments` is the tile list. `methods` is the older flat list of what can be
	saved, kept for callers that have not moved to tiles yet."""
	team = _resolve_team(team)
	currency = _team_currency(team)
	from central.billing.payments import instruments as instrument_catalogue

	tiles = instrument_catalogue.available(currency, instrument_catalogue.MANDATE)
	gap_note = instrument_catalogue.mandate_gap_note(currency)

	methods: list[str] = []
	publishable_key = None
	card_gw = _card_gateway(currency)
	if card_gw:
		from central.billing.gateways.registry import get_adapter

		publishable_key = get_adapter(frappe.get_doc("Payment Gateway", card_gw)).get_credential("api_key")
		methods.append("Card")

	# UPI Autopay is a Razorpay e-mandate (INR), offered only where an enabled
	# Razorpay gateway handles the currency — independent of the card rail above.
	upi = {"allow_upi": False, "upi_block_reason": None, "upi_limit": None}
	if _enabled_gateway_for_currency(currency, "Razorpay"):
		from central.billing.payments import mandates

		elig = mandates.upi_eligibility(team)
		methods.append("UPI Autopay")
		upi = {"allow_upi": elig["eligible"], "upi_block_reason": elig["reason"], "upi_limit": elig["limit"]}

	return {
		"gateway": card_gw,
		"adapter_key": "Stripe" if card_gw else None,
		"currency": currency,
		"instruments": tiles,
		# What no tile here can do, said plainly rather than left as an absence.
		"note": gap_note,
		"methods": methods,
		"publishable_key": publishable_key,
		**upi,
	}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60, user_based=True)
def initiate_card_setup(team: str | None = None, gateway: str | None = None) -> dict:
	"""Begin adding a card (gateway SetupIntent → client_secret). Real PAN is
	collected client-side by the gateway SDK (PCI), never by our server."""
	team = _resolve_team(team, authz.MANAGE)
	_require_billing_setup(team)
	currency = _team_currency(team)
	gateway = _named_gateway(gateway, currency)
	# Saved cards are a Stripe-only rail (ADR 0005), so resolve the currency's Stripe
	# gateway — for INR that's the Stripe gateway, not the Razorpay currency default.
	gateway = gateway or _card_gateway(currency)
	from central.billing.gateways.base import customer_safe_gateway_errors
	from central.billing.payments import payments

	with customer_safe_gateway_errors():
		return payments.initiate_payment_method_setup(team, gateway)


@frappe.whitelist()
def get_setup_wait(team: str | None = None) -> dict:
	"""How long the caller must wait before a new setup or top-up. It creates nothing."""
	team = _resolve_team(team)
	from central.billing.payments import setup_lockout

	wait = setup_lockout.wait_for(team, frappe.session.user)
	if not wait:
		return {"message": None, "seconds": None}
	return {"message": setup_lockout.wait_message(wait), "seconds": int(wait.total_seconds())}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60, user_based=True)
def confirm_card(payment_method: str | None = None) -> dict:
	"""Confirm a card the customer saved in the console card dialog.

	1. The caller must hold billing manage on the method's team.
	2. The card, its label, expiry, mandate and any refusal are read from the gateway
	   by the setup this method was opened with, never taken from the request.
	3. A saved card runs the micro-charge validation and answers its confirmation.
	4. A card the bank refused at setup answers why and what to do next, and the
	   method stays Pending Validation. The setup webhook records the failure."""
	from central.billing.payments import payments

	team = frappe.db.get_value("Payment Method", payment_method, "team")
	_require_manage(team)
	try:
		return payments.confirm_payment_method(payment_method).get_confirmation()
	except payments.CardDeclinedAtSetup as declined:
		frappe.clear_last_message()  # the reason goes back in the answer, not as a second alert
		return {"payment_method": payment_method, "status": "Pending Validation", "message": str(declined)}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60, user_based=True)
def setup_payment_method_order(
	team: str | None = None,
	gateway: str | None = None,
	method_type: str = "UPI Autopay",
	contact: str | None = None,
	instrument: str | None = None,
	after_decline: bool = False,
) -> dict:
	"""Begin saving a Razorpay-rail method — a UPI Autopay mandate, or a card token
	for a network Stripe will not register a mandate on.

	`instrument` is what the customer tapped, and it decides the rail (ADR 0023);
	the gateway is resolved from it rather than from the currency default. Callers
	that predate the tiles still pass `method_type`. `contact` is the phone the UI
	collects inline for a card mandate when the billing profile has none (Razorpay
	requires a customer contact for recurring cards).

	`after_decline` says the customer got here from a card the other rail refused. It
	is recorded as provenance, not taken on trust: the server checks for a real
	terminal decline before stamping it."""
	team = _resolve_team(team, authz.MANAGE)
	_require_billing_setup(team)
	currency = _team_currency(team)
	gateway = _named_gateway(gateway, currency)
	from central.billing.payments import instruments as instrument_catalogue
	from central.billing.payments import mandates

	entry = instrument_catalogue.get(instrument, instrument_catalogue.MANDATE) if instrument else None
	reason = _fallback_reason(team, entry, after_decline)
	gw = (
		gateway
		or (
			instrument
			and instrument_catalogue.gateway_for(instrument, currency, instrument_catalogue.MANDATE)
		)
		or _add_method_gateway(currency).get("name")
	)
	if entry and entry["method_type"] == "Card":
		return mandates.setup_card(team, gw, contact=contact, fallback_reason=reason)
	if method_type == "Card" and not entry:
		return mandates.setup_card(team, gw, contact=contact)
	return mandates.setup_mandate(team, gw)


def _fallback_reason(team: str, entry: dict | None, after_decline: bool) -> str | None:
	"""Why this method is landing off the default rail.

	A claim of "my card was declined" is verified against the attempts we actually
	made; unverified, it falls back to the reason the instrument itself gives. The
	field feeds the gateway comparison report, so a wrong value there is a wrong
	answer to which rail authorises better.
	"""
	instrument_reason = entry["fallback_reason"] if entry else None
	if not after_decline:
		return instrument_reason
	if decline.recent_terminal_decline(team):
		return "Stripe Decline"
	return instrument_reason


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60, user_based=True)
def confirm_payment_method_order(
	payment_method: str | None = None,
	razorpay_payment_id: str | None = None,
	razorpay_order_id: str | None = None,
	razorpay_signature: str | None = None,
) -> dict:
	"""Confirm the Razorpay Checkout callback — verifies the signature, reads the token
	from the payment Razorpay holds for this method's order, and activates the mandate."""
	team = frappe.db.get_value("Payment Method", payment_method, "team")
	_require_manage(team)
	from central.billing.payments import mandates

	method = mandates.confirm_mandate(
		payment_method,
		{
			"razorpay_payment_id": razorpay_payment_id,
			"razorpay_order_id": razorpay_order_id,
			"razorpay_signature": razorpay_signature,
		},
	)
	return method.get_confirmation()


@frappe.whitelist(methods=["POST"])
def remove_payment_method(payment_method: str | None = None) -> dict:
	"""Remove a card/mandate; promotes another active method to default."""
	team = frappe.db.get_value("Payment Method", payment_method, "team")
	_require_manage(team)
	from central.billing.payments import payments

	return payments.delete_payment_method(payment_method)


@frappe.whitelist(methods=["POST"])
def set_default_payment_method(payment_method: str | None = None) -> dict:
	team = frappe.db.get_value("Payment Method", payment_method, "team")
	_require_manage(team)
	from central.billing.payments import payments

	doc = payments.set_default_payment_method(payment_method)
	return {"payment_method": doc.name, "is_default": doc.is_default, "priority": doc.priority}


@frappe.whitelist(methods=["POST"])
def reorder_payment_methods(team: str | None = None, ordered: list | str | None = None) -> dict:
	"""Set the team's fallback order (primary→backups) from a top-first list."""
	team = _resolve_team(team, authz.MANAGE)
	from central.billing.payments import payments

	return payments.reorder_payment_methods(team, ordered)
