import frappe

from central.api.partners import set_partner_spending_limit
from central.billing.tests.utils import (
	BillingTestCase,
	add_segment,
	complete_billing_profile,
	ensure_team,
	make_billing_subscription,
	make_plan,
	make_user,
)
from central.iam import clear_grants_cache
from central.partners.doctype.partner_link.partner_link import enforce_partner_spending_limit

CUSTOMER = "team-limited-customer"
PARTNER = "team-limiting-partner"
CLUSTER = "ap-south-1"
PLAN = "bundle-partner-limit"
BIGGER_PLAN = "bundle-partner-limit-bigger"


class PartnerBillingTestCase(BillingTestCase):
	"""A customer team linked to a partner team, both with a billing profile, and one running
	server that the customer created."""

	def setUp(self):
		make_plan(PLAN)
		self.customer_owner = make_user("limited.customer.owner@example.test")
		self.partner_owner = make_user("limiting.partner.owner@example.test")
		ensure_team(CUSTOMER, owner=self.customer_owner)
		ensure_team(PARTNER, owner=self.partner_owner)
		complete_billing_profile(CUSTOMER, currency="INR")
		complete_billing_profile(PARTNER, currency="INR")
		frappe.db.set_value(
			"Team", PARTNER, "connect_partner_id", f"PARTNER-{frappe.generate_hash(length=6)}"
		)
		# BillingTestCase sweeps only billing records, so each test starts from no link.
		frappe.db.delete("Partner Link", {"customer_team": CUSTOMER})
		for name in frappe.get_all("Subscription", {"team": CUSTOMER}, pluck="name"):
			frappe.db.delete("Subscription Change", {"subscription": name})
		self.link = frappe.get_doc(
			{"doctype": "Partner Link", "customer_team": CUSTOMER, "partner_team": PARTNER}
		).insert()
		self.customer_sub = self._running_subscription(3000)
		frappe.db.set_value("Subscription", self.customer_sub, "owner", self.customer_owner)
		clear_grants_cache()

	def tearDown(self):
		frappe.set_user("Administrator")

	def _running_subscription(self, rate: float, partner_team: str | None = None) -> str:
		name = make_billing_subscription(CUSTOMER, CLUSTER, PLAN)
		frappe.db.set_value("Subscription", name, {"enabled": 1, "partner_team": partner_team})
		add_segment(name, "Created", rate, "2026-06-01 00:00:00", plan=PLAN)
		return name


class TestPartnerSpendingLimit(PartnerBillingTestCase):
	"""The team that pays sets the partner's spending limit on the customer team. A partner limit
	counts the whole team. A customer budget counts only what partner staff created."""

	def test_the_team_that_pays_sets_the_limit(self):
		frappe.set_user(self.partner_owner)
		with self.assertRaises(frappe.PermissionError):
			set_partner_spending_limit(self.link.name, 5000)

		frappe.set_user(self.customer_owner)
		self.assertEqual(set_partner_spending_limit(self.link.name, 5000)["spending_limit"], 5000)
		self.link.reload()
		self.link.set_payer("Partner Requested")
		self.assertEqual(self.link.spending_limit, 5000)

		frappe.set_user(self.partner_owner)
		self.link.set_payer("Partner")
		self.assertEqual(self.link.spending_limit, 0)
		self.assertEqual(set_partner_spending_limit(self.link.name, 8000)["spending_limit"], 8000)

		frappe.set_user(self.customer_owner)
		with self.assertRaises(frappe.PermissionError):
			set_partner_spending_limit(self.link.name, 20000)

	def test_a_customer_budget_counts_only_what_partner_staff_created(self):
		partner_sub = self._running_subscription(4000, partner_team=PARTNER)
		self._set_limit(5000)

		frappe.set_user(self.partner_owner)
		with self.assertRaises(frappe.ValidationError):
			enforce_partner_spending_limit(CUSTOMER, 2000)
		enforce_partner_spending_limit(CUSTOMER, 1000)
		enforce_partner_spending_limit(CUSTOMER, 5000, exclude=partner_sub)

		frappe.set_user(self.customer_owner)
		enforce_partner_spending_limit(CUSTOMER, 9000)

	def test_a_partner_limit_counts_the_whole_team(self):
		frappe.db.set_value("Partner Link", self.link.name, "payer", "Partner")
		self._set_limit(5000)

		for user, advice in (
			(self.customer_owner, "Ask your partner"),
			(self.partner_owner, "Raise the limit"),
		):
			frappe.set_user(user)
			with self.assertRaisesRegex(frappe.ValidationError, advice):
				enforce_partner_spending_limit(CUSTOMER, 3000)
			enforce_partner_spending_limit(CUSTOMER, 2000)

	def test_a_change_that_lowers_a_server_passes_over_the_limit(self):
		partner_sub = self._running_subscription(4000, partner_team=PARTNER)
		self._running_subscription(4000, partner_team=PARTNER)
		self._set_limit(5000)

		frappe.set_user(self.partner_owner)
		enforce_partner_spending_limit(CUSTOMER, 2000, exclude=partner_sub)
		with self.assertRaises(frappe.ValidationError):
			enforce_partner_spending_limit(CUSTOMER, 4500, exclude=partner_sub)

	def test_a_server_partner_staff_resize_or_resume_counts_toward_the_budget(self):
		make_plan(BIGGER_PLAN)
		paused = self._running_subscription(2000)
		frappe.db.set_value("Subscription", paused, "enabled", 0)
		customer_resized = self._running_subscription(1000)

		for user, name, change in (
			(self.partner_owner, self.customer_sub, {"plan": BIGGER_PLAN}),
			(self.partner_owner, paused, {"enabled": 1}),
			(self.customer_owner, customer_resized, {"plan": BIGGER_PLAN}),
		):
			frappe.set_user(user)
			frappe.get_doc("Subscription", name).update(change).save(ignore_permissions=True)

		frappe.set_user("Administrator")
		self.assertEqual(
			sorted(frappe.get_all("Subscription", {"team": CUSTOMER, "partner_team": PARTNER}, pluck="name")),
			sorted([self.customer_sub, paused]),
		)

	def test_the_patch_counts_servers_partner_staff_created_before(self):
		from central.patches.v0_0.set_subscription_partner_team import execute

		partner_made = self._running_subscription(1000)
		frappe.db.set_value("Subscription", partner_made, "owner", self.partner_owner)
		execute()

		self.assertEqual(frappe.db.get_value("Subscription", partner_made, "partner_team"), PARTNER)
		self.assertIsNone(frappe.db.get_value("Subscription", self.customer_sub, "partner_team"))

	def test_a_subscription_records_the_partner_that_created_it(self):
		frappe.set_user(self.partner_owner)
		partner_sub = make_billing_subscription(CUSTOMER, CLUSTER, PLAN)
		frappe.set_user(self.customer_owner)
		customer_sub = make_billing_subscription(CUSTOMER, CLUSTER, PLAN)

		frappe.set_user("Administrator")
		self.assertEqual(frappe.db.get_value("Subscription", partner_sub, "partner_team"), PARTNER)
		self.assertIsNone(frappe.db.get_value("Subscription", customer_sub, "partner_team"))

	def _set_limit(self, amount: float) -> None:
		frappe.db.set_value("Partner Link", self.link.name, "spending_limit", amount)
