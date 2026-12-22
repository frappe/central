# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import inspect
from unittest.mock import patch

import frappe

from central.billing.api import billing_api, dashboard
from central.billing.payments import decline, instruments, mandates, setup_expiry
from central.billing.tests import test_mandates
from central.billing.tests.test_gateway_currency import GatewayCurrencyTestCase
from central.billing.tests.test_network_pause import card_tiles, pause
from central.billing.tests.utils import complete_billing_profile, configure_gateway, ensure_team

TEAM = "team-usd-razorpay-card"


class RazorpayUsdCardTestCase(GatewayCurrencyTestCase):
	"""Stripe is the USD default. Razorpay keeps a USD row, as it does to settle PayPal."""

	def setUp(self):
		super().setUp()
		ensure_team(TEAM)
		complete_billing_profile(TEAM, currency="USD")
		for name in frappe.get_all("Payment Method", filters={"team": TEAM}, pluck="name"):
			frappe.delete_doc("Payment Method", name, force=True)
		frappe.db.delete("Gateway Customer", {"team": TEAM})
		self.route(stripe_pauses=[])

	def route(self, stripe_pauses: list[str]):
		configure_gateway(
			"Razorpay",
			[("INR", 1), ("USD", 0)],
			api_key="rzp_test_key",
			is_enabled=1,
			supports_mandates=1,
		)
		configure_gateway("Stripe", [("USD", 1)], is_enabled=1, paused_networks=pause(*stripe_pauses))
		frappe.db.set_value(
			"Payment Gateway",
			{"name": ("in", ("Stripe", "Razorpay"))},
			"credentials_validated_at",
			frappe.utils.now_datetime(),
		)


class TestRouting(RazorpayUsdCardTestCase):
	def test_razorpay_takes_a_usd_card_only_for_a_network_stripe_has_paused(self):
		self.assertEqual(card_tiles("USD"), [("Stripe", ["visa", "mastercard"], "Card")])

		self.route(stripe_pauses=["Visa"])
		self.assertEqual(
			card_tiles("USD"), [("Stripe", ["mastercard"], "Card"), ("Razorpay", ["visa"], "Visa")]
		)

		self.route(stripe_pauses=["All cards"])
		self.assertEqual(card_tiles("USD"), [("Razorpay", ["visa", "mastercard"], "Card")])
		# Razorpay never becomes a USD rail for top-ups or UPI.
		self.assertEqual(instruments.gateway_for(instruments.CARD, "USD", instruments.RECHARGE), "Stripe")
		self.assertIsNone(instruments.gateway_for(instruments.UPI_AUTOPAY, "USD"))

		configure_gateway("Stripe", [("USD", 1)], is_enabled=0)
		self.assertEqual(card_tiles("USD"), [("Razorpay", ["visa", "mastercard"], "Card")])


class TestSetupAndConfirm(RazorpayUsdCardTestCase):
	def setup_card(self):
		with test_mandates.stub_adapter() as adapter:
			result = dashboard.setup_payment_method_order(
				team=TEAM, gateway="razorpay", method_type="Card", instrument="Card"
			)
		return result, adapter

	def test_a_usd_card_is_saved_on_razorpay_only_while_stripe_has_paused_it(self):
		with self.assertRaises(frappe.ValidationError):
			self.setup_card()
		# A card routed to Stripe is added in the card form, never through Razorpay Checkout.
		with (
			test_mandates.stub_adapter() as adapter,
			self.assertRaisesRegex(frappe.ValidationError, "card form"),
		):
			dashboard.setup_payment_method_order(team=TEAM, method_type="Card", instrument="Card")
		adapter.setup_payment_method.assert_not_called()

		self.route(stripe_pauses=["All cards"])
		result, adapter = self.setup_card()

		order = adapter.setup_payment_method.call_args.args[1]
		self.assertEqual((order["currency"], order["max_amount"]), ("USD", 10000))
		stored = frappe.db.get_value(
			"Payment Method", result["payment_method"], ["mandate_currency", "mandate_max_amount"]
		)
		self.assertEqual(stored, ("USD", 10000))
		with self.assertRaises(frappe.ValidationError):
			dashboard.create_topup_order(team=TEAM, amount=10, gateway="Razorpay")

	def test_an_international_card_is_saved_and_an_india_issued_card_is_refused(self):
		self.route(stripe_pauses=["All cards"])
		for international, status in ((True, "Active"), (False, "Failed")):
			with self.subTest(international=international):
				result, _adapter = self.setup_card()
				payment = {
					"id": f"pay_usd_{international}",
					"order_id": result["order_id"],
					"status": "captured",
					"amount": 100,
					"currency": "USD",
					"international": international,
					"token_id": f"token_usd_{international}",
					"customer_id": frappe.db.get_value(
						"Payment Method", result["payment_method"], "gateway_customer_id"
					),
					"card": {"network": "Visa", "last4": "1881"},
				}
				callback = {**test_mandates.CALLBACK, "razorpay_order_id": result["order_id"]}
				with test_mandates.stub_adapter(payment=payment):
					method = mandates.confirm_mandate(result["payment_method"], callback)

				self.assertEqual(method.status, status)
				self.assertTrue(mandates.is_proven_setup_payment(method, payment))
				self.assertFalse(mandates.is_proven_setup_payment(method, {**payment, "currency": "INR"}))
				if not international:
					self.assertEqual(method.failure_code, decline.CARD_COUNTRY_REFUSED)
					self.assertTrue(setup_expiry.is_released_setup(method))

	def test_pilot_offers_razorpay_for_a_usd_card_only(self):
		self.route(stripe_pauses=["All cards"])
		self.enterContext(
			patch.object(frappe.local, "pilot_credential", frappe._dict(team=TEAM), create=True)
		)
		offered = [option["adapter_key"] for option in inspect.unwrap(billing_api.get_payment_gateways)()]
		self.assertEqual(offered, ["Razorpay"])

		add_payment_method = inspect.unwrap(billing_api.add_payment_method)
		with test_mandates.stub_adapter() as adapter:
			add_payment_method(gateway="Razorpay")
			with self.assertRaises(frappe.ValidationError):
				add_payment_method(method_type="UPI Autopay", gateway="Razorpay")

		order = adapter.setup_payment_method.call_args.args[1]
		self.assertEqual((order["currency"], order["max_amount"]), ("USD", 10000))
		adapter.setup_payment_method.assert_called_once()


class TestNotOtherCurrencies(RazorpayUsdCardTestCase):
	def test_a_card_in_a_currency_razorpay_cannot_save_is_refused_before_the_gateway(self):
		complete_billing_profile(TEAM, currency="EUR")
		with test_mandates.stub_adapter() as adapter, self.assertRaises(frappe.ValidationError):
			mandates.setup_card(TEAM, "Razorpay", customer_id="cust_x")
		adapter.setup_payment_method.assert_not_called()
