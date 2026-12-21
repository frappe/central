# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Tests for multi-currency gateway config — issue #46.

Covers:
- resolve_gateway_for_currency: returns the correct gateway, raises GatewayNotFound
- is_default invariant: saving a row with is_default=True clears it on other gateways
- the roster invariant: exactly one row per adapter, named after it
"""

import inspect
from unittest.mock import MagicMock, patch

import frappe

from central.billing.api import billing_api, dashboard
from central.billing.gateways.registry import GatewayNotFound, resolve_gateway_for_currency
from central.billing.gateways.setup import adapter_keys, ensure_gateway_records
from central.billing.tests.test_paypal_adapter import make_paypal_gateway
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase
from central.billing.tests.utils import (
	complete_billing_profile,
	configure_gateway,
	disable_gateway,
	ensure_team,
	reset_gateway_roster,
)

ADAPTERS = ("Stripe", "Razorpay", "Paypal")


class GatewayCurrencyTestCase(IntegrationTestCase):
	"""Every gateway starts each test with no currencies and disabled, so a test only
	sees the routing it sets up itself. Rows are never deleted — they are the roster."""

	def setUp(self):
		ensure_gateway_records()
		for adapter_key in ADAPTERS:
			configure_gateway(adapter_key, [], is_enabled=0)

	def tearDown(self):
		# The roster is one shared row per adapter, so wiping it above wipes it for
		# every module that runs after this one — put the baseline routing back.
		reset_gateway_roster()


class TestResolveGatewayForCurrency(GatewayCurrencyTestCase):
	def test_returns_gateway_with_is_default_for_currency(self):
		configure_gateway("Stripe", [("USD", 1)], is_enabled=1)
		self.assertEqual(resolve_gateway_for_currency("USD"), "Stripe")

	def test_raises_gateway_not_found_when_none_configured(self):
		with self.assertRaises(GatewayNotFound):
			resolve_gateway_for_currency("JPY")

	def test_raises_gateway_not_found_when_gateway_disabled(self):
		configure_gateway("Stripe", [("USD", 1)], is_enabled=0)
		with self.assertRaises(GatewayNotFound):
			resolve_gateway_for_currency("USD")

	def test_raises_gateway_not_found_when_no_is_default_row(self):
		configure_gateway("Stripe", [("USD", 0)], is_enabled=1)
		with self.assertRaises(GatewayNotFound):
			resolve_gateway_for_currency("USD")

	def test_gateway_with_multiple_currencies(self):
		"""One merchant account settles several currencies — that is what the child
		table is for, and it is why a second row per provider is never needed."""
		configure_gateway("Stripe", [("EUR", 1), ("USD", 1)], is_enabled=1)
		self.assertEqual(resolve_gateway_for_currency("EUR"), "Stripe")
		self.assertEqual(resolve_gateway_for_currency("USD"), "Stripe")


class TestIsDefaultInvariant(GatewayCurrencyTestCase):
	"""Saving is_default=True on one gateway clears the flag on others for the same
	currency. The competition is between providers now, not between rows of one."""

	def test_setting_is_default_clears_previous_default(self):
		configure_gateway("Stripe", [("USD", 1)], is_enabled=1)
		self.assertEqual(resolve_gateway_for_currency("USD"), "Stripe")

		# PayPal now claims the USD default.
		configure_gateway("Paypal", [("USD", 1)], is_enabled=1)
		self.assertEqual(resolve_gateway_for_currency("USD"), "Paypal")

		# Stripe's row should have been cleared.
		row = frappe.db.get_value(
			"Payment Gateway Currency",
			{"parent": "Stripe", "currency": "USD"},
			"is_default",
		)
		self.assertEqual(row, 0)

	def test_different_currencies_do_not_interfere(self):
		configure_gateway("Stripe", [("USD", 1)], is_enabled=1)
		configure_gateway("Razorpay", [("INR", 1)], is_enabled=1)

		# Each owns its currency independently.
		self.assertEqual(resolve_gateway_for_currency("USD"), "Stripe")
		self.assertEqual(resolve_gateway_for_currency("INR"), "Razorpay")

	def test_disabled_gateway_does_not_hold_a_currency_hostage(self):
		configure_gateway("Stripe", [("USD", 1)], is_enabled=1)
		disable_gateway("Stripe")
		configure_gateway("Paypal", [("USD", 1)], is_enabled=1)
		self.assertEqual(resolve_gateway_for_currency("USD"), "Paypal")


class TestGatewayRoster(GatewayCurrencyTestCase):
	"""One row per adapter, named after it — enforced by the primary key, not by a
	validate() hook that a bulk write could skip."""

	def test_a_row_exists_for_every_adapter_and_is_named_after_it(self):
		for adapter_key in adapter_keys():
			self.assertTrue(frappe.db.exists("Payment Gateway", adapter_key))
			self.assertEqual(frappe.db.get_value("Payment Gateway", adapter_key, "adapter_key"), adapter_key)

	def test_a_second_row_for_the_same_adapter_is_rejected(self):
		with self.assertRaises(frappe.DuplicateEntryError):
			frappe.get_doc({"doctype": "Payment Gateway", "adapter_key": "Stripe"}).insert(
				ignore_permissions=True
			)

	def test_seeding_is_idempotent(self):
		before = frappe.db.count("Payment Gateway")
		ensure_gateway_records()
		self.assertEqual(frappe.db.count("Payment Gateway"), before)

	def test_adapter_cannot_be_repointed_at_another_provider(self):
		"""Every Payment Attempt / Webhook Event links to this row by name, so flipping
		its adapter would re-attribute settled money to a provider that never took it.

		The field is slaved to the name (autoname `field:adapter_key`), so Frappe drops
		the edit on save — renaming is off, which leaves nothing that can change it."""
		gw = frappe.get_doc("Payment Gateway", "Stripe")
		gw.adapter_key = "Razorpay"
		gw.flags.skip_credential_validation = True
		gw.save(ignore_permissions=True)

		self.assertEqual(gw.adapter_key, "Stripe")
		self.assertEqual(frappe.db.get_value("Payment Gateway", "Stripe", "adapter_key"), "Stripe")


class TestRazorpayIsAnInrRail(GatewayCurrencyTestCase):
	"""Razorpay keeps a USD row only to settle PayPal "Via Razorpay". It never routes a USD team."""

	def setUp(self):
		super().setUp()
		configure_gateway("Stripe", [("USD", 1), ("INR", 1)], is_enabled=1)
		configure_gateway("Razorpay", [("INR", 0), ("USD", 0)], is_enabled=1)

	def test_razorpay_routes_only_inr(self):
		from central.billing.api.dashboard._shared import _add_method_gateway, _enabled_gateway_for_currency

		cases = {("INR", "Razorpay"): "Razorpay", ("USD", "Razorpay"): None, ("USD", "Stripe"): "Stripe"}
		for (currency, adapter_key), expected in cases.items():
			with self.subTest(currency=currency, adapter_key=adapter_key):
				self.assertEqual(_enabled_gateway_for_currency(currency, adapter_key), expected)

		self.assertEqual(_add_method_gateway("USD").name, "Stripe")

	def test_a_usd_team_cannot_name_razorpay_but_paypal_still_settles_on_it(self):
		"""The rail check reads the stored row, so a case variant of the name is refused too."""
		import inspect
		from unittest.mock import MagicMock, patch

		from central.billing.api import billing_api, dashboard
		from central.billing.api.dashboard.invoices import _top_up_gateway
		from central.billing.tests.utils import complete_billing_profile, ensure_team

		team = ensure_team("team-usd-rail")
		complete_billing_profile(team, currency="USD")
		frappe.local.pilot_credential = frappe._dict(team=team)
		validated = frappe.utils.now_datetime()
		frappe.db.set_value(
			"Payment Gateway", {"name": ("in", ADAPTERS)}, "credentials_validated_at", validated
		)
		get_adapter = self.enterContext(patch("central.billing.gateways.registry.get_adapter", MagicMock()))
		endpoints = {
			"initiate_card_setup": lambda gw: dashboard.initiate_card_setup(team=team, gateway=gw),
			"setup_payment_method_order": lambda gw: dashboard.setup_payment_method_order(
				team=team, gateway=gw
			),
			"create_topup_order": lambda gw: dashboard.create_topup_order(team=team, amount=10, gateway=gw),
			"hosted add": lambda gw: inspect.unwrap(billing_api.add_payment_method)(gateway=gw),
		}
		for endpoint, call in endpoints.items():
			for gateway in ("Razorpay", "razorpay"):
				with (
					self.subTest(endpoint=endpoint, gateway=gateway),
					self.assertRaises(frappe.ValidationError),
				):
					call(gateway)
		get_adapter.assert_not_called()

		offered = [option["adapter_key"] for option in inspect.unwrap(billing_api.get_payment_gateways)()]
		self.assertEqual(offered, ["Stripe"])
		make_paypal_gateway([("USD", 0)], paypal_settlement_mode="Via Razorpay")
		self.assertEqual(_top_up_gateway("USD", None, "paypal", None), ("Razorpay", True))

	def test_razorpay_cannot_be_the_default_outside_inr(self):
		with self.assertRaises(frappe.ValidationError):
			configure_gateway("Razorpay", [("USD", 1)], is_enabled=1)


class TestPayPalSavesNoPaymentMethod(GatewayCurrencyTestCase):
	"""A saved method is charged later without the customer, which PayPal cannot do."""

	def setUp(self):
		super().setUp()
		self.team = ensure_team("team-usd-paypal")
		complete_billing_profile(self.team, currency="USD")
		frappe.local.pilot_credential = frappe._dict(team=self.team)
		self.get_adapter = self.enterContext(
			patch("central.billing.gateways.registry.get_adapter", MagicMock())
		)
		self.add = inspect.unwrap(billing_api.add_payment_method)

	def _enable(self, stripe_default: int, paypal_default: int):
		configure_gateway("Stripe", [("USD", stripe_default)], is_enabled=1)
		make_paypal_gateway([("USD", paypal_default)])
		frappe.db.set_value(
			"Payment Gateway",
			{"name": ("in", ADAPTERS)},
			"credentials_validated_at",
			frappe.utils.now_datetime(),
		)

	def test_paypal_is_not_offered_and_cannot_be_named(self):
		self._enable(stripe_default=1, paypal_default=0)

		offered = [option["adapter_key"] for option in inspect.unwrap(billing_api.get_payment_gateways)()]
		self.assertEqual(offered, ["Stripe"])
		for start in (
			lambda: self.add(gateway="Paypal"),
			lambda: dashboard.setup_payment_method_order(team=self.team, gateway="Paypal"),
		):
			with self.assertRaisesRegex(frappe.ValidationError, "can't save a payment method"):
				start()
		self.get_adapter.assert_not_called()

	def test_paypal_as_the_currency_default_is_refused_too(self):
		self._enable(stripe_default=0, paypal_default=1)

		with self.assertRaisesRegex(frappe.ValidationError, "can't save a payment method"):
			self.add()
		self.get_adapter.assert_not_called()


class TestRazorpayBecomesTheInrDefault(GatewayCurrencyTestCase):
	"""The patch of ADR 0029, run on the gateway setup production had before it."""

	def test_patch_moves_the_inr_default_and_keeps_the_stripe_inr_row(self):
		from central.patches.v0_0 import make_razorpay_the_inr_default_gateway

		validated = {"is_enabled": 1, "credentials_validated_at": frappe.utils.now_datetime()}
		configure_gateway("Stripe", [("INR", 1), ("USD", 1)], **validated)
		configure_gateway("Razorpay", [("INR", 0), ("USD", 0)], **validated)

		make_razorpay_the_inr_default_gateway.execute()

		# The INR default is Razorpay, so an INR invoice paid by hand opens a Razorpay order.
		self.assertEqual(resolve_gateway_for_currency("INR"), "Razorpay")
		self.assertEqual(resolve_gateway_for_currency("USD"), "Stripe")
		self.assertTrue(frappe.db.exists("Payment Gateway Currency", {"parent": "Stripe", "currency": "INR"}))
