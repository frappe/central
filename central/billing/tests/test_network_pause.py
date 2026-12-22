# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import inspect
from unittest.mock import patch

import frappe

from central.billing.api import billing_api, dashboard
from central.billing.payments import decline, instruments, mandates, payments, setup_expiry
from central.billing.tests import test_mandates, test_payments
from central.billing.tests.test_gateway_currency import GatewayCurrencyTestCase
from central.billing.tests.utils import complete_billing_profile, configure_gateway, ensure_team

TEAM = "team-network-pause"


def pause(*networks: str) -> list[dict]:
	return [{"network": network, "reason": "incident"} for network in networks]


def card_tiles(currency: str = "INR") -> list[tuple[str, list[str], str]]:
	return [
		(tile["gateway"], tile["networks"], tile["label"])
		for tile in instruments.available(currency, instruments.MANDATE)
		if tile["instrument"] == instruments.CARD
	]


class NetworkPauseTestCase(GatewayCurrencyTestCase):
	"""Razorpay is the INR default. Stripe carries INR too, and is the USD default."""

	def setUp(self):
		super().setUp()
		self.route(razorpay_pauses=[])

	def route(
		self, razorpay_pauses: list[str], stripe_pauses: list[str] | None = None, stripe_inr: bool = True
	):
		configure_gateway(
			"Razorpay",
			[("INR", 1)],
			is_enabled=1,
			supports_mandates=1,
			paused_networks=pause(*razorpay_pauses),
		)
		currencies = [("USD", 1), ("INR", 0)] if stripe_inr else [("USD", 1)]
		configure_gateway("Stripe", currencies, is_enabled=1, paused_networks=pause(*(stripe_pauses or [])))
		frappe.db.set_value(
			"Payment Gateway",
			{"name": ("in", ("Stripe", "Razorpay"))},
			"credentials_validated_at",
			frappe.utils.now_datetime(),
		)


