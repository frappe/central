import frappe
from frappe.desk.reportview import execute as reportview_execute
from frappe.tests import IntegrationTestCase

from central.permissions import (
	billing_record_has_permission,
	billing_record_query_conditions,
	pilot_credential_has_permission,
	pilot_credential_query_conditions,
	realtime_has_permission,
	team_mail_tenant_has_permission,
	team_mail_tenant_query_conditions,
	team_notification_has_permission,
	team_notification_query_conditions,
	team_service_has_permission,
	team_service_query_conditions,
)
from central.tests.test_iam import ensure_user
from central.tests.utils import ensure_atlas_instance


class TestTeamScopedPermissions(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.owner = ensure_user("team.scope.owner@example.test")
		self.viewer = ensure_user("team.scope.viewer@example.test")
		self.other_user = ensure_user("team.scope.other@example.test")
		self.suffix = frappe.generate_hash(length=8)
		self.cluster = self._cluster()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_realtime_doctype_rooms_are_for_operators_only(self):
		mine = self._team("Realtime Mine", self.viewer, "Viewer")
		theirs = self._team("Realtime Theirs", self.other_user, "Viewer")

		frappe.set_user(self.viewer)
		with self.assertRaises(frappe.PermissionError):
			realtime_has_permission("Site", "")
		self.assertTrue(realtime_has_permission("Team", mine.name))
		with self.assertRaises(frappe.PermissionError):
			realtime_has_permission("Team", theirs.name)

		frappe.set_user("Administrator")
		self.assertTrue(realtime_has_permission("Site", ""))

	def test_desk_list_apis_are_team_scoped(self):
		team_a = self._team("Team Scoped A", self.viewer, "Viewer")
		team_b = self._team("Team Scoped B", self.owner, "Owner")
		site_a = self._site("a", team_a.name)
		site_b = self._site("b", team_b.name)

		frappe.set_user(self.viewer)
		list_names = set(frappe.get_list("Site", pluck="name"))
		reportview_names = {row.name for row in reportview_execute("Site", fields=["name"])}

		self.assertIn(site_a.name, list_names)
		self.assertNotIn(site_b.name, list_names)
		self.assertIn(site_a.name, reportview_names)
		self.assertNotIn(site_b.name, reportview_names)
		self.assertTrue(frappe.has_permission("Site", "read", site_a.name))
		self.assertFalse(frappe.has_permission("Site", "read", site_b.name))
		self.assertFalse(frappe.has_permission("Site", "write", site_a.name))

	def test_notification_preferences_are_owned_and_team_scoped(self):
		team = self._team("Preference Scoped", self.viewer, "Viewer")
		other_team = self._team("Other Preference Scoped", self.other_user, "Viewer")

		frappe.set_user(self.viewer)
		preference = frappe.get_doc(
			{
				"doctype": "User Notification Preference",
				"user": self.viewer,
				"team": team.name,
				"category": "Server",
			}
		).insert()
		other_preference = frappe.get_doc(
			{
				"doctype": "User Notification Preference",
				"user": self.other_user,
				"team": other_team.name,
				"category": "Server",
			}
		).insert(ignore_permissions=True)

		self.assertEqual(frappe.get_list("User Notification Preference", pluck="name"), [preference.name])
		self.assertTrue(frappe.has_permission("User Notification Preference", "read", preference.name))
		self.assertFalse(frappe.has_permission("User Notification Preference", "read", other_preference.name))

		preference.user = self.other_user
		with self.assertRaises(frappe.PermissionError):
			preference.save()
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc(
				{
					"doctype": "User Notification Preference",
					"user": self.viewer,
					"team": other_team.name,
					"category": "Billing",
				}
			).insert()

	def test_notification_digest_settings_are_owned_and_team_scoped(self):
		team = self._team("Digest Scoped", self.viewer, "Viewer")
		other_team = self._team("Other Digest Scoped", self.other_user, "Viewer")

		frappe.set_user(self.viewer)
		setting = frappe.get_doc(
			{
				"doctype": "Notification Digest Setting",
				"user": self.viewer,
				"team": team.name,
			}
		).insert()
		other_setting = frappe.get_doc(
			{
				"doctype": "Notification Digest Setting",
				"user": self.other_user,
				"team": other_team.name,
			}
		).insert(ignore_permissions=True)

		self.assertEqual(frappe.get_list("Notification Digest Setting", pluck="name"), [setting.name])
		self.assertTrue(frappe.has_permission("Notification Digest Setting", "read", setting.name))
		self.assertFalse(frappe.has_permission("Notification Digest Setting", "read", other_setting.name))

		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc(
				{
					"doctype": "Notification Digest Setting",
					"user": self.other_user,
					"team": team.name,
				}
			).insert()

		setting.user = self.other_user
		with self.assertRaises(frappe.PermissionError):
			setting.save()
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc(
				{
					"doctype": "Notification Digest Setting",
					"user": self.viewer,
					"team": other_team.name,
				}
			).insert()

	def test_a_member_cannot_move_another_members_notification_settings(self):
		mover = ensure_user("team.scope.mover@example.test")
		victim = ensure_user("team.scope.victim@example.test")
		team = self._team("Shared Settings", mover, "Viewer")
		team.append("members", {"user": victim, "role": "Viewer", "status": "Active"})
		team.save()
		victim_rows = {
			"User Notification Preference": {"category": "Billing", "email_enabled": 0},
			"Notification Digest Setting": {"digest_hour": 5},
		}
		for doctype, values in victim_rows.items():
			frappe.get_doc({"doctype": doctype, "user": victim, "team": team.name, **values}).insert(
				ignore_permissions=True
			)

		frappe.set_user(mover)
		for doctype in victim_rows:
			filters = {"user": victim, "team": team.name}
			if doctype == "User Notification Preference":
				filters["category"] = "Billing"
			result = frappe.client.bulk_update(
				[{"doctype": doctype, "docname": filters, "user": mover, "team": team.name}]
			)

			with self.subTest(doctype=doctype):
				self.assertTrue(result["failed_docs"])
				self.assertTrue(frappe.db.exists(doctype, filters))

	def test_internal_team_records_remain_operator_only(self):
		frappe.set_user(self.viewer)
		for query_conditions, has_permission in (
			(pilot_credential_query_conditions, pilot_credential_has_permission),
			(team_notification_query_conditions, team_notification_has_permission),
			(team_service_query_conditions, team_service_has_permission),
			(team_mail_tenant_query_conditions, team_mail_tenant_has_permission),
		):
			with self.subTest(query_conditions=query_conditions.__name__):
				self.assertEqual(query_conditions(), "1 = 0")
				self.assertFalse(has_permission(frappe._dict(team="any-team")))

		frappe.set_user("Administrator")
		for query_conditions, has_permission in (
			(pilot_credential_query_conditions, pilot_credential_has_permission),
			(team_notification_query_conditions, team_notification_has_permission),
			(team_service_query_conditions, team_service_has_permission),
			(team_mail_tenant_query_conditions, team_mail_tenant_has_permission),
		):
			with self.subTest(query_conditions=query_conditions.__name__):
				self.assertEqual(query_conditions(), "")
				self.assertTrue(has_permission(frappe._dict(team="any-team")))

	def test_billing_records_are_operator_only_even_on_the_users_own_team(self):
		"""Customers reach billing data through the billing API, never the raw record."""
		mine = self._team("Billing Mine", self.viewer, "Admin")

		frappe.set_user(self.viewer)
		self.assertEqual(billing_record_query_conditions(), "1 = 0")
		self.assertFalse(billing_record_has_permission(frappe._dict(team=mine.name)))
		self.assertFalse(billing_record_has_permission(frappe._dict(team="another-team")))

		frappe.set_user("Administrator")
		self.assertEqual(billing_record_query_conditions(), "")
		self.assertTrue(billing_record_has_permission(frappe._dict(team=mine.name)))

	def test_every_team_scoped_billing_doctype_is_wired_in_both_layers(self):
		for doctype in (
			"Invoice",
			"Payment Attempt",
			"Credit Ledger Entry",
			"Top-up Order",
			"Refund",
			"Usage Segment",
		):
			with self.subTest(doctype=doctype):
				self.assertIn(
					"central.permissions.billing_record_query_conditions",
					frappe.get_hooks("permission_query_conditions").get(doctype, []),
				)
				self.assertIn(
					"central.permissions.billing_record_has_permission",
					frappe.get_hooks("has_permission").get(doctype, []),
				)

	def _team(self, label: str, user: str, role: str):
		members = [{"user": self.owner, "role": "Owner", "status": "Active"}]
		if user != self.owner:
			members.append({"user": user, "role": role, "status": "Active"})

		team = frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": f"{label} {self.suffix}",
				"owner_user": self.owner,
				"members": members,
			}
		)
		team.insert()
		return team

	def _cluster(self) -> str:
		return ensure_atlas_instance(f"scope-{self.suffix}")

	def _site(self, label: str, team: str):
		machine = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": f"server-{label}-{self.suffix}",
				"team": team,
				"region": self.cluster,
				"status": "Running",
			}
		).insert(ignore_permissions=True)
		return frappe.get_doc(
			{
				"doctype": "Site",
				"site_name": f"{label}-{self.suffix}.example.test",
				"team": team,
				"server": machine.name,
			}
		).insert(ignore_permissions=True)
