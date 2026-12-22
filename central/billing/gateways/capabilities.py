# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""What a gateway may do in one currency (ADR 0022).

The silent-debit ceiling is a property of *(gateway, currency)*, not of the
provider. Stripe pulls any amount in USD and at most ₹15,000 in INR, because the
RBI ceiling follows the currency and the merchant's country rather than the brand
on the rail. A per-adapter scalar cannot say that, so the ceiling lives on the
`Payment Gateway Currency` row and this module is the only place that reads it.

Amounts here are floats in MAJOR units (₹, $), like all money in billing.
"""

import frappe

# The RBI off-session ceiling for our merchant category. It binds every gateway
# settling INR, ours included, so it is a floor on configuration rather than a
# default an admin may raise.
INR_SILENT_CEILING = 15000.0


def currency_row(gateway: str, currency: str) -> frappe._dict | None:
	"""The gateway's row for this currency, or None if it does not settle it."""
	rows = frappe.get_all(
		"Payment Gateway Currency",
		filters={"parent": gateway, "parenttype": "Payment Gateway", "currency": currency},
		fields=["max_silent_charge", "requires_predebit_notice"],
		limit=1,
	)
	return rows[0] if rows else None


def silent_charge_ceiling(gateway: str, currency: str) -> float | None:
	"""Largest amount `gateway` may pull off-session in `currency`; None = no ceiling.

	The configured ceiling wins where there is one, and the regulatory ceiling for
	the currency answers where there isn't. So a half-configured gateway, or one
	with no row for the currency at all, still cannot silently pull ₹50,000 — the
	RBI line holds whether or not an admin has filled the field in.
	"""
	row = currency_row(gateway, currency)
	configured = frappe.utils.flt(row.max_silent_charge) if row else 0.0
	statutory = regulatory_ceiling(currency)
	if not configured:
		return statutory
	# A stricter number is a business choice; a higher one is never allowed to win.
	return min(configured, statutory) if statutory is not None else configured


def is_within_silent_ceiling(gateway: str, currency: str | None, amount: float) -> bool:
	"""Whether `amount` may be debited off-session on this rail. An amount equal to the
	ceiling is allowed."""
	ceiling = silent_charge_ceiling(gateway, currency)
	return ceiling is None or frappe.utils.flt(amount) <= ceiling


def requires_predebit_notice(gateway: str, currency: str) -> bool:
	"""Whether every off-session debit on this rail is preceded by a notice."""
	row = currency_row(gateway, currency)
	return bool(row and row.requires_predebit_notice)


# Gateways that issue the RBI pre-debit notification themselves and hold the debit
# for their own window. We must not run ours on top of theirs.
SELF_NOTIFYING_GATEWAYS = ("Stripe",)


def self_notifies(gateway: str) -> bool:
	"""Whether this gateway sends the pre-debit notice and holds the charge itself."""
	return gateway in SELF_NOTIFYING_GATEWAYS


def is_regulated_currency(currency: str) -> bool:
	"""Currencies whose silent-debit ceiling is set by regulation, not by us."""
	return currency == "INR"


def is_hosted_card_setup_allowed(adapter_key: str, currency: str) -> bool:
	"""Whether a card saved on the gateway's hosted page can be charged off-session.

	Hosted Stripe Checkout cannot register an India card mandate, so a card it saves
	in a regulated currency is refused on every later debit.
	"""
	return not (adapter_key == "Stripe" and is_regulated_currency(currency))


def is_card_country_allowed(adapter_key: str, card_country: str | None, currency: str | None) -> bool:
	"""Whether the gateway can charge a card issued in this country, in the team's currency."""
	# Our Stripe account is based in India. Stripe charges a card issued in India only in
	# INR ("Domestic transactions in India must present in INR"). A card issued outside
	# India is an export, which needs a billing address outside India, and a team billed
	# in INR always has one in India. A card of unknown country is left to the gateway.
	if adapter_key != "Stripe" or not card_country:
		return True
	return (card_country.upper() == "IN") == (currency == "INR")


def regulatory_ceiling(currency: str) -> float | None:
	"""The ceiling the law imposes on this currency, whatever the gateway."""
	return INR_SILENT_CEILING if is_regulated_currency(currency) else None


# Razorpay is a rail for INR only. It keeps a USD row to settle PayPal "Via Razorpay",
# which teams moved from v1 use, and to save USD cards behind Stripe (below).
RAIL_CURRENCIES = {"Razorpay": ("INR",)}


def is_rail_for(adapter_key: str, currency: str) -> bool:
	"""Whether the gateway may be a team's default, card, mandate or top-up rail in this currency."""
	allowed = RAIL_CURRENCIES.get(adapter_key)
	return allowed is None or currency in allowed


# The currencies Razorpay saves a recurring card in, each with the most one charge of the
# token may take. Razorpay caps an INR token at Rs. 10,00,000: above it order.create refuses
# the mandate with "The max amount may not be greater than 100000000". US$10,000 is our own
# choice. In USD, Razorpay saves a card only behind the USD default, for a network the default
# does not take now (ADR 0032). It is never the USD default, a top-up rail or UPI.
RAZORPAY_CARD_TOKEN_MAX = {"INR": 1000000, "USD": 10000}


def is_card_mandate_carrier_for(adapter_key: str, currency: str) -> bool:
	"""Whether the gateway may save a card for auto-pay in this currency."""
	is_razorpay_card_currency = adapter_key == "Razorpay" and currency in RAZORPAY_CARD_TOKEN_MAX
	return is_rail_for(adapter_key, currency) or is_razorpay_card_currency
