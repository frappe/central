# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import json

import frappe

from central.billing.gateways.base import MandateState, TokenState
from central.billing.gateways.razorpay_adapter import RazorpayAdapter
from central.billing.gateways.razorpay_setup import token_state
from central.billing.payments import mandate_refunds, mandate_status, setup_expiry, webhooks
from central.billing.payments.decline import TOKEN_REFUSED, method_failure_message
from central.billing.tests.test_setup_expiry import (
	NOW,
	TEAM,
	RazorpaySetupBase,
	hours_before_now,
	setup_payment,
)
from central.billing.tests.utils import answer_payment_reads_from_events, complete_billing_profile


class TestRazorpayTokenStatus(RazorpaySetupBase):
	"""Razorpay charges a recurring token only after the bank confirms it."""

	def setUp(self):
		super().setUp()
		answer_payment_reads_from_events(self.adapter, RazorpayAdapter)
		# A retired mandate asks the team to act on its billing profile.
		complete_billing_profile(TEAM)
		self.set_collection_mode("Auto Charge")

	def set_collection_mode(self, mode: str):
		frappe.db.set_value("Billing Profile", TEAM, "collection_mode", mode)

	def collection_mode(self) -> str:
		return frappe.db.get_value("Billing Profile", TEAM, "collection_mode")

	def deliver(self, event_type: str, entity_kind: str, entity: dict) -> dict:
		event = frappe.get_doc(
			{
				"doctype": "Webhook Event",
				"gateway": "Razorpay",
				"gateway_event_id": f"evt_token_{frappe.generate_hash(length=8)}",
				"event_type": event_type,
				"raw_payload": json.dumps(
					{"event": event_type, "payload": {entity_kind: {"entity": entity}}}
				),
				"status": "Received",
			}
		).insert(ignore_permissions=True)
		return webhooks.handle_webhook_event(event.name)

	def deliver_token(self, status: str, token: str = "token_setup") -> dict:
		"""A token event, with the gateway reporting the token at the same status."""
		entity = {"id": token, "recurring_details": {"status": status, "failure_reason": None}}
		self.adapter.get_token_state.side_effect = None
		self.adapter.get_token_state.return_value = token_state(entity)
		return self.deliver(f"token.{status}", "token", entity)

	def make_active_mandate(self, token: str = "token_setup") -> str:
		return self.make_mandate_setup(
			status="Active",
			gateway_method_id=token,
			validated_at=hours_before_now(2),
			started=hours_before_now(3),
		)

	def wait_for_the_bank(self, started) -> str:
		"""A setup whose ₹1 was captured and then refunded by the hourly job, while its token
		still waits for the bank."""
		self.adapter.get_token_state.return_value = TokenState(MandateState.WAITING)
		setup = self.make_mandate_setup(started=started)
		self.deliver("payment.captured", "payment", setup_payment())

		mandate_refunds.refund_owed_authorisation(setup)
		self.adapter.get_payment.return_value = setup_payment(status="refunded", amount_refunded=100)
		self.assertEqual(self.status(setup), "Pending Validation")
		self.assertEqual(frappe.db.get_value("Payment Method", setup, "gateway_method_id"), "token_setup")
		return setup

	def assert_activated_once_refunded(self, setup: str):
		self.assertEqual(self.status(setup), "Active")
		self.assertTrue(frappe.db.get_value("Payment Method", setup, "validated_at"))
		self.assertEqual(self.refunds, ["pay_setup"])

	def test_a_setup_waits_for_the_bank_and_activates_on_its_confirmation(self):
		setup = self.wait_for_the_bank(started=hours_before_now(1))

		self.adapter.get_token_state.return_value = TokenState(MandateState.CHARGEABLE)
		out = self.deliver_token("confirmed")

		self.assertEqual(out["result"], "mandate_confirmed")
		self.assert_activated_once_refunded(setup)

	def test_the_daily_check_activates_a_setup_whose_confirmation_was_missed(self):
		setup = self.wait_for_the_bank(started=hours_before_now(1))
		self.adapter.get_token_state.side_effect = lambda customer, token: (
			TokenState(MandateState.CHARGEABLE)
			if token == "token_setup"
			else TokenState(MandateState.WAITING)
		)

		mandate_status.recheck_mandate_tokens()

		self.assert_activated_once_refunded(setup)

	def test_the_setup_expiry_job_activates_a_waiting_setup_from_its_token(self):
		setup = self.wait_for_the_bank(started=hours_before_now(25))
		self.adapter.get_token_state.return_value = TokenState(MandateState.CHARGEABLE)

		setup_expiry.expire_unfinished_setups(now=NOW)

		self.assert_activated_once_refunded(setup)
		self.adapter.read_finished_setup.assert_not_called()

	def test_a_token_the_bank_rejects_fails_the_setup(self):
		self.adapter.get_token_state.return_value = TokenState(MandateState.REFUSED, "Rejected by bank")
		setup = self.make_mandate_setup(started=hours_before_now(1))

		self.deliver("payment.captured", "payment", setup_payment())

		method = frappe.get_doc("Payment Method", setup)
		self.assertEqual(method.status, "Failed")
		self.assertEqual(method.failure_code, TOKEN_REFUSED)

	def test_a_token_event_follows_the_gateway_not_the_event_body(self):
		active = self.make_active_mandate()
		self.adapter.get_token_state.return_value = TokenState(MandateState.CHARGEABLE)

		self.deliver(
			"token.cancelled", "token", {"id": "token_setup", "recurring_details": {"status": "cancelled"}}
		)

		self.assertEqual(self.status(active), "Active")
		self.adapter.get_token_state.assert_called_with("cust_setup", "token_setup")

	def test_a_mandate_event_from_another_gateway_matches_nothing(self):
		from central.billing.tests.test_stripe_adapter import make_stripe_gateway

		active = self.make_active_mandate()
		event = frappe.get_doc(
			{
				"doctype": "Webhook Event",
				"gateway": make_stripe_gateway().name,
				"gateway_event_id": f"evt_{frappe.generate_hash(length=8)}",
				"event_type": "mandate.updated",
				"raw_payload": json.dumps({"data": {"object": {"id": "token_setup", "status": "inactive"}}}),
				"status": "Received",
			}
		).insert(ignore_permissions=True)

		self.assertEqual(webhooks.handle_webhook_event(event.name)["reason"], "no_method_for_mandate")
		self.assertEqual(self.status(active), "Active")

	def test_a_paused_token_pauses_the_method_until_it_is_confirmed_again(self):
		active = self.make_active_mandate()

		self.assertEqual(self.deliver_token("paused")["result"], "mandate_paused")
		self.assertEqual(self.status(active), "Paused")

		self.assertEqual(self.deliver_token("confirmed")["result"], "mandate_resumed")
		self.assertEqual(self.status(active), "Active")

	def test_a_cancelled_or_rejected_token_on_the_last_active_method_asks_the_team_to_act(self):
		for status, expected in (("cancelled", "Cancelled"), ("rejected", "Failed")):
			self.set_collection_mode("Auto Charge")
			active = self.make_active_mandate(token=f"token_{status}")

			self.assertEqual(self.deliver_token(status, token=f"token_{status}")["result"], "mandate_revoked")
			self.assertEqual(self.status(active), expected)
			self.assertTrue(frappe.db.get_value("Payment Method", active, "reauth_required"))
			self.assertEqual(self.collection_mode(), "Action Required")
		self.assertEqual(frappe.db.get_value("Payment Method", active, "failure_code"), TOKEN_REFUSED)

	def test_a_team_with_another_active_method_keeps_paying_automatically(self):
		self.make_active_mandate(token="token_other")
		active = self.make_active_mandate()

		self.deliver_token("cancelled")

		self.assertEqual(self.status(active), "Cancelled")
		self.assertEqual(self.collection_mode(), "Auto Charge")

	def test_a_late_rejection_fails_a_waiting_setup_with_the_bank_reason(self):
		setup = self.wait_for_the_bank(started=hours_before_now(1))

		self.deliver_token("rejected")

		method = frappe.get_doc("Payment Method", setup)
		self.assertEqual(method.status, "Failed")
		self.assertEqual(method.failure_code, TOKEN_REFUSED)
		self.assertFalse(method.reauth_required)
		self.assertEqual(method.get_confirmation()["message"], method_failure_message(TOKEN_REFUSED))
		self.assertEqual(self.collection_mode(), "Auto Charge")

	def test_a_token_event_reaches_the_live_method_and_not_a_closed_one_on_the_same_token(self):
		# A setup cancelled on restart keeps its token for the new method. It is older, so a
		# lookup that ignores status finds it first.
		closed = self.make_mandate_setup(
			status="Cancelled", gateway_method_id="token_setup", started=hours_before_now(30)
		)
		active = self.make_active_mandate()

		self.assertEqual(self.deliver_token("rejected")["result"], "mandate_revoked")
		self.assertEqual(self.status(active), "Failed")
		self.assertEqual(self.status(closed), "Cancelled")

	def test_the_daily_check_retires_a_token_revoked_without_a_webhook(self):
		active = self.make_active_mandate()
		# Every other token on the site answers with no status, so the job changes nothing else.
		self.adapter.get_token_state.side_effect = lambda customer, token: (
			TokenState(MandateState.REVOKED) if token == "token_setup" else TokenState(MandateState.WAITING)
		)

		mandate_status.recheck_mandate_tokens()

		self.assertEqual(self.status(active), "Cancelled")
		self.adapter.get_token_state.assert_any_call("cust_setup", "token_setup")
