from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase

from central.identity.api_access import _end_sessions
from central.identity.staff_access import STAFF_ROLE_PROFILES, get_two_factor_roles
from central.identity.two_factor import needs_two_factor
from central.patches.v0_0.rename_frappe_employee_role_profile import execute as rename_role_profile
from central.tests.test_iam import ensure_user


class TestStaffTeam(IntegrationTestCase):
	def setUp(self) -> None:
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.db.rollback)
		frappe.db.set_single_value("System Settings", "enable_two_factor_auth", 1)
		self.suffix = frappe.generate_hash(length=8)
		self.owner = self.make_user("owner")
		self.member = self.make_user("member")
		self.suspended = self.make_user("suspended")
		self.team = self.make_team()

	def test_only_active_members_of_a_staff_team_need_two_factor(self) -> None:
		self.assertFalse(needs_two_factor(self.member))

		self.mark_staff_team()

		for user, expected in ((self.owner, True), (self.member, True), (self.suspended, False)):
			with self.subTest(user=user):
				self.assertEqual(needs_two_factor(user), expected)
		self.assertEqual(frappe.db.get_value("User", self.member, "user_type"), "Website User")

	def test_a_person_who_joins_a_staff_team_needs_two_factor(self) -> None:
		self.mark_staff_team()
		joining = self.make_user("joining")
		team = frappe.get_doc("Team", self.team)

		# The person who accepts an invitation saves the team, and may not edit roles.
		frappe.set_user(joining)
		team.add_member_from_invitation(joining, "Developer")

		self.assertTrue(needs_two_factor(joining))

	def test_a_member_keeps_two_factor_when_their_last_staff_role_goes(self) -> None:
		self.mark_staff_team()
		user = frappe.get_doc("User", self.member)
		user.add_roles("System Manager")

		user.set("roles", [{"role": "Central User"}])
		user.save()

		self.assertTrue(needs_two_factor(self.member))
		self.assertEqual(frappe.db.get_value("User", self.member, "user_type"), "Website User")

	def test_a_member_with_a_staff_role_gets_no_other_role(self) -> None:
		frappe.get_doc("User", self.member).add_roles("Support Operator")

		self.mark_staff_team()

		self.assertNotIn("Frappe Staff", frappe.get_roles(self.member))

	def test_only_a_system_manager_marks_a_staff_team(self) -> None:
		frappe.set_user(self.owner)
		team = frappe.get_doc("Team", self.team)
		team.is_staff_team = 1
		team.save()

		self.assertFalse(frappe.db.get_value("Team", self.team, "is_staff_team"))
		self.assertFalse(needs_two_factor(self.member))

	def test_a_new_staff_member_is_signed_out_of_the_session_that_made_them_staff(self) -> None:
		login_manager = Mock()
		self.enterContext(patch.object(frappe.local, "login_manager", login_manager, create=True))
		self.enterContext(patch.object(frappe.local, "request", Mock(), create=True))
		self.enterContext(patch("central.identity.api_access.clear_sessions"))
		frappe.set_user(self.member)

		_end_sessions(self.member, end_current=False)
		login_manager.logout.assert_not_called()

		_end_sessions(self.member, end_current=True)
		login_manager.logout.assert_called_once()

	def mark_staff_team(self) -> None:
		team = frappe.get_doc("Team", self.team)
		team.is_staff_team = 1
		team.save()

	def make_user(self, label: str) -> str:
		return ensure_user(f"staff.team.{label}.{self.suffix}@example.test")

	def make_team(self) -> str:
		members = (
			(self.owner, "Owner", "Active"),
			(self.member, "Developer", "Active"),
			(self.suspended, "Developer", "Suspended"),
		)
		return (
			frappe.get_doc(
				{
					"doctype": "Team",
					"team_name": f"Staff {self.suffix}",
					"owner_user": self.owner,
					"members": [
						{"user": user, "role": role, "status": status} for user, role, status in members
					],
				}
			)
			.insert()
			.name
		)


class TestStaffRoleProfiles(IntegrationTestCase):
	def test_each_profile_keeps_console_access_and_needs_two_factor(self) -> None:
		for name in STAFF_ROLE_PROFILES:
			with self.subTest(profile=name):
				roles = {row.role for row in frappe.get_doc("Role Profile", name).roles}
				self.assertIn("Central User", roles)
				self.assertTrue(roles.intersection(get_two_factor_roles()))

	def test_the_patch_keeps_the_users_and_the_roles_of_the_old_profile(self) -> None:
		self.addCleanup(frappe.db.rollback)
		for name in ("Frappe Employee", "Frappe Employee - Desk"):
			frappe.delete_doc("Role Profile", name, force=True)
		frappe.get_doc(
			{
				"doctype": "Role Profile",
				"role_profile": "Frappe Employee",
				"roles": [{"role": "Central User"}, {"role": "Support Operator"}],
			}
		).insert()
		user = frappe.get_doc("User", ensure_user("staff.profile@example.test"))
		user.append("role_profiles", {"role_profile": "Frappe Employee"})
		user.save()

		rename_role_profile()
		rename_role_profile()

		user = frappe.get_doc("User", user.name)
		self.assertEqual([row.role_profile for row in user.role_profiles], ["Frappe Employee - Desk"])
		user.save()
		self.assertEqual({row.role for row in user.roles}, {"Central User", "Support Operator"})
