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

	def test_the_signup_profile_sends_no_details_event(self):
		self.insert_signup_profile()

		self.assertEqual(self.sent_events(), [])

	def test_details_send_their_event_once_when_first_complete(self):
		self.insert_signup_profile()
		complete_billing_profile(self.team.name, currency="USD")
		profile = frappe.get_doc("Billing Profile", self.team.name)
		profile.city = "Dallas"
		profile.save(ignore_permissions=True)

		self.assertEqual(self.sent_events(), ["billing_details_saved"])

	def test_a_staging_trial_sends_no_details_event(self):
		frappe.db.set_value("Team", self.team.name, "is_staging_trial", 1)
		complete_billing_profile(self.team.name, currency="USD")

		self.assertEqual(self.sent_events(), [])

	def test_an_unfinished_setup_that_expires_sends_its_event(self):
		method = self.add_card()
		transition(method, "Expired")
		method.save(ignore_permissions=True)

		self.assertEqual(self.sent_events(), ["payment_setup_started", "payment_setup_expired"])

	def test_a_setup_replaced_by_a_new_try_sends_retried(self):
		method = self.add_card()
		transition(method, "Cancelled")
		method.save(ignore_permissions=True)

		self.assertEqual(self.sent_events(), ["payment_setup_started", "payment_setup_retried"])

	def test_a_held_card_that_is_cancelled_sends_no_setup_event(self):
		method = self.add_card()
		method.gateway_method_id = "pm_held"
		transition(method, "Active")
		method.save(ignore_permissions=True)
		transition(method, "Cancelled")
		method.save(ignore_permissions=True)

		self.assertEqual(self.sent_events(), ["payment_setup_started", "payment_method_added"])

	def test_events_carry_the_renamed_site_hostname(self):
		site = self.insert_trial_site(subdomain="acme")
		self.add_card()
		self.sent_events()
		self.assertEqual(self.capture.call_args.kwargs["site"], site)

		frappe.db.set_value("Site", site, "renamed_at", frappe.utils.now_datetime())
		self.capture.reset_mock()
		self.add_card()
		self.sent_events()
		self.assertEqual(self.capture.call_args.kwargs["site"], "acme.example.test")

	def insert_signup_profile(self):
		"""The profile signup creates: the country and its currency, nothing else."""
		frappe.get_doc(
			{
				"doctype": "Billing Profile",
				"team": self.team.name,
				"country": "United States",
				"currency": "USD",
			}
		).insert(ignore_permissions=True, ignore_mandatory=True)

	def insert_trial_site(self, subdomain: str) -> str:
		"""A trial site record without its lifecycle hooks, which would start a trial."""
		name = f"site-{frappe.generate_hash(length=6)}.example.test"
		frappe.get_doc(
			{
				"doctype": "Site",
				"name": name,
				"site_name": name,
				"team": self.team.name,
				"product": "raven",
				"subdomain": subdomain,
			}
		).db_insert()
		return name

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
