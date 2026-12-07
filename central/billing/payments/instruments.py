# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""What the customer picks, on which surface, and which rail it lands on (ADR 0029).

Two rules run this module.

**A card goes to the default gateway of the currency.** INR cards go to Razorpay and
USD cards to Stripe, so a change of the default moves the card rail without a code
change. UPI and netbanking exist only in INR, and only Razorpay carries them.

**Recharge is not the mandate surface.** Topping up a wallet happens once with the
customer present and no ceiling. A mandate debits later with nobody present, under
the ₹15,000 rule. They offer different instruments, because different instruments
can be saved: netbanking pays once and saves nothing, so it belongs to one surface
and not the other.

We never detect the card network. Each card tile says which networks its rail
accepts. Once a Payment Method exists its own `gateway` settles it for life;
nothing here is consulted at charge time.
"""

import frappe

RECHARGE = "recharge"
MANDATE = "mandate"

CARD = "Card"
UPI = "UPI"
UPI_AUTOPAY = "UPI Autopay"
NETBANKING = "Netbanking"

# `adapters` maps each adapter that may carry the tile to what the tile says on it.
# A tile with more than one adapter follows the default gateway of the currency, and
# the keys are the allowlist. `currencies = None` means every currency the adapter
# settles. A tile always names its networks, so a customer with an unusual card can
# see whether the rail takes it.
CATALOGUE = (
	{
		"surface": RECHARGE,
		"instrument": CARD,
		"label": "Card",
		"adapters": {
			"Stripe": {"description": "Visa, Mastercard or Amex", "networks": ["visa", "mastercard"]},
			"Razorpay": {
				"description": "Visa, Mastercard, RuPay, Amex or Diners",
				"networks": ["visa", "mastercard", "rupay", "diners"],
			},
		},
		"method_type": None,
		"currencies": None,
	},
	{
		"surface": RECHARGE,
		"instrument": UPI,
		"label": "UPI",
		"adapters": {"Razorpay": {"description": "Pay from your bank account", "networks": ["upi"]}},
		"method_type": None,
		"currencies": ("INR",),
	},
	{
		"surface": RECHARGE,
		"instrument": NETBANKING,
		"label": "Netbanking",
		"adapters": {"Razorpay": {"description": "Pay through your bank's own site", "networks": []}},
		"method_type": None,
		"currencies": ("INR",),
	},
	{
		"surface": MANDATE,
		"instrument": CARD,
		"label": "Card",
		"adapters": {
			"Stripe": {
				"description": "Visa or Mastercard, charged automatically each month",
				"networks": ["visa", "mastercard"],
			},
			"Razorpay": {
				"description": "Visa, Mastercard or RuPay, charged automatically each month",
				"networks": ["visa", "mastercard", "rupay"],
			},
		},
		"method_type": "Card",
		"currencies": None,
	},
	{
		"surface": MANDATE,
		"instrument": UPI_AUTOPAY,
		"label": "UPI",
		"adapters": {
			"Razorpay": {
				"description": "Authorise a UPI mandate once; we debit it each month",
				"networks": ["upi"],
			}
		},
		"method_type": "UPI Autopay",
		"currencies": ("INR",),
	},
)

BY_KEY = {(entry["surface"], entry["instrument"]): entry for entry in CATALOGUE}

# One line that carries the limit and the way out of it. The reason a customer
# needs is "my card isn't here and this says why"; the paragraph that explained
# which bank rails register mandates was answering a question nobody asked.
MANDATE_GAP_NOTE = "Amex or Diners can't auto-pay — top up a wallet"


def mandate_gap_note(currency: str) -> str | None:
	"""The one line the auto-pay surface owes a customer whose card cannot be saved.

	It doubles as the label of the control that takes them to the wallet, so it has
	to read as a route rather than a warning.
	"""
	return MANDATE_GAP_NOTE if currency == "INR" else None


def get(instrument: str, surface: str = MANDATE) -> dict:
	entry = BY_KEY.get((surface, instrument))
	if not entry:
		frappe.throw(frappe._("{0} is not a payment option here.").format(instrument), frappe.ValidationError)
	return entry


def gateway_for(instrument: str, currency: str, surface: str = MANDATE) -> str | None:
	"""The enabled gateway that carries this instrument in this currency, if any."""
	resolved = _resolve(get(instrument, surface), currency)
	return resolved[1] if resolved else None


def _resolve(entry: dict, currency: str) -> tuple[str, str] | None:
	"""The adapter and the enabled gateway that carry this entry, or None."""
	from central.billing.api.dashboard._shared import _enabled_gateway_for_currency

	adapter_key = _adapter_for(entry, currency)
	gateway = adapter_key and _enabled_gateway_for_currency(currency, adapter_key)
	return (adapter_key, gateway) if gateway else None


def _adapter_for(entry: dict, currency: str) -> str | None:
	"""The adapter for this entry: its only adapter, or the currency default when that is listed."""
	if entry["currencies"] and currency not in entry["currencies"]:
		return None
	adapters = entry["adapters"]
	if len(adapters) == 1:
		return next(iter(adapters))
	default = _default_adapter(currency)
	return default if default in adapters else None


def _default_adapter(currency: str) -> str | None:
	"""The adapter of the default gateway for the currency, or None when there is none."""
	from central.billing.gateways.registry import GatewayNotFound, resolve_gateway_for_currency

	try:
		gateway = resolve_gateway_for_currency(currency)
	except GatewayNotFound:
		return None
	return frappe.db.get_value("Payment Gateway", gateway, "adapter_key")


def available(currency: str, surface: str = MANDATE) -> list[dict]:
	"""The instruments a team billed in `currency` can be offered on this surface.

	An instrument whose gateway is disabled, or which does not exist in the
	currency, is left out rather than shown and refused.
	"""
	offered = []
	for entry in CATALOGUE:
		if entry["surface"] != surface:
			continue
		resolved = _resolve(entry, currency)
		if resolved:
			offered.append(_tile(entry, *resolved, surface))
	return offered


def _tile(entry: dict, adapter_key: str, gateway: str, surface: str) -> dict:
	on_adapter = entry["adapters"][adapter_key]
	return {
		"instrument": entry["instrument"],
		"label": entry["label"],
		"description": on_adapter["description"],
		"networks": list(on_adapter["networks"]),
		"gateway": gateway,
		"adapter_key": adapter_key,
		"surface": surface,
	}
