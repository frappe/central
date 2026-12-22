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

We never ask the customer for the card network. Each card tile says which networks
its rail accepts, and the network is read from the gateway only when a setup is
confirmed. Once a Payment Method exists its own `gateway` settles it for life;
nothing here is consulted at charge time.

**An operator can pause a network for new auto-pay setups on one gateway.** Each
network then goes to the first gateway that carries it in the currency and has not
paused it, the currency's default first. A network no gateway takes is not offered.
One-time payments are never paused.
"""

import frappe

from central.billing.gateways import capabilities
from central.billing.payments.decline import NETWORK_PAUSED

RECHARGE = "recharge"
MANDATE = "mandate"

CARD = "Card"
UPI = "UPI"
UPI_AUTOPAY = "UPI Autopay"
NETBANKING = "Netbanking"

# `adapters` maps each adapter that may carry the tile to what the tile says on it, and
# the keys are the allowlist. On the recharge surface a tile follows the default gateway
# of the currency. On the auto-pay surface each gateway that takes some networks gets its
# own tile. `currencies = None` means every currency the adapter settles. A tile always
# names its networks, so a customer with an unusual card can see whether the rail takes it.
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
				# RuPay is an Indian network, so a USD card is Visa or Mastercard.
				"networks_by_currency": {"USD": ["visa", "mastercard"]},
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

# How people read each network the catalogue names.
NETWORK_NAMES = {
	"visa": "Visa",
	"mastercard": "Mastercard",
	"rupay": "RuPay",
	"diners": "Diners",
	"upi": "UPI",
}
# The pause that holds back every card network on a gateway, as a catalogue key.
ALL_CARDS = "allcards"
UPI_NETWORK = "upi"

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
	"""The enabled gateway that carries this instrument in this currency, if any. For a new
	auto-pay setup it is the first gateway that takes it now."""
	if surface == MANDATE:
		gateways = routed_gateways(instrument, currency)
		return gateways[0] if gateways else None
	resolved = _resolve(get(instrument, surface), currency)
	return resolved[1] if resolved else None


def routed_gateways(instrument: str, currency: str) -> list[str]:
	"""The gateways that take new auto-pay setups of this instrument in this currency."""
	return [tile["gateway"] for tile in _routed_tiles(get(instrument, MANDATE), currency)]


def require_routed(gateway: str | None, instrument: str, currency: str) -> None:
	"""Refuse to start a new auto-pay setup on a gateway that does not take this instrument now."""
	if not gateway or gateway not in routed_gateways(instrument, currency):
		frappe.throw(
			frappe._(
				"This payment option isn't available right now. Choose another one, or add credit instead."
			),
			frappe.ValidationError,
		)


def instrument_for(method_type: str) -> str:
	"""The auto-pay instrument that saves a method of this type."""
	for entry in CATALOGUE:
		if entry["surface"] == MANDATE and entry["method_type"] == method_type:
			return entry["instrument"]
	frappe.throw(frappe._("{0} is not a payment option here.").format(method_type), frappe.ValidationError)


def is_network_paused(gateway: str, network: str | None) -> bool:
	"""Whether new auto-pay setups of this network are paused on the gateway. A card of
	unknown network is held back only by an "All cards" pause."""
	return _is_paused(_paused_networks(gateway), network_key(network))


def get_routing(currency: str) -> list[dict]:
	"""Where a new auto-pay setup of each network goes in this currency. `gateway` is None
	for a network no gateway takes now, which customers are not offered."""
	routed = {
		network: tile["gateway"] for tile in available(currency, MANDATE) for network in tile["networks"]
	}
	return [
		{"network": NETWORK_NAMES[network], "gateway": routed.get(network)} for network in _networks(currency)
	]


def _networks(currency: str) -> list[str]:
	"""Every network the catalogue can save for auto-pay in this currency, in catalogue order."""
	networks = {}
	for entry in CATALOGUE:
		if entry["surface"] != MANDATE or (entry["currencies"] and currency not in entry["currencies"]):
			continue
		for adapter_key in entry["adapters"]:
			if capabilities.is_rail_for(adapter_key, currency):
				networks.update(dict.fromkeys(_adapter_networks(entry, adapter_key, currency)))
	return list(networks)


def get_pause_refusal(gateway: str, network: str | None) -> dict | None:
	"""The failure of a new auto-pay setup of this network on the gateway, when the network
	is paused there. None when it is not paused."""
	if not is_network_paused(gateway, network):
		return None
	return {
		"failure_code": NETWORK_PAUSED,
		"failure_reason": f"New {network or 'card'} auto-pay setups are paused on {gateway}.",
	}


def get_setup_pause_refusal(method) -> dict | None:
	"""The pause failure of a setup: a UPI mandate is of the UPI network, a card of its own."""
	network = "UPI" if method.method_type == UPI_AUTOPAY else method.card_network
	return get_pause_refusal(method.gateway, network)


def network_key(name: str | None) -> str | None:
	"""The catalogue key of a network however a gateway spells it: "MasterCard",
	"Mastercard" and "mastercard" are all "mastercard"."""
	return (name or "").replace(" ", "").lower() or None


def network_name(name: str | None) -> str | None:
	"""A network as people read it, such as "Mastercard" for Razorpay's "MasterCard"."""
	return NETWORK_NAMES.get(network_key(name), name)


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
		if surface == MANDATE:
			offered.extend(_routed_tiles(entry, currency))
			continue
		resolved = _resolve(entry, currency)
		if resolved:
			offered.append(_tile(entry, *resolved, surface))
	return offered