class TestRouting(NetworkPauseTestCase):
	def test_a_paused_network_goes_to_the_next_gateway_that_carries_it(self):
		self.assertEqual(card_tiles(), [("Razorpay", ["visa", "mastercard", "rupay"], "Card")])

		self.route(razorpay_pauses=["Mastercard"])

		self.assertEqual(
			card_tiles(),
			[("Razorpay", ["visa", "rupay"], "Card"), ("Stripe", ["mastercard"], "Mastercard")],
		)
		keys = [tile["key"] for tile in instruments.available("INR", instruments.MANDATE)]
		self.assertEqual(len(keys), len(set(keys)))

	def test_a_network_no_gateway_takes_is_not_offered(self):
		self.route(razorpay_pauses=["Mastercard"], stripe_inr=False)
		self.assertEqual(card_tiles(), [("Razorpay", ["visa", "rupay"], "Card")])
		preview = frappe.get_doc("Payment Gateway", "Razorpay").get_routing_preview()
		self.assertIn({"currency": "INR", "network": "Mastercard", "gateway": None}, preview)
		self.assertIn({"currency": "INR", "network": "UPI", "gateway": "Razorpay"}, preview)

		self.route(razorpay_pauses=["All cards"], stripe_pauses=["All cards"])
		self.assertEqual(card_tiles(), [])

		configure_gateway("Razorpay", [("INR", 1)], is_enabled=0)
		preview = frappe.get_doc("Payment Gateway", "Razorpay").get_routing_preview()
		self.assertIn({"currency": "INR", "network": "RuPay", "gateway": None}, preview)
		self.assertIn({"currency": "INR", "network": "UPI", "gateway": None}, preview)

	def test_a_card_pause_leaves_upi_and_one_time_payments_alone(self):
		self.route(razorpay_pauses=["All cards"])

		self.assertEqual(card_tiles(), [("Stripe", ["visa", "mastercard"], "Card")])
		self.assertEqual(instruments.gateway_for(instruments.UPI_AUTOPAY, "INR"), "Razorpay")
		self.assertEqual(instruments.gateway_for(instruments.CARD, "INR", instruments.RECHARGE), "Razorpay")

		self.route(razorpay_pauses=["UPI"])
		self.assertIsNone(instruments.gateway_for(instruments.UPI_AUTOPAY, "INR"))
		self.assertEqual(card_tiles()[0][0], "Razorpay")

	def test_a_network_is_paused_once_and_only_operators_see_the_routing(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Visa is paused more than once"):
			self.route(razorpay_pauses=["Visa", "Visa"])

		gateway = frappe.get_doc("Payment Gateway", "Razorpay")
		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				gateway.get_routing_preview()
		finally:
			frappe.set_user("Administrator")


class TestSetupStart(NetworkPauseTestCase):
	def setUp(self):
		super().setUp()
		ensure_team(TEAM)
		complete_billing_profile(TEAM, currency="INR")
		frappe.local.pilot_credential = frappe._dict(team=TEAM)
		self.get_adapter = self.enterContext(patch("central.billing.gateways.registry.get_adapter"))

	def test_no_setup_starts_on_a_gateway_that_does_not_take_it_now(self):
		self.route(razorpay_pauses=["All cards", "UPI"])

		starts = {
			"console card": lambda: dashboard.setup_payment_method_order(
				team=TEAM, gateway="Razorpay", method_type="Card", instrument="Card"
			),
			"console UPI": lambda: dashboard.setup_payment_method_order(team=TEAM, gateway="Razorpay"),
			"Pilot": lambda: inspect.unwrap(billing_api.add_payment_method)(gateway="razorpay"),
			"Pilot UPI on Stripe": lambda: inspect.unwrap(billing_api.add_payment_method)(
				method_type="UPI Autopay", gateway="Stripe"
			),
		}
		for path, start in starts.items():
			with self.subTest(path=path), self.assertRaises(frappe.ValidationError):
				start()
		self.get_adapter.assert_not_called()

		offered = [option["adapter_key"] for option in inspect.unwrap(billing_api.get_payment_gateways)()]
		self.assertNotIn("Razorpay", offered)
		self.assertEqual(billing_api._resolve_add_gateway("INR", None).name, "Stripe")

	def test_pilot_offers_stripe_for_inr_only_to_an_in_app_client_while_a_network_routes_to_it(self):
		def listed(**kwargs):
			options = inspect.unwrap(billing_api.get_payment_gateways)(**kwargs)
			return [(option["adapter_key"], option["card_setup"], option["networks"]) for option in options]

		self.assertEqual(listed(in_app_card=True), [("Razorpay", "in_app", ["visa", "mastercard", "rupay"])])

		self.route(razorpay_pauses=["Mastercard"])
		self.assertEqual(listed(), [("Razorpay", "in_app", ["visa", "rupay"])])
		self.assertEqual(
			listed(in_app_card=True),
			[("Razorpay", "in_app", ["visa", "rupay"]), ("Stripe", "in_app", ["mastercard"])],
		)
		with patch.object(payments, "initiate_payment_method_setup") as initiate:
			inspect.unwrap(billing_api.add_payment_method)(gateway="Stripe")
		self.assertEqual(initiate.call_args.args, (TEAM, "Stripe"))

	def test_the_stripe_card_field_opens_only_for_a_network_routed_to_stripe(self):
		with self.assertRaises(frappe.ValidationError):
			dashboard.initiate_card_setup(team=TEAM, gateway="Stripe")

		self.route(razorpay_pauses=["Mastercard"])
		with patch.object(payments, "initiate_payment_method_setup") as initiate:
			dashboard.initiate_card_setup(team=TEAM, gateway="Stripe")
		self.assertEqual(initiate.call_args.args, (TEAM, "Stripe"))


class TestStripeConfirm(test_payments.CardTestBase):
	def tearDown(self):
		test_payments.make_stripe_gateway()

	def test_a_card_of_a_paused_network_is_refused_and_released(self):
		configure_gateway(
			"Stripe", [("USD", 1)], api_key="pk_test_123", is_enabled=1, paused_networks=pause("Mastercard")
		)
		card = test_payments.saved_card(brand="Mastercard")
		with test_payments.stub_adapter(card=card) as adapter:
			setup = payments.initiate_payment_method_setup(test_payments.TEAM, test_payments.GATEWAY)
			method = payments.confirm_payment_method(setup["payment_method"])

		adapter.validate_payment_method.assert_not_called()
		self.assertEqual((method.status, method.failure_code), ("Failed", decline.NETWORK_PAUSED))
		self.assertTrue(
			method.get_confirmation()["message"].startswith("This card can't be saved for auto-pay")
		)
		self.assertFalse(decline.is_bank_refusal(decline.NETWORK_PAUSED))
		self.assertTrue(setup_expiry.is_released_setup(method))
		with patch("frappe.enqueue"):
			self.assertIn(method.name, setup_expiry.retry_unfinished_releases()["retried"])


class TestRazorpayConfirm(test_mandates.MandateTestBase):
	def tearDown(self):
		test_mandates.make_gateway()

	def confirm(self, setup, network: str | None, token_state=None, token: str = "token_live"):
		payment = {
			"id": "pay_mandate",
			"order_id": "order_mandate",
			"status": "captured",
			"token_id": token,
			"customer_id": "cust_x",
			"card": {"network": network} if network else None,
		}
		with test_mandates.stub_adapter(payment=payment) as adapter:
			if token_state:
				adapter.get_token_state.return_value = token_state
			result = setup(test_mandates.TEAM, test_mandates.GATEWAY, customer_id="cust_x")
			method = mandates.confirm_mandate(result["payment_method"], test_mandates.CALLBACK)
		return method, adapter

	def test_a_card_of_a_paused_network_is_refused_and_released(self):
		configure_gateway("Razorpay", [("INR", 1)], is_enabled=1, paused_networks=pause("Mastercard"))
		with patch.object(mandates.mandate_refunds, "queue_authorisation_refund") as refund:
			method, adapter = self.confirm(mandates.setup_card, "MasterCard")

		self.assertEqual((method.status, method.failure_code), ("Failed", decline.NETWORK_PAUSED))
		self.assertEqual(method.card_network, "Mastercard")
		adapter.get_token_state.assert_not_called()
		# The release refunds the ₹1, so the refund is not queued a second time.
		refund.assert_not_called()
		self.assertTrue(setup_expiry.is_released_setup(method))

		# A second refused setup of the same card gets the same token. Neither keeps it alive.
		second, _adapter = self.confirm(mandates.setup_card, "MasterCard")
		self.assertEqual(second.gateway_method_id, method.gateway_method_id)
		self.assertFalse(setup_expiry._is_held_by_another_method(method, method.gateway_method_id))

	def test_a_setup_that_waited_for_its_bank_is_refused_after_a_pause(self):
		waiting = test_mandates.TokenState(test_mandates.MandateState.WAITING)
		method, _adapter = self.confirm(mandates.setup_card, "Visa", token_state=waiting)
		self.assertEqual((method.status, method.card_network), ("Pending Validation", "Visa"))

		configure_gateway("Razorpay", [("INR", 1)], is_enabled=1, paused_networks=pause("Visa"))
		method = mandates.activate_confirmed_mandate(method, "Administrator", confirmed_limit=None)
		self.assertEqual((method.status, method.failure_code), ("Failed", decline.NETWORK_PAUSED))

	def test_a_card_pause_spares_upi_and_a_upi_pause_refuses_only_upi(self):
		configure_gateway("Razorpay", [("INR", 1)], is_enabled=1, paused_networks=pause("All cards"))
		method, _adapter = self.confirm(mandates.setup_mandate, None)
		self.assertEqual(method.status, "Active")

		configure_gateway("Razorpay", [("INR", 1)], is_enabled=1, paused_networks=pause("UPI"))
		method, _adapter = self.confirm(mandates.setup_card, "Visa", token="token_card")
		self.assertEqual(method.status, "Active")

		method, _adapter = self.confirm(mandates.setup_mandate, None, token="token_upi_paused")
		self.assertEqual((method.status, method.failure_code), ("Failed", decline.NETWORK_PAUSED))
		self.assertTrue(
			method.get_confirmation()["message"].startswith("This UPI ID can't be saved for auto-pay")
		)
