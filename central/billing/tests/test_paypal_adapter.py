# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from contextlib import contextmanager
from unittest.mock import MagicMock, patch

import frappe
import requests

from central.billing.gateways.base import PaymentNotFound
from central.billing.gateways.paypal_adapter import PayPalAdapter
from central.billing.gateways.registry import get_adapter
from central.billing.tests.gateway_contract import GatewayAdapterContract
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase


def make_paypal_gateway(currencies=(("USD", 0),), **values):
	"""The PayPal gateway, configured for test. There is only one (named "Paypal")."""
	from central.billing.tests.utils import configure_gateway

	return configure_gateway(
		"Paypal",
		currencies,
		api_key="pp_client",
		api_secret="pp_secret",
		webhook_secret="WH-ID-1",
		is_enabled=1,
		**values,
	)


class TestPayPalAdapter(GatewayAdapterContract, IntegrationTestCase):
	def make_adapter(self):
		return PayPalAdapter(make_paypal_gateway())

	def webhook_headers(self):
		return {
			"PAYPAL-TRANSMISSION-ID": "t",
			"PAYPAL-TRANSMISSION-SIG": "s",
			"PAYPAL-TRANSMISSION-TIME": "now",
			"PAYPAL-AUTH-ALGO": "SHA256",
			"PAYPAL-CERT-URL": "url",
		}

	@contextmanager
	def signature_valid(self):
		with patch.object(PayPalAdapter, "_verify_webhook", return_value=True):
			yield

	@contextmanager
	def signature_invalid(self):
		with patch.object(PayPalAdapter, "_verify_webhook", return_value=False):
			yield

	def make_refund_inputs(self):
		attempt = frappe._dict(gateway_transaction_id="cap_charged", currency="USD", name="PA-1")
		return attempt, 40.0, "duplicate charge"

	@contextmanager
	def refund_succeeds(self, refund_id="rfnd_ok"):
		with patch.object(
			PayPalAdapter, "_refund_capture", return_value={"id": refund_id, "status": "COMPLETED"}
		):
			yield

	def parse_event_inputs(self):
		payload = {"id": "WH-evt-1", "event_type": "PAYMENT.CAPTURE.COMPLETED", "resource": {"id": "cap_x"}}
		return payload, self.webhook_headers(), "WH-evt-1", "PAYMENT.CAPTURE.COMPLETED"

	def expected_account_currency(self):
		# PayPal's OAuth response carries no settlement currency.
		return None

	@contextmanager
	def stub_credentials_valid(self):
		with patch.object(PayPalAdapter, "_token", return_value="tok"):
			yield

	@contextmanager
	def stub_credentials_invalid(self):
		err = requests.exceptions.HTTPError("401 Unauthorized")
		err.response = MagicMock(status_code=401)
		with patch.object(PayPalAdapter, "_token", side_effect=err):
			yield

	# --- PayPal-specific -----------------------------------------------------

	def test_register_webhook_returns_webhook_id_as_secret(self):
		adapter = self.make_adapter()
		with patch.object(PayPalAdapter, "_create_webhook", return_value={"id": "WH-NEW-1"}):
			result = adapter.register_webhook(
				"https://site/api/method/central.billing.payments.webhooks.paypal"
			)
		# PayPal verifies by webhook id, so it doubles as the stored "secret".
		self.assertEqual(result["endpoint_id"], "WH-NEW-1")
		self.assertEqual(result["secret"], "WH-NEW-1")

	def test_registry_resolves_paypal(self):
		adapter = get_adapter(make_paypal_gateway())
		self.assertIsInstance(adapter, PayPalAdapter)

	def test_the_oauth_token_is_reused(self):
		adapter = self.make_adapter()
		frappe.cache.delete_value(adapter._token_key())
		resp = MagicMock(status_code=200)
		resp.json.return_value = {"access_token": "tok_1", "expires_in": 32400}
		with patch("central.billing.gateways.paypal_adapter.requests.post", return_value=resp) as post:
			self.assertEqual((adapter._token(), adapter._token()), ("tok_1", "tok_1"))
		post.assert_called_once()

	def test_the_token_key_names_the_host_and_client_but_not_the_secret(self):
		key = self.make_adapter()._token_key()
		self.assertIn("api-m.sandbox.paypal.com", key)
		self.assertNotIn("pp_client", key)
		self.assertNotIn("pp_secret", key)

	def test_verify_payment_reads_the_capture_from_paypal(self):
		capture = {
			"id": "cap_1",
			"status": "COMPLETED",
			"amount": {"value": "40.00", "currency_code": "USD"},
			"supplementary_data": {"related_ids": {"order_id": "ord_1"}},
		}
		with patch.object(PayPalAdapter, "_get_capture", return_value=capture):
			payment = self.make_adapter().verify_payment("cap_1")
		self.assertEqual(
			(payment.payment_id, payment.captured, payment.amount, payment.currency, payment.order_id),
			("cap_1", True, 40.0, "USD", "ord_1"),
		)

	def test_a_capture_paypal_does_not_have_is_not_found(self):
		error = requests.exceptions.HTTPError("404 Not Found")
		error.response = MagicMock(status_code=404)
		with patch.object(PayPalAdapter, "_get_capture", side_effect=error):
			with self.assertRaises(PaymentNotFound):
				self.make_adapter().verify_payment("cap_forged")

	def test_a_dispute_is_read_from_paypal(self):
		resolved = {
			"dispute_id": "PP-D-1",
			"disputed_transactions": [{"seller_transaction_id": "cap_1"}],
			"dispute_amount": {"value": "40.00"},
			"status": "RESOLVED",
			"dispute_outcome": {"outcome_code": "RESOLVED_BUYER_FAVOUR"},
		}
		answers = {200: MagicMock(status_code=200, json=lambda: resolved), 404: MagicMock(status_code=404)}
		with patch.object(PayPalAdapter, "_headers", return_value={}):
			with patch("central.billing.gateways.paypal_adapter.requests.get", return_value=answers[200]):
				found = self.make_adapter().get_dispute("PP-D-1")
			with patch("central.billing.gateways.paypal_adapter.requests.get", return_value=answers[404]):
				self.assertIsNone(self.make_adapter().get_dispute("PP-D-forged"))
		self.assertEqual((found["status"], found["payment_id"], found["amount"]), ("lost", "cap_1", 40.0))

	def test_a_401_drops_the_cached_token(self):
		adapter = self.make_adapter()
		frappe.cache.set_value(adapter._token_key(), "tok_old")
		resp = MagicMock(status_code=401)
		resp.raise_for_status.side_effect = requests.exceptions.HTTPError("401 Unauthorized")
		with patch("central.billing.gateways.paypal_adapter.requests.post", return_value=resp):
			with self.assertRaises(requests.exceptions.HTTPError):
				adapter.create_order(40.0, "USD", "TU-1")
		self.assertIsNone(frappe.cache.get_value(adapter._token_key()))

	def test_only_paypal_hosts_receive_the_secret(self):
		from central.billing.gateways.base import GatewayError

		with patch.dict(frappe.local.conf, {"paypal_api_base": "https://attacker.example"}):
			with self.assertRaises(GatewayError):
				self.make_adapter()._base()
		with patch.dict(frappe.local.conf, {"paypal_api_base": "https://api-m.paypal.com"}):
			self.assertEqual(self.make_adapter()._base(), "https://api-m.paypal.com")

	def test_a_capture_event_binds_by_order_not_custom_id(self):
		payload = {
			"event_type": "PAYMENT.CAPTURE.COMPLETED",
			"resource": {
				"id": "cap_1",
				"status": "COMPLETED",
				"custom_id": "set-by-the-browser",
				"amount": {"value": "25.00", "currency_code": "USD"},
				"supplementary_data": {"related_ids": {"order_id": "ORDER-1"}},
			},
		}
		payment = PayPalAdapter.payment_from_event(payload)
		self.assertEqual((payment.order_id, payment.receipt, payment.amount), ("ORDER-1", None, 25.0))

	def test_a_resolved_dispute_in_the_buyers_favour_is_lost(self):
		payload = {
			"event_type": "CUSTOMER.DISPUTE.RESOLVED",
			"resource": {
				"dispute_id": "PP-D-1",
				"disputed_transactions": [{"seller_transaction_id": "cap_1"}],
				"dispute_amount": {"value": "25.00"},
				"dispute_outcome": {"outcome_code": "RESOLVED_BUYER_FAVOUR"},
			},
		}
		dispute = PayPalAdapter.dispute_from_event(payload)
		self.assertEqual(
			(dispute["payment_id"], dispute["status"], dispute["amount"]), ("cap_1", "lost", 25.0)
		)

	def test_a_dispute_the_merchant_accepted_is_lost(self):
		payload = {
			"event_type": "CUSTOMER.DISPUTE.RESOLVED",
			"resource": {
				"dispute_id": "PP-D-2",
				"disputed_transactions": [{"seller_transaction_id": "cap_2"}],
				"dispute_amount": {"value": "25.00"},
				"dispute_outcome": {"outcome_code": "ACCEPTED"},
			},
		}
		self.assertEqual(PayPalAdapter.dispute_from_event(payload)["status"], "lost")

	def test_an_order_is_paid_only_once_captured(self):
		adapter = self.make_adapter()
		captured = {
			"id": "order_7",
			"status": "COMPLETED",
			"purchase_units": [
				{
					"payments": {
						"captures": [
							{
								"id": "cap_7",
								"status": "COMPLETED",
								"amount": {"value": "40.00", "currency_code": "usd"},
							}
						]
					}
				}
			],
		}
		with patch.object(PayPalAdapter, "_get_order", return_value={"id": "order_7", "status": "APPROVED"}):
			self.assertIsNone(adapter.find_order_payment("order_7"))
		with patch.object(PayPalAdapter, "_get_order", return_value=captured):
			payment = adapter.find_order_payment("order_7")
		self.assertEqual(
			(payment.payment_id, payment.amount, payment.currency, payment.order_id),
			("cap_7", 40.0, "USD", "order_7"),
		)
