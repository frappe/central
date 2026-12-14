from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from central.billing.states import transition
from central.billing.tests.utils import complete_billing_profile


class TestPaymentFunnelEvents(IntegrationTestCase):
	"""The payment steps of a signup send their funnel events once they commit."""

	def setUp(self):
		super().setUp()
		self.addCleanup(frappe.db.rollback)
		self.team = frappe.get_doc(
			{"doctype": "Team", "team_name": "Funnel", "owner_user": "Administrator"}
		).insert(ignore_permissions=True)
		self.capture = self.enterContext(patch("central.signups.funnel.capture"))

	def sent_events(self) -> list[str]:
		frappe.db.after_commit.run()
		return [call.args[0] for call in self.capture.call_args_list]

	def add_card(self):
		return frappe.get_doc(
			{
				"doctype": "Payment Method",
				"team": self.team.name,
				"gateway": "Stripe",
				"method_type": "Card",
				"status": "Pending Validation",
				"gateway_customer_id": f"cus_{self.team.name}",
			}
		).insert(ignore_permissions=True)

	def test_saving_billing_details_sends_its_event(self):
		complete_billing_profile(self.team.name, currency="USD")

		self.assertEqual(self.sent_events(), ["billing_details_saved"])
		self.assertEqual(self.capture.call_args.kwargs["properties"]["country"], "United States")

	def test_a_card_that_validates_sends_setup_then_added(self):
		method = self.add_card()
		transition(method, "Active")
		method.save(ignore_permissions=True)

		self.assertEqual(self.sent_events(), ["payment_setup_started", "payment_method_added"])
		self.assertEqual(self.capture.call_args.kwargs["properties"]["gateway"], "Stripe")

	def test_a_card_that_fails_sends_its_failure_code(self):
		method = self.add_card()
		method.failure_code = "card_declined"
		transition(method, "Failed")
		method.save(ignore_permissions=True)

		self.assertEqual(self.sent_events(), ["payment_setup_started", "payment_method_failed"])
		self.assertEqual(self.capture.call_args.kwargs["properties"]["failure_code"], "card_declined")

	def test_a_save_that_keeps_the_status_sends_no_event(self):
		method = self.add_card()
		self.sent_events()
		self.capture.reset_mock()

		method.save(ignore_permissions=True)

		self.assertEqual(self.sent_events(), [])

	def test_a_team_without_a_trial_sends_no_product(self):
		self.add_card()

		self.sent_events()
		self.assertIsNone(self.capture.call_args.kwargs["properties"]["product"])
