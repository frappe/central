# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import MagicMock, patch

import frappe

from central.billing.gateways.base import GatewayError
from central.billing.payments import method_replacement
from central.billing.states import transition
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase
from central.billing.tests.utils import complete_billing_profile, ensure_team

TEAM = "team-replace-stripe-inr"


class TestStripeInrCardReplacement(IntegrationTestCase):
	"""An INR team's Stripe card is retired once the team has an Active Razorpay method (ADR 0029)."""

	def setUp(self):
		from central.billing.tests.test_razorpay_adapter import make_razorpay_gateway
		from central.billing.tests.test_stripe_adapter import make_stripe_gateway

		ensure_team(TEAM)
		complete_billing_profile(TEAM)
		make_stripe_gateway([("INR", 0), ("USD", 1)])
		make_razorpay_gateway([("INR", 1)])
		for doctype in ("Payment Attempt", "Invoice", "Payment Method"):
			frappe.db.delete(doctype, {"team": TEAM})
		self.stripe = self._method("Stripe", "Active", "pm_old", priority=0)
		self.adapter = MagicMock()

	def _method(self, gateway, status, method_id, priority=1):
		return (
			frappe.get_doc(
				{
					"doctype": "Payment Method",
					"team": TEAM,
					"gateway": gateway,
					"method_type": "Card",
					"status": status,
					"gateway_method_id": method_id,
					"gateway_customer_id": "cus",
					"priority": priority,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _activate_razorpay(self):
		name = self._method("Razorpay", "Pending Validation", "token_new")
		method = frappe.get_doc("Payment Method", name)
		transition(method, "Active")
		with patch("frappe.enqueue") as enqueue:
			method.save(ignore_permissions=True)
		return name, enqueue

	def _replace(self):
		with patch("central.billing.gateways.registry.get_adapter", return_value=self.adapter):
			return method_replacement.replace_stripe_methods(TEAM)

	def test_a_razorpay_method_retires_the_stripe_card_and_becomes_primary(self):
		from central.billing.api.dashboard import methods

		self.assertEqual([row["needs_replacing"] for row in methods.list_payment_methods(TEAM)], [True])
		razorpay, enqueue = self._activate_razorpay()
		[queued] = [
			c
			for c in enqueue.call_args_list
			if c.args[0].endswith("method_replacement.replace_stripe_methods")
		]
		self.assertEqual(queued.kwargs["team"], TEAM)
		self.assertTrue(queued.kwargs["enqueue_after_commit"])

		self.assertEqual(self._replace(), [self.stripe])
		self.adapter.remove_saved_method.assert_called_once_with("pm_old", customer_reference="cus")
		self.assertEqual(
			frappe.db.get_value("Payment Method", self.stripe, ["status", "is_default"]), ("Cancelled", 0)
		)
		self.assertEqual(frappe.db.get_value("Payment Method", razorpay, "is_default"), 1)
		listed = methods.list_payment_methods(TEAM)
		self.assertEqual([(row["name"], row["needs_replacing"]) for row in listed], [(razorpay, False)])

	def _refuse_detach(self):
		self._activate_razorpay()
		self.adapter.remove_saved_method.side_effect = GatewayError("mandate still active")
		with patch("frappe.log_error") as log_error:
			self.assertEqual(self._replace(), [])
		return log_error

	def test_a_refused_detach_keeps_the_stripe_card_active_with_the_error(self):
		log_error = self._refuse_detach()
		self.assertEqual(frappe.db.get_value("Payment Method", self.stripe, "status"), "Active")
		self.assertEqual(log_error.call_args.kwargs["reference_name"], self.stripe)

	def test_the_daily_sweep_retires_a_card_stripe_refused_before(self):
		self._refuse_detach()
		self.adapter.remove_saved_method.side_effect = None

		with patch("central.billing.gateways.registry.get_adapter", return_value=self.adapter):
			method_replacement.run_replacement_sweep()
		self.assertEqual(
			frappe.db.get_value("Payment Method", self.stripe, ["status", "is_default"]), ("Cancelled", 0)
		)

	def test_only_an_inr_team_with_an_active_or_paused_stripe_card_is_queued(self):
		for currency, stripe_status, is_queued in (("USD", "Active", False), ("INR", "Paused", True)):
			with self.subTest(currency=currency, stripe_status=stripe_status):
				frappe.db.set_value("Billing Profile", TEAM, "currency", currency)
				frappe.db.set_value("Payment Method", self.stripe, "status", stripe_status)
				frappe.db.delete("Payment Method", {"team": TEAM, "gateway": "Razorpay"})

				_, enqueue = self._activate_razorpay()
				queued = [c for c in enqueue.call_args_list if c.args[0].endswith("replace_stripe_methods")]
				self.assertEqual(bool(queued), is_queued)
				if is_queued:
					self.assertEqual(self._replace(), [self.stripe])

	def test_a_card_with_a_charge_under_way_is_left_for_the_sweep(self):
		self._activate_razorpay()
		invoice = frappe.get_doc(
			{
				"doctype": "Invoice",
				"team": TEAM,
				"invoice_type": "Billable",
				"status": "Outstanding",
				"due_date": "2026-12-31",
				"period_start": "2026-11-01",
				"period_end": "2026-11-30",
				"currency": "INR",
				"subtotal": 500,
				"total": 500,
				"expected_collection": 500,
				"items": [{"resource_type": "bundle", "plan": "p", "rate": 500, "days": 30, "amount": 500}],
			}
		).insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Payment Attempt",
				"invoice": invoice.name,
				"team": TEAM,
				"payment_method": self.stripe,
				"gateway": "Stripe",
				"amount": 500,
				"currency": "INR",
				# Captured but not settled yet: still in flight.
				"status": "Captured",
				"initiated_at": frappe.utils.now_datetime(),
			}
		).insert(ignore_permissions=True)

		self.assertEqual(self._replace(), [])
		self.adapter.remove_saved_method.assert_not_called()
		self.assertEqual(frappe.db.get_value("Payment Method", self.stripe, "status"), "Active")
