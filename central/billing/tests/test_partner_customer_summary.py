import frappe

from central.api.partners import end_partner_link, get_customer_summary, get_team_partner
from central.billing.tests.test_partner_spending_limit import CUSTOMER, PARTNER, PartnerBillingTestCase
from central.billing.tests.utils import make_user


class TestPartnerCustomerSummary(PartnerBillingTestCase):
	"""The partner sees one customer's servers, consumption, invoices and payment health, never its
	billing details. The customer sees its partner's contact and the spending limit in use."""

	def test_the_partner_reads_its_customer_without_billing_details(self):
		frappe.db.set_value("Partner Link", self.link.name, "partner_budget", 5000)
		frappe.set_user(self.partner_owner)
		summary = get_customer_summary(self.link.name)

		self.assertEqual((summary["customer_team"], summary["mrr"]), (CUSTOMER, 3000))
		self.assertEqual((summary["partner_budget"], summary["spending_limit_used"]), (5000, 0))
		self.assertEqual(set(summary["payment"]), {"method_type", "health"})
		self.assertIn("forecast", summary["consumption"])
		self.assertTrue(summary["can_open"])

	def test_a_partner_that_pays_sees_no_payment_method(self):
		self._partner_pays()
		frappe.set_user(self.partner_owner)
		self.assertNotIn("payment", get_customer_summary(self.link.name))

	def test_only_the_partner_team_reads_the_summary_while_the_link_is_active(self):
		stranger = make_user("summary.stranger@example.test")
		for user in (self.customer_owner, stranger):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				get_customer_summary(self.link.name)

		frappe.set_user(self.customer_owner)
		end_partner_link(self.link.name, "Project finished")
		frappe.set_user(self.partner_owner)
		with self.assertRaises(frappe.ValidationError):
			get_customer_summary(self.link.name)

	def test_the_customer_sees_whom_to_contact_and_the_limit_in_use(self):
		self._partner_pays(limit=5000)
		frappe.set_user(self.customer_owner)
		partner = get_team_partner(CUSTOMER)

		self.assertEqual(
			partner["partner_contact"]["email"], frappe.db.get_value("Team", PARTNER, "owner_user")
		)
		self.assertEqual(partner["spending_limit_used"], 3000)
		self.assertEqual(partner["spending_limit_currency"], "INR")

		owner = frappe.db.get_value("Team", PARTNER, "owner_user")
		self.addCleanup(frappe.db.set_value, "Team", PARTNER, "owner_user", owner)
		frappe.db.set_value("Team", PARTNER, "owner_user", None)
		self.assertIsNone(get_team_partner(CUSTOMER)["partner_contact"])
