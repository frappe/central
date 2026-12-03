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

# `adapter = None` means the default gateway of the currency, and `description` then
# names the networks per adapter. `currencies = None` means every currency the
# adapter settles. A tile always names its networks, so a customer with an unusual
# card can see whether the rail takes it.
CATALOGUE = (
	{
		"surface": RECHARGE,
		"instrument": CARD,
		"label": "Card",
		"description": {
			"Stripe": "Visa, Mastercard or Amex",
			"Razorpay": "Visa, Mastercard, RuPay, Amex or Diners",
		},
		"adapter": None,
		"method_type": None,
		"currencies": None,
	},
	{
		"surface": RECHARGE,
		"instrument": UPI,
		"label": "UPI",
		"description": "Pay from your bank account",
		"adapter": "Razorpay",
		"method_type": None,
		"currencies": ("INR",),
	},
	{
		"surface": RECHARGE,
		"instrument": NETBANKING,
		"label": "Netbanking",
		"description": "Pay through your bank's own site",
		"adapter": "Razorpay",
		"method_type": None,
		"currencies": ("INR",),
	},
	{
		"surface": MANDATE,
		"instrument": CARD,
		"label": "Card",
		"description": {
			"Stripe": "Visa or Mastercard, charged automatically each month",
			"Razorpay": "Visa, Mastercard or RuPay, charged automatically each month",
		},
		"adapter": None,
		"method_type": "Card",
		"currencies": None,
	},
	{
		"surface": MANDATE,
		"instrument": UPI_AUTOPAY,
		"label": "UPI",
		"description": "Authorise a UPI mandate once; we debit it each month",
		"adapter": "Razorpay",
		"method_type": "UPI Autopay",
		"currencies": ("INR",),
	},
)

BY_KEY = {(entry["surface"], entry["instrument"]): entry for entry in CATALOGUE}

NO_MANDATE_NETWORKS = ("Amex", "Diners")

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
	from central.billing.api.dashboard._shared import _enabled_gateway_for_currency

	entry = get(instrument, surface)
	if entry["currencies"] and currency not in entry["currencies"]:
		return None
	adapter_key = entry["adapter"] or _default_adapter(currency)
	return _enabled_gateway_for_currency(currency, adapter_key) if adapter_key else None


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
		gateway = gateway_for(entry["instrument"], currency, surface)
		if gateway:
			offered.append(_tile(entry, gateway, surface))
	return offered


def _tile(entry: dict, gateway: str, surface: str) -> dict:
	adapter_key = frappe.db.get_value("Payment Gateway", gateway, "adapter_key")
	description = entry["description"]
	return {
		"instrument": entry["instrument"],
		"label": entry["label"],
		"description": description.get(adapter_key) if isinstance(description, dict) else description,
		"gateway": gateway,
		"adapter_key": adapter_key,
		"surface": surface,
	}
