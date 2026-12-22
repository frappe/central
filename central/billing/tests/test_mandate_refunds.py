# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The ₹1 that registers a mandate goes back, even when the gateway refuses or a webhook is missed."""

from unittest.mock import MagicMock, patch

import frappe

from central.billing.gateways.base import MandateState, TokenState
from central.billing.payments import mandate_refunds, mandates
from central.billing.tests.test_mandates import CALLBACK, GATEWAY, TEAM, MandateTestBase, stub_adapter

CAPTURED_SETUP_PAYMENT = {
	"id": "pay_mandate",
	"order_id": "order_mandate",
	"status": "captured",
	"token_id": "token_live",
	"customer_id": "cust_x",
	"amount": 100,
	"amount_refunded": 0,
}


class TestAuthorisationRefund(MandateTestBase):
	"""The authorisation payment registers the mandate and pays no bill, so it goes back."""

	def _confirm(self):
		"""Confirm the mandate, and return it with the refund jobs it queued. The welcome
		credit it earns queues its own job, which is not a refund."""
		result = mandates.setup_mandate(TEAM, GATEWAY, customer_id="cust_x")
		with patch("frappe.enqueue") as enqueue:
			method = mandates.confirm_mandate(result["payment_method"], CALLBACK)
		refunds = [c for c in enqueue.call_args_list if c.args[0].endswith("refund_owed_authorisation")]
		return method, refunds

	def test_a_confirmed_mandate_records_and_queues_the_refund_of_its_authorisation(self):
		with stub_adapter(payment=CAPTURED_SETUP_PAYMENT):
			method, refunds = self._confirm()

		self.assertEqual(method.authorisation_payment_id, "pay_mandate")
		self.assertEqual(len(refunds), 1)
		self.assertEqual(
			refunds[0].kwargs,
			{
				"payment_method": method.name,
				"job_id": "mandate-authorisation-refund::pay_mandate",
				"deduplicate": True,
				"enqueue_after_commit": True,
			},
		)

	def test_a_refused_token_still_queues_the_refund_of_its_authorisation(self):
		with stub_adapter(payment=CAPTURED_SETUP_PAYMENT) as adapter:
			adapter.get_token_state.return_value = TokenState(MandateState.REFUSED, "Failed to tokenise")
			method, refunds = self._confirm()

		self.assertEqual(method.status, "Failed")
		self.assertEqual(method.authorisation_payment_id, "pay_mandate")
		self.assertEqual(len(refunds), 1)

	def test_an_uncaptured_payment_is_left_to_the_hourly_job(self):
		with stub_adapter(payment={**CAPTURED_SETUP_PAYMENT, "status": "authorized"}) as adapter:
			method, refunds = self._confirm()
			self.assertEqual(refunds, [])
			mandate_refunds.refund_owed_authorisations()  # still authorized: nothing to refund yet
			adapter.refund.assert_not_called()

			adapter.get_payment.return_value = CAPTURED_SETUP_PAYMENT
			adapter.refund.return_value = MagicMock(success=True)
			mandate_refunds.refund_owed_authorisations()

		refunded, amount = adapter.refund.call_args.args
		self.assertEqual((refunded.gateway_transaction_id, amount), ("pay_mandate", 1.0))
		self.assertEqual(
			adapter.refund.call_args.kwargs["idempotency_key"], "mandate-authorisation-pay_mandate"
		)
		self.assertTrue(frappe.db.get_value("Payment Method", method.name, "authorisation_refunded_at"))

	def test_a_payment_refunded_by_hand_is_not_refunded_again(self):
		with stub_adapter(payment=CAPTURED_SETUP_PAYMENT) as adapter:
			method, _refunds = self._confirm()
			adapter.get_payment.return_value = {
				**CAPTURED_SETUP_PAYMENT,
				"status": "refunded",
				"amount_refunded": 100,
			}
			mandate_refunds.refund_owed_authorisation(method.name)

		adapter.refund.assert_not_called()
		self.assertTrue(frappe.db.get_value("Payment Method", method.name, "authorisation_refunded_at"))

	def test_a_refused_refund_is_recorded_alerted_once_and_retried(self):
		with (
			stub_adapter(payment=CAPTURED_SETUP_PAYMENT) as adapter,
			patch("central.billing.platform.alerts.notify_operators") as notify,
		):
			method, _refunds = self._confirm()
			adapter.refund.side_effect = Exception("Access is forbidden")
			mandate_refunds.refund_owed_authorisation(method.name)
			mandate_refunds.refund_owed_authorisation(method.name)

			adapter.refund.side_effect = None
			adapter.refund.return_value = MagicMock(success=True)
			mandate_refunds.refund_owed_authorisations()

		notify.assert_called_once()
		comments = frappe.get_all(
			"Comment",
			{"reference_doctype": "Payment Method", "reference_name": method.name, "comment_type": "Comment"},
			pluck="content",
		)
		self.assertEqual(len([c for c in comments if "Access is forbidden" in c]), 1)
		refunded_at, error = frappe.db.get_value(
			"Payment Method", method.name, ["authorisation_refunded_at", "authorisation_refund_error"]
		)
		self.assertTrue(refunded_at)
		self.assertIsNone(error)

	def test_the_patch_recovers_the_payment_of_a_refused_refund(self):
		from central.patches.v0_0.record_unrefunded_mandate_authorisations import execute

		with stub_adapter(payment={**CAPTURED_SETUP_PAYMENT, "status": "authorized"}):
			method, _refunds = self._confirm()
		frappe.db.set_value("Payment Method", method.name, "authorisation_payment_id", None)
		method.add_comment(
			"Comment", "Authorisation payment pay_refused (1.0 INR) was not refunded: Access is forbidden"
		)

		execute()

		self.assertEqual(
			frappe.db.get_value("Payment Method", method.name, "authorisation_payment_id"), "pay_refused"
		)

	def test_a_new_refund_error_adds_a_comment_with_the_full_error(self):
		with (
			stub_adapter(payment=CAPTURED_SETUP_PAYMENT) as adapter,
			patch("central.billing.platform.alerts.notify_operators") as notify,
		):
			method, _refunds = self._confirm()
			adapter.refund.side_effect = ValueError("Access is forbidden")
			mandate_refunds.refund_owed_authorisation(method.name)
			adapter.refund.side_effect = ValueError("The payment has been fully refunded already")
			mandate_refunds.refund_owed_authorisation(method.name)

		notify.assert_called_once()
		comments = frappe.get_all(
			"Comment",
			{"reference_doctype": "Payment Method", "reference_name": method.name, "comment_type": "Comment"},
			pluck="content",
		)
		self.assertEqual(len([c for c in comments if "ValueError: Access is forbidden" in c]), 1)
		self.assertEqual(len([c for c in comments if "fully refunded already" in c]), 1)
		self.assertEqual(
			frappe.db.get_value("Payment Method", method.name, "authorisation_refund_error"),
			"ValueError: The payment has been fully refunded already",
		)