def _routed_tiles(entry: dict, currency: str) -> list[dict]:
	"""One auto-pay tile per gateway that takes some of the entry's networks now. Each
	network goes to the first gateway that carries it and has not paused it."""
	routed = {}
	taken = set()
	for adapter_key, gateway in _carriers(entry, currency):
		paused = _paused_networks(gateway)
		networks = [
			network
			for network in _adapter_networks(entry, adapter_key, currency)
			if network not in taken and not _is_paused(paused, network)
		]
		if networks:
			routed[(adapter_key, gateway)] = networks
			taken.update(networks)
	return [
		_tile(entry, adapter_key, gateway, MANDATE, networks, is_first=index == 0)
		for index, ((adapter_key, gateway), networks) in enumerate(routed.items())
	]


def _carriers(entry: dict, currency: str) -> list[tuple[str, str]]:
	"""The adapters that may carry the entry in this currency, each with its enabled
	gateway, the currency's default first."""
	if entry["currencies"] and currency not in entry["currencies"]:
		return []
	default = _default_adapter(currency)
	ordered = sorted(entry["adapters"], key=lambda adapter_key: adapter_key != default)
	carriers = [(adapter_key, _carrier_gateway(entry, adapter_key, currency)) for adapter_key in ordered]
	return [(adapter_key, gateway) for adapter_key, gateway in carriers if gateway]


def _carrier_gateway(entry: dict, adapter_key: str, currency: str) -> str | None:
	"""The adapter's enabled gateway when it may carry the entry in this currency. Razorpay
	saves a USD card for auto-pay only behind the USD default (ADR 0032)."""
	from central.billing.api.dashboard._shared import _enabled_gateway_for_currency, _settling_gateway

	is_card_mandate = entry["surface"] == MANDATE and entry["instrument"] == CARD
	if is_card_mandate and capabilities.is_card_mandate_carrier_for(adapter_key, currency):
		return _settling_gateway(currency, adapter_key)
	return _enabled_gateway_for_currency(currency, adapter_key)


def _adapter_networks(entry: dict, adapter_key: str, currency: str) -> list[str]:
	"""The networks the adapter takes for the entry in this currency."""
	on_adapter = entry["adapters"][adapter_key]
	return on_adapter.get("networks_by_currency", {}).get(currency, on_adapter["networks"])


def _paused_networks(gateway: str) -> set[str]:
	"""The networks paused for new auto-pay setups on the gateway, as catalogue keys."""
	names = frappe.get_all(
		"Payment Gateway Pause",
		filters={"parent": gateway, "parenttype": "Payment Gateway", "parentfield": "paused_networks"},
		pluck="network",
	)
	return {network_key(name) for name in names}


def _is_paused(paused: set[str], network: str | None) -> bool:
	if network == UPI_NETWORK:
		return network in paused
	return ALL_CARDS in paused or network in paused


def _tile(
	entry: dict,
	adapter_key: str,
	gateway: str,
	surface: str,
	networks: list[str] | None = None,
	is_first: bool = True,
) -> dict:
	on_adapter = entry["adapters"][adapter_key]
	networks = list(on_adapter["networks"]) if networks is None else networks
	tile = {
		"key": f"{entry['instrument']}:{gateway}",
		"instrument": entry["instrument"],
		"label": entry["label"],
		"description": on_adapter["description"],
		"networks": networks,
		"gateway": gateway,
		"adapter_key": adapter_key,
		"surface": surface,
	}
	if surface == MANDATE and entry["instrument"] == CARD:
		tile.update(_card_words(networks, is_first))
	return tile


def _card_words(networks: list[str], is_first: bool) -> dict:
	"""The label and line of an auto-pay card tile, from the networks it takes. A second
	card tile is named by its networks, so the customer can tell the two apart."""
	names = frappe.utils.comma_or([NETWORK_NAMES[network] for network in networks], add_quotes=False)
	return {
		"label": frappe._("Card") if is_first else names,
		"description": frappe._("{0}, charged automatically each month").format(names),
	}
