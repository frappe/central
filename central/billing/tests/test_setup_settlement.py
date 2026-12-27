# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""A UPI setup ends as soon as its checkout cannot finish, and says why it is pending."""

import frappe

from central.billing.api.dashboard import methods
from central.billing.doctype.payment_method.payment_method import WAITING_FOR_BANK
from central.billing.payments import mandates, payments, setup_expiry, setup_lockout
from central.billing.tests.test_mandates import TEAM as MANDATE_TEAM
from central.billing.tests.test_mandates import MandateTestBase, stub_adapter
from central.billing.tests.test_setup_expiry import NOW, RazorpaySetupBase, setup_payment
from central.billing.tests.utils import make_billing_team, make_user

CANCELLED = {
	"failure_code": "BAD_REQUEST_ERROR",
	"decline_code": "payment_cancelled",
	"failure_reason": "Payment was unsuccessful as you could not complete it in time.",
	"raw": {"id": "pay_cancelled", "error_source": "customer", "error_step": "payment_authentication"},
}
REFUSED = {"failure_code": "card_declined", "decline_code": "do_not_honor"}


class TestClosedCheckout(RazorpaySetupBase):
	def setUp(self):
		super().setUp()
		self.adapter.read_finished_setup.return_value = {}

	def close(self, name: str):
		return mandates.settle_closed_checkout(name)

	def test_a_closed_checkout_after_a_failed_try_fails_the_setup(self):
		setup = self.make_mandate_setup(started=NOW)
		payments.record_setup_failure(setup, CANCELLED)
		self.adapter.read_finished_setup.return_value = {"failure": CANCELLED}

		method = self.close(setup)

		self.assertEqual(method.status, "Failed")
		self.assertEqual(method.failed_attempts, 1)
		self.assertIsNone(method.pending_reason)
		self.assertEqual(frappe.parse_json(method.gateway_response)["error_source"], "customer")
		self.assertTrue(frappe.db.exists("Billing Event", {"subject": setup, "reason": "checkout closed"}))

	def test_a_closed_checkout_with_no_try_expires_the_setup_without_a_notice(self):
		setup = self.make_mandate_setup(started=NOW)

		self.assertEqual(self.close(setup).status, "Expired")
		self.assertEqual(self.notices(), [])

	def test_a_closed_checkout_razorpay_shows_approved_activates_the_mandate(self):
		setup = self.make_mandate_setup(started=NOW)
		self.adapter.read_finished_setup.return_value = {
			"payment_method": "token_setup",
			"customer": "cust_setup",
			"payment": setup_payment(),
		}

		self.assertEqual(self.close(setup).status, "Active")

	def test_a_failure_whose_webhooks_came_out_of_order_is_recorded_once(self):
		setup = self.make_mandate_setup(started=NOW)
		newer = {**CANCELLED, "raw": {**CANCELLED["raw"], "id": "pay_newer"}}
		payments.record_setup_failure(setup, newer)
		payments.record_setup_failure(setup, CANCELLED)
		self.adapter.read_finished_setup.return_value = {"failure": newer}

		method = self.close(setup)

		self.assertEqual(method.failed_attempts, 2)
		self.assertEqual(
			frappe.db.count("Billing Event", {"subject": setup, "event_type": "Payment Method Setup Failed"}),
			2,
		)

	def test_a_failure_whose_webhook_never_came_is_recorded_from_the_read(self):
		setup = self.make_mandate_setup(started=NOW)
		self.adapter.read_finished_setup.return_value = {"failure": CANCELLED}

		method = self.close(setup)

		self.assertEqual(method.status, "Failed")
		self.assertEqual(method.decline_code, "payment_cancelled")

	def test_a_failure_read_after_a_webhook_activated_the_setup_is_not_recorded(self):
		setup = self.make_mandate_setup(started=NOW)

		def read_then_activate(_reference):
			frappe.db.set_value("Payment Method", setup, "status", "Active")
			return {"failure": CANCELLED}

		self.adapter.read_finished_setup.side_effect = read_then_activate

		method = self.close(setup)

		self.assertEqual(method.status, "Active")
		self.assertEqual(method.failed_attempts, 0)
		self.assertFalse(
			frappe.db.exists("Billing Event", {"subject": setup, "event_type": "Payment Method Setup Failed"})
		)

	def test_a_failure_webhook_after_the_checkout_closed_is_not_recorded(self):
		setup = self.make_mandate_setup(started=NOW)
		self.adapter.read_finished_setup.return_value = {}
		self.assertEqual(self.close(setup).status, "Expired")

		payments.record_setup_failure(setup, CANCELLED)

		self.assertEqual(frappe.db.get_value("Payment Method", setup, "failed_attempts"), 0)
		self.assertFalse(
			frappe.db.exists("Billing Event", {"subject": setup, "event_type": "Payment Method Setup Failed"})
		)

	def test_a_closed_checkout_waits_for_a_payment_razorpay_has_not_finished(self):
		setup = self.make_mandate_setup(started=NOW)
		payments.record_setup_failure(setup, CANCELLED)
		self.adapter.read_finished_setup.return_value = {"unfinished_payment": "pay_open"}

		self.assertEqual(self.close(setup).status, "Pending Validation")

		setup_expiry.expire_unfinished_setups(now=frappe.utils.add_to_date(NOW, hours=25))
		self.assertEqual(self.status(setup), "Pending Validation")

	def test_a_release_waits_for_a_payment_razorpay_has_not_finished(self):
		setup = self.make_mandate_setup(status="Expired")
		self.adapter.read_finished_setup.return_value = {"unfinished_payment": "pay_open"}

		setup_expiry.release_late_setup(setup)

		self.assertIsNone(self.released_at(setup))

	def test_a_closed_card_checkout_is_left_to_the_hourly_job(self):
		setup = self.make_method(gateway="Razorpay", method_type="Card", setup_reference="order_card")

		self.assertEqual(self.close(setup).status, "Pending Validation")
		self.adapter.read_finished_setup.assert_not_called()

	def test_a_capture_after_the_setup_failed_is_released(self):
		setup = self.make_mandate_setup(status="Failed")
		self.adapter.read_finished_setup.return_value = {
			"payment_method": "token_setup",
			"customer": "cust_setup",
			"payment": setup_payment(),
		}

		mandates.activate_proven_mandate(setup, setup_payment(), actor="webhook")

		self.assertEqual(self.status(setup), "Failed")
		self.assertEqual(self.refunds, ["pay_setup"])
		self.adapter.remove_saved_method.assert_called_once_with(
			"token_setup", customer_reference="cust_setup"
		)


