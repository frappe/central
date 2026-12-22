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
	_named_gateway,
	_require_billing_setup,
	_require_manage,
	_resolve_team,
	_team_currency,
)
from central.billing.doctype.payment_method.payment_method import without_expired_setups
from central.billing.payments import decline, payments


@frappe.whitelist(allow_website_user=True)
def list_payment_methods(team: str | None = None) -> list[dict]:
	"""Payment methods — display fields only; gateway secrets are never returned.

	Hides Cancelled and Removed methods, setups not finished yet (Pending Validation with no
	token) and setups that expired unfinished: such a setup is not usable, is not in
	the charge order, and has no label or expiry yet. A Pending Validation method with
	a token waits for the bank to confirm it, and is listed. A card that expired after
	use stays listed. Active methods come first, in charge order."""
	team = _resolve_team(team)
	rows = frappe.get_all(
		"Payment Method",
		filters={"team": team, "status": ["not in", ["Cancelled", "Removed"]]},
		or_filters={"status": ["!=", "Pending Validation"], "gateway_method_id": ["is", "set"]},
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
	# Only Active methods are in the charge order, so every other row comes after them.
	listed = sorted(without_expired_setups(rows), key=lambda row: row["status"] != "Active")
	for row in listed:
		del row["validated_at"]
	return listed


@frappe.whitelist(allow_website_user=True)
def get_payment_method_options(team: str | None = None) -> dict:
	"""What the team can set up, resolved from their billing currency (ADR 0023).

	The customer picks an instrument and the instrument picks the gateway. A card
	goes to the default gateway of the currency (ADR 0029): Razorpay for INR, Stripe
	for USD. A network paused there for new auto-pay setups goes to the next gateway
	that carries it, on a tile of its own (ADR 0032). An INR team sees card tiles and a
	UPI tile; elsewhere only card tiles. `publishable_key` is set only where a card
	tile routes to Stripe.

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

	methods = ["Card"] if any(tile["instrument"] == instrument_catalogue.CARD for tile in tiles) else []
	publishable_key = None
	card_gw = _tile_gateway(tiles, instrument_catalogue.CARD, "Stripe")
	if card_gw:
		from central.billing.gateways.registry import get_adapter

		publishable_key = get_adapter(frappe.get_doc("Payment Gateway", card_gw)).get_credential("api_key")

	# UPI Autopay is a Razorpay e-mandate (INR), offered only where an enabled
	# Razorpay gateway handles the currency and UPI is not paused there.
	# `upi_limit` is the most a new mandate can be registered for. The customer may choose
	# less only when `can_choose_upi_limit` is true.
	upi = {
		"allow_upi": False,
		"upi_block_reason": None,
		"upi_limit": None,
		"upi_last_invoice": None,
		"can_choose_upi_limit": False,
	}
	upi_gateway = _tile_gateway(tiles, instrument_catalogue.UPI_AUTOPAY)
	if upi_gateway:
		from central.billing.payments import mandates

		elig = mandates.upi_eligibility(team)
		methods.append("UPI Autopay")
		upi = {
			"allow_upi": elig["eligible"],
			"upi_block_reason": elig["reason"],
			"upi_limit": mandates.upi_mandate_ceiling(team, upi_gateway),
			"upi_last_invoice": elig["last_invoice"],
			"can_choose_upi_limit": mandates.is_upi_limit_choice_allowed(team),
		}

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


def _tile_gateway(tiles: list[dict], instrument: str, adapter_key: str | None = None) -> str | None:
	"""The gateway of the first tile of the instrument, on the adapter when one is named."""
	for tile in tiles:
		if tile["instrument"] == instrument and adapter_key in (None, tile["adapter_key"]):
			return tile["gateway"]
	return None


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@rate_limit(limit=20, seconds=60 * 60, user_based=True)
def initiate_card_setup(team: str | None = None, gateway: str | None = None) -> dict:
	"""Begin adding a card (gateway SetupIntent → client_secret). Real PAN is
	collected client-side by the gateway SDK (PCI), never by our server."""
	team = _resolve_team(team, authz.MANAGE)
	_require_billing_setup(team)
	currency = _team_currency(team)
	from central.billing.payments import instruments as instrument_catalogue

	# This is the Stripe card field. It opens only when a card tile routes to Stripe:
	# other cards are saved on Razorpay through `setup_payment_method_order`.
	card_gateway = _tile_gateway(
		instrument_catalogue.available(currency, instrument_catalogue.MANDATE),
		instrument_catalogue.CARD,
		"Stripe",
	)
	if not card_gateway or _named_gateway(gateway, currency) not in (None, card_gateway):
		frappe.throw(
			_("A card billed in {0} is not saved here. Add it again from the Card option.").format(currency),
			frappe.ValidationError,
		)
	from central.billing.gateways.base import customer_safe_gateway_errors
	from central.billing.payments import payments

	with customer_safe_gateway_errors():
		return payments.initiate_payment_method_setup(team, card_gateway)


@frappe.whitelist(allow_website_user=True)
def get_setup_wait(team: str | None = None) -> dict:
	"""How long the caller must wait before a new setup or top-up. It creates nothing."""
	team = _resolve_team(team)
	from central.billing.payments import setup_lockout

	wait = setup_lockout.wait_for(team, frappe.session.user)
	if not wait:
		return {"message": None, "seconds": None}
	return {"message": setup_lockout.wait_message(wait), "seconds": int(wait.total_seconds())}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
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


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@rate_limit(limit=20, seconds=60 * 60, user_based=True)
def setup_payment_method_order(
	team: str | None = None,
	gateway: str | None = None,
	method_type: str = "UPI Autopay",
	contact: str | None = None,
	instrument: str | None = None,
	after_decline: bool = False,
	max_amount: float | None = None,
) -> dict:
	"""Begin saving a Razorpay method: a UPI Autopay mandate or a card mandate.

	`instrument` is what the customer tapped, and it decides the rail (ADR 0023);
	the gateway is resolved from it rather than from the currency default. Callers
	that predate the tiles still pass `method_type`. `contact` is the phone the UI
	collects inline for a card mandate when the billing profile has none (Razorpay
	requires a customer contact for recurring cards). `max_amount` is the UPI Autopay
	limit the customer chose; without it the mandate gets the most it can have.

	`after_decline` says the customer got here from a card the other rail refused. It
	is recorded as provenance, not taken on trust: the server checks for a real
	terminal decline before stamping it."""
	team = _resolve_team(team, authz.MANAGE)
	_require_billing_setup(team)
	currency = _team_currency(team)
	from central.billing.payments import instruments as instrument_catalogue
	from central.billing.payments import mandates

	saved_instrument = instrument or instrument_catalogue.instrument_for(method_type)
	gateway = _named_gateway(gateway, currency, saved_instrument)
	entry = instrument_catalogue.get(instrument, instrument_catalogue.MANDATE) if instrument else None
	reason = _fallback_reason(team, after_decline)
	gw = _mandate_gateway(gateway, saved_instrument, currency)
	# This route saves through Razorpay Checkout. A card routed to Stripe starts at `initiate_card_setup`.
	if frappe.db.get_value("Payment Gateway", gw, "adapter_key") != "Razorpay":
		frappe.throw(_("Add this card in the card form."), frappe.ValidationError)
	if entry and entry["method_type"] == "Card":
		return mandates.setup_card(team, gw, contact=contact, fallback_reason=reason)
	if method_type == "Card" and not entry:
		return mandates.setup_card(team, gw, contact=contact)
	return mandates.setup_mandate(team, gw, max_amount=max_amount)


def _mandate_gateway(gateway: str | None, instrument: str, currency: str) -> str:
	"""The gateway named, else the first that takes the instrument now. It must be able to
	charge the method later, and take new setups of the instrument now."""
	from central.billing.payments import instruments as instrument_catalogue

	gw = gateway or instrument_catalogue.gateway_for(instrument, currency)
	# A named gateway that cannot save a method gets that reason, not the routing one.
	if gw:
		payments.require_savable_gateway(gw)
	instrument_catalogue.require_routed(gw, instrument, currency)
	return gw


def _fallback_reason(team: str, after_decline: bool) -> str | None:
	"""Why this method is landing off the card it replaces.

	A claim of "my card was declined" is verified against the attempts we actually
	made. The field feeds the gateway comparison report, so a wrong value there is a
	wrong answer to which rail authorises better.
	"""
	if after_decline and decline.recent_terminal_decline(team, gateway="Stripe"):
		return "Stripe Decline"
	return None


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@rate_limit(limit=20, seconds=60 * 60, user_based=True)
def confirm_payment_method_order(
	payment_method: str | None = None,
	razorpay_payment_id: str | None = None,
	razorpay_order_id: str | None = None,
	razorpay_signature: str | None = None,
	is_checkout_closed: bool = False,
) -> dict:
	"""Confirm the Razorpay Checkout callback — verifies the signature, reads the token
	from the payment Razorpay holds for this method's order, and activates the mandate.
	With `is_checkout_closed`, the customer closed the Checkout instead: a UPI setup is
	settled from what Razorpay holds, and no callback is read."""
	team = frappe.db.get_value("Payment Method", payment_method, "team")
	_require_manage(team)
	from central.billing.payments import mandates

	if frappe.utils.sbool(is_checkout_closed):
		return mandates.settle_closed_checkout(payment_method).get_confirmation()
	method = mandates.confirm_mandate(
		payment_method,
		{
			"razorpay_payment_id": razorpay_payment_id,
			"razorpay_order_id": razorpay_order_id,
			"razorpay_signature": razorpay_signature,
		},
	)
	return method.get_confirmation()


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def remove_payment_method(payment_method: str | None = None) -> dict:
	"""Remove a card/mandate; promotes another active method to default."""
	team = frappe.db.get_value("Payment Method", payment_method, "team")
	_require_manage(team)
	from central.billing.payments import payments

	return payments.remove_payment_method(payment_method)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def set_default_payment_method(payment_method: str | None = None) -> dict:
	team = frappe.db.get_value("Payment Method", payment_method, "team")
	_require_manage(team)
	from central.billing.payments import payments

	doc = payments.set_default_payment_method(payment_method)
	return {"payment_method": doc.name, "is_default": doc.is_default, "priority": doc.priority}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def reorder_payment_methods(team: str | None = None, ordered: list | str | None = None) -> dict:
	"""Set the team's fallback order (primary→backups) from a top-first list."""
	team = _resolve_team(team, authz.MANAGE)
	from central.billing.payments import payments

	return payments.reorder_payment_methods(team, ordered)
