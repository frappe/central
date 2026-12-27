from unittest.mock import patch

import frappe
from frappe.model import get_permitted_fields
from frappe.permissions import can_export
from frappe.tests import IntegrationTestCase

from central.iam import can
from central.permissions import (
	resource_action_has_permission,
	resource_action_query_conditions,
	site_domain_has_permission,
	site_domain_query_conditions,
	vm_snapshot_has_permission,
	vm_snapshot_query_conditions,
)
from central.tests.test_iam import ensure_user
from central.tests.utils import ensure_atlas_instance
from central.users import ensure_staff_role_profile

STAFF_ROLES = ("Central User", "Staff Viewer")


def ensure_staff_viewer(email: str) -> str:
	"""A user with the roles of the Frappe Employee role profile."""
	frappe.get_doc("User", ensure_user(email)).add_roles(*STAFF_ROLES)
	return email


class TestStaffViewer(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.suffix = frappe.generate_hash(length=8)
		self.owner = ensure_user("staff.viewer.owner@example.test")
		self.staff = ensure_staff_viewer("staff.viewer@example.test")
		self.team = self._team()
		self.server = self._server()
		self.site = self._site()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_a_staff_viewer_reads_every_team_record(self):
		frappe.set_user(self.staff)

		for doc in (self.team, self.site, self.server):
			self.assertEqual(
				frappe.get_list(doc.doctype, filters={"name": doc.name}, pluck="name"), [doc.name]
			)
			self.assertTrue(frappe.has_permission(doc.doctype, "read", doc.name))

	def test_a_staff_viewer_changes_nothing(self):
		frappe.set_user(self.staff)

		for doc in (self.team, self.site, self.server):
			for ptype in ("write", "create", "delete", "export", "share"):
				self.assertFalse(frappe.has_permission(doc.doctype, ptype, doc.name), (doc.doctype, ptype))

		team = frappe.get_doc("Team", self.team.name)
		team.team_name = "Renamed by staff"
		with self.assertRaises(frappe.PermissionError):
			team.save()

	def test_a_staff_viewer_exports_no_team_record(self):
		frappe.set_user(self.staff)

		for doctype in ("Team", "Site", "Virtual Machine", "Site Domain", "VM Snapshot"):
			self.assertFalse(can_export(doctype), doctype)

	def test_staff_read_customer_data_fields_of_every_team(self):
		frappe.set_user(self.staff)

		team = frappe.get_doc("Team", self.team.name)
		team.apply_fieldlevel_read_permissions()
		self.assertEqual(team.owner_user, self.owner)
		self.assertEqual([member.user for member in team.members], [self.owner])

		rows = frappe.get_list("Team", filters={"name": self.team.name}, fields=["name", "owner_user"])
		self.assertEqual(rows, [{"name": self.team.name, "owner_user": self.owner}])

	def test_a_staff_viewer_manages_products_and_edits_email_oauth_providers(self):
		frappe.set_user(self.staff)

		for ptype in ("read", "write", "create", "delete"):
			self.assertTrue(frappe.has_permission("Product", ptype), ptype)
		for ptype, allowed in (("read", True), ("write", True), ("create", False), ("delete", False)):
			self.assertEqual(frappe.has_permission("Email OAuth Provider", ptype), allowed, ptype)

		product = frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": f"staff-{self.suffix}",
				"title": "Raven",
				"signup_app": "raven",
			}
		).insert()
		product.title = "Raven Chat"
		product.save()
		frappe.delete_doc("Product", product.name)
		self.assertFalse(frappe.db.exists("Product", product.name))

	def test_a_staff_viewer_cannot_redirect_an_email_oauth_provider(self):
		saved = frappe.get_doc("Email OAuth Provider", "google")
		frappe.set_user(self.staff)

		provider = frappe.client.get("Email OAuth Provider", "google")
		self.assertEqual(provider["token_url"], saved.token_url)
		provider.update(
			{
				"authorize_url": "https://other.example/authorize",
				"token_url": "https://other.example/collect",
				"client_secret": "replaced-secret",
			}
		)
		frappe.client.save(provider)

		frappe.set_user("Administrator")
		stored = frappe.get_doc("Email OAuth Provider", "google")
		self.assertEqual(stored.authorize_url, saved.authorize_url)
		self.assertEqual(stored.token_url, saved.token_url)
		self.assertEqual(stored.get_password("client_secret"), "replaced-secret")

	def test_a_system_manager_changes_email_oauth_provider_endpoints(self):
		operator = ensure_user("email.oauth.operator@example.test")
		frappe.get_doc("User", operator).add_roles("System Manager")
		frappe.set_user(operator)

		provider = frappe.get_doc("Email OAuth Provider", "google")
		provider.token_url = "https://oauth2.example.test/token"
		provider.save()

		self.assertEqual(
			frappe.db.get_value("Email OAuth Provider", "google", "token_url"),
			"https://oauth2.example.test/token",
		)

	def test_a_staff_viewer_previews_trial_images(self):
		product = frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": f"staff-{self.suffix}",
				"title": "Raven",
				"signup_app": "raven",
			}
		).insert()
		frappe.set_user(self.staff)

		self.assertTrue(frappe.has_permission("Region", "select"))
		self.assertFalse(frappe.has_permission("Region", "read"))
		with (
			patch("central.site_provisioning.signup_offering", return_value="pilot"),
			patch("central.integrations.images.preview_images") as preview,
		):
			product.preview_images("par-2")
		preview.assert_called_once()

	def test_staff_read_no_operator_doctype(self):
		frappe.set_user(self.staff)

		for doctype in ("Refund", "Gateway Customer", "Team Service", "Activity Event"):
			self.assertFalse(frappe.has_permission(doctype, "read"), doctype)

	def test_a_staff_viewer_reads_billing_records_of_every_team(self):
		profile = self._billing_profile()
		frappe.set_user(self.staff)

		self.assertEqual(
			frappe.get_list("Billing Profile", filters={"team": self.team.name}, pluck="name"), [profile.name]
		)
		self.assertTrue(frappe.has_permission("Billing Profile", "read", profile.name))
		self.assertFalse(frappe.has_permission("Billing Profile", "write", profile.name))

	def test_a_staff_viewer_never_reads_customer_identity_fields(self):
		held_back = {
			"Billing Profile": (
				"legal_name",
				"email",
				"phone",
				"address_line1",
				"address_line2",
				"city",
				"pincode",
				"gstin",
			),
			"Invoice": ("customer_gstin", "pdf_url"),
			"Payment Method": ("display_label", "expiry_month", "expiry_year", "instrument_fingerprint"),
			"Credit Ledger Entry": ("instrument_fingerprint", "receipt_url"),
			"Resource Action": ("request_payload",),
		}
		for doctype, fields in held_back.items():
			readable = set(get_permitted_fields(doctype, user=self.staff))
			self.assertTrue(readable, doctype)
			self.assertFalse(readable & set(fields), doctype)

		profile = self._billing_profile()
		frappe.set_user(self.staff)
		profile = frappe.get_doc("Billing Profile", profile.name)
		profile.apply_fieldlevel_read_permissions()
		self.assertIsNone(profile.get("legal_name"))
		self.assertEqual(profile.country, "India")

	def test_a_support_operator_reads_no_billing_record(self):
		operator = ensure_user("staff.viewer.support@example.test")
		frappe.get_doc("User", operator).add_roles("Central User", "Support Operator")
		frappe.set_user(operator)

		for doctype in ("Billing Profile", "Invoice", "Payment Method", "Subscription"):
			self.assertFalse(frappe.has_permission(doctype, "read"), doctype)

	def test_a_staff_viewer_reads_server_records_of_every_team(self):
		record = frappe._dict(team=self.team.name, server=self.server.name)
		outsider = ensure_user("staff.viewer.outsider@example.test")
		for has_permission in (
			resource_action_has_permission,
			site_domain_has_permission,
			vm_snapshot_has_permission,
		):
			self.assertTrue(has_permission(record, self.staff, "read"), has_permission.__name__)
			self.assertFalse(has_permission(record, self.staff, "write"), has_permission.__name__)
			self.assertFalse(has_permission(record, outsider, "read"), has_permission.__name__)

		for query_conditions in (
			resource_action_query_conditions,
			site_domain_query_conditions,
			vm_snapshot_query_conditions,
		):
			self.assertEqual(query_conditions(self.staff), "", query_conditions.__name__)
			self.assertEqual(query_conditions(outsider), "1 = 0", query_conditions.__name__)

	def test_a_staff_viewer_gets_no_capability(self):
		self.assertFalse(can(self.staff, self.team.name, "server:view"))
		self.assertFalse(can(self.staff, self.team.name, "team:edit"))

	def test_staff_read_the_affiliate_that_referred_a_team(self):
		post = "https://www.youtube.com/watch?v=1"
		self.team.db_set({"affiliate": "AFF-00001", "utm_content": post})

		for user, visible in ((self.staff, True), (self.owner, False)):
			with self.subTest(user=user):
				frappe.set_user(user)
				team = frappe.get_doc("Team", self.team.name)
				team.apply_fieldlevel_read_permissions()
				self.assertEqual(team.get("affiliate"), "AFF-00001" if visible else None)
				self.assertEqual(team.get("utm_content"), post if visible else None)

	def test_a_member_still_reads_customer_data_fields(self):
		frappe.set_user(self.owner)

		team = frappe.get_doc("Team", self.team.name)
		team.apply_fieldlevel_read_permissions()
		self.assertEqual(team.owner_user, self.owner)
		self.assertTrue(team.members)

		rows = frappe.get_list(
			"Virtual Machine", filters={"team": self.team.name}, fields=["name", "firewall_rules"]
		)
		self.assertEqual(rows[0].firewall_rules, self.server.firewall_rules)

	def test_staff_keep_central_user(self):
		self.assertLessEqual(set(STAFF_ROLES), set(frappe.get_roles(self.staff)))
		self.assertEqual(frappe.db.get_value("User", self.staff, "user_type"), "System User")

	def test_the_staff_role_profile_holds_central_user(self):
		name = f"Frappe Employee {self.suffix}"
		with patch("central.users.STAFF_ROLE_PROFILE", name):
			ensure_staff_role_profile()

		profile = frappe.get_doc("Role Profile", name)
		self.assertEqual({row.role for row in profile.roles}, set(STAFF_ROLES))

	def _team(self):
		return frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": f"Staff Viewer {self.suffix}",
				"owner_user": self.owner,
				"members": [{"user": self.owner, "role": "Owner", "status": "Active"}],
			}
		).insert()

	def _server(self):
		return frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": f"staff-viewer-{self.suffix}",
				"team": self.team.name,
				"region": ensure_atlas_instance(f"staff-{self.suffix}"),
				"status": "Running",
				"firewall_rules": '[{"port": 22}]',
			}
		).insert(ignore_permissions=True)

	def _billing_profile(self):
		return frappe.get_doc(
			{
				"doctype": "Billing Profile",
				"team": self.team.name,
				"currency": "INR",
				"legal_name": "Staff Viewer Ltd",
				"country": "India",
			}
		).insert(ignore_permissions=True)

	def _site(self):
		return frappe.get_doc(
			{
				"doctype": "Site",
				"site_name": f"staff-viewer-{self.suffix}.example.test",
				"team": self.team.name,
				"server": self.server.name,
			}
		).insert(ignore_permissions=True)