class TestHourlyJob(RazorpaySetupBase):
	def test_an_unfinished_setup_with_a_failed_try_fails_without_a_notice(self):
		setup = self.make_mandate_setup()
		payments.record_setup_failure(setup, CANCELLED)
		self.adapter.read_finished_setup.return_value = {}

		setup_expiry.expire_unfinished_setups(now=NOW)

		self.assertEqual(self.status(setup), "Failed")
		self.assertEqual(self.notices(), [])

	def test_an_unfinished_card_setup_with_a_failed_try_expires_with_a_notice(self):
		setup = self.make_method()
		payments.record_setup_failure(setup, CANCELLED)

		setup_expiry.expire_unfinished_setups(now=NOW)

		self.assertEqual(self.status(setup), "Expired")
		self.assertEqual(len(self.notices()), 1)


class TestPendingReason(RazorpaySetupBase):
	def reason(self, name: str) -> str:
		return frappe.db.get_value("Payment Method", name, "pending_reason")

	def test_a_new_setup_waits_for_the_customer_and_says_when_it_is_checked(self):
		setup = self.make_mandate_setup()

		self.assertTrue(self.reason(setup).startswith("Waiting for the customer to finish the setup."))
		self.assertIn("Central checks it again after", self.reason(setup))

	def test_a_failed_try_gives_the_gateway_reason(self):
		setup = self.make_mandate_setup()

		payments.record_setup_failure(setup, CANCELLED)

		self.assertTrue(self.reason(setup).startswith(f"Last try failed: {CANCELLED['failure_reason']}"))

	def test_an_approved_mandate_waits_for_the_bank(self):
		setup = self.make_mandate_setup(gateway_method_id="token_setup", authorisation_payment_id="pay_setup")

		self.assertEqual(self.reason(setup), WAITING_FOR_BANK)


class TestNewSetupSettlesTheOldOne(MandateTestBase):
	def test_a_new_upi_setup_ends_the_unfinished_one(self):
		with stub_adapter() as adapter:
			adapter.read_finished_setup.return_value = {}
			old = mandates.setup_mandate(MANDATE_TEAM, "Razorpay", customer_id="cust_x")["payment_method"]
			new = mandates.setup_mandate(MANDATE_TEAM, "Razorpay", customer_id="cust_x")["payment_method"]

		self.assertEqual(frappe.db.get_value("Payment Method", old, "status"), "Expired")
		self.assertEqual(frappe.db.get_value("Payment Method", new, "status"), "Pending Validation")
		self.assertTrue(
			frappe.db.exists("Billing Event", {"subject": old, "reason": "replaced by a new setup"})
		)

	def test_a_failure_found_while_settling_the_old_setup_can_refuse_the_new_one(self):
		with stub_adapter() as adapter:
			old = mandates.setup_mandate(MANDATE_TEAM, "Razorpay", customer_id="cust_x")["payment_method"]
			for attempt in range(4):
				payments.record_setup_failure(old, {**REFUSED, "raw": {"id": f"pay_refused_{attempt}"}})
			adapter.read_finished_setup.return_value = {"failure": {**REFUSED, "raw": {"id": "pay_last"}}}
			adapter.setup_payment_method.reset_mock()

			with self.assertRaises(setup_lockout.TooManyFailedSetups):
				mandates.setup_mandate(MANDATE_TEAM, "Razorpay", customer_id="cust_x")

		adapter.setup_payment_method.assert_not_called()


class TestClosedCheckoutRoute(RazorpaySetupBase):
	def setUp(self):
		super().setUp()
		self.adapter.read_finished_setup.return_value = {}

	def close_as(self, user: str, setup: str) -> dict:
		frappe.set_user(user)
		try:
			return methods.confirm_payment_method_order(setup, is_checkout_closed=1)
		finally:
			frappe.set_user("Administrator")

	def test_a_member_of_another_team_cannot_close_the_setup(self):
		setup = self.make_mandate_setup(started=NOW)
		outsider = make_user()
		make_billing_team(outsider)

		with self.assertRaises(frappe.PermissionError):
			self.close_as(outsider, setup)
		self.assertEqual(self.status(setup), "Pending Validation")

	def test_the_team_closes_its_own_setup(self):
		member = make_user()
		setup = self.make_mandate_setup(team=make_billing_team(member).name, started=NOW)

		self.assertEqual(self.close_as(member, setup)["status"], "Expired")
