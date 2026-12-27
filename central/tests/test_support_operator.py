from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.handler import run_doc_method
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from central.api.identity import my_teams
from central.api.servers import get_server_owner
from central.api.teams import end_support_session, impersonate_team_owner, list_team_members
from central.billing.report.billing_lookup import billing_lookup
from central.iam import can, clear_grants_cache, get_all_capabilities, get_support_session_teams
from central.tests.test_iam import ensure_user
from central.tests.utils import ensure_atlas_instance

WRITE_CAPABILITIES_SAMPLE = ("server:power", "server:terminate", "team:edit", "billing:manage", "app:deploy")


def ensure_support_operator(email: str) -> str:
	frappe.get_doc("User", ensure_user(email)).add_roles("Support Operator")
	return email


class TestSupportOperator(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.suffix = frappe.generate_hash(length=8)
		self.owner = ensure_user("support.owner@example.test")
		self.support = ensure_support_operator("support.operator@example.test")
		self.team = self._team("Support Customer")
		self.other_team = self._team("Other Customer")
		self.server = self._server()
		self.site = self._site()
		# The class shares one transaction, so close the sessions that earlier tests opened.
		frappe.db.set_value(
			"Support Session",
			{"operator": self.support, "ended_at": ("is", "not set")},
			"ended_at",
			now_datetime(),
		)
		clear_grants_cache()

	def test_a_session_grants_every_view_capability_and_no_write(self):
		self._open_session()

		views = [cap for cap in get_all_capabilities() if cap.endswith(":view")]
		self.assertTrue(views)
		for capability in (*views, "support:manage"):
			self.assertTrue(can(self.support, self.team.name, capability), capability)
		for capability in WRITE_CAPABILITIES_SAMPLE:
			self.assertFalse(can(self.support, self.team.name, capability), capability)
		self.assertFalse(can(self.support, self.other_team.name, "server:view"))

	def test_an_ended_or_expired_session_grants_nothing(self):
		self._open_session()
		end_support_session(self.team.name)
		self.assertFalse(can(self.support, self.team.name, "server:view"))
		self.assertEqual(my_teams(view_as=self.team.name), [])

		self._open_session()
		frappe.db.set_value(
			"Support Session",
			{"team": self.team.name, "ended_at": ("is", "not set")},
			"expires_at",
			now_datetime() - timedelta(minutes=1),
		)
		clear_grants_cache()
		self.assertEqual(get_support_session_teams(self.support), [])

	def test_opening_again_ends_the_open_session(self):
		self._open_session()
		self._open_session()

		sessions = frappe.get_all(
			"Support Session", {"team": self.team.name, "operator": self.support}, pluck="ended_at"
		)
		self.assertEqual(len(sessions), 2)
		self.assertEqual(sum(1 for ended_at in sessions if not ended_at), 1)

	def test_only_an_operator_role_opens_a_team(self):
		for user in (self.owner, ensure_user("support.outsider@example.test")):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				impersonate_team_owner(self.team.name, "Testing")
		self.assertFalse(frappe.db.exists("Support Session", {"team": self.team.name}))

	def test_a_suspended_team_is_not_opened_for_support(self):
		self.team.db_set("status", "Suspended")
		frappe.set_user(self.support)
		with self.assertRaises(frappe.ValidationError):
			impersonate_team_owner(self.team.name, "Testing")

	def test_a_system_manager_opens_no_session(self):
		operator = ensure_user("support.manager@example.test")
		frappe.get_doc("User", operator).add_roles("System Manager", "Support Operator")
		frappe.set_user(operator)
		with patch("central.notification.engine.dispatch"):
			impersonate_team_owner(self.team.name, "Testing")

		self.assertFalse(frappe.db.exists("Support Session", {"team": self.team.name}))
		team = next(team for team in my_teams(view_as=self.team.name) if team["name"] == self.team.name)
		self.assertEqual((team["role"], team["is_read_only"]), ("Owner", False))

	def test_a_session_opens_the_console_read_only(self):
		self._open_session()

		self.assertEqual(
			[
				(team["name"], team["is_read_only"], team["support_servers"])
				for team in my_teams(view_as=self.team.name)
			],
			[(self.team.name, True, [])],
		)
		self.assertEqual([member["user"] for member in list_team_members(self.team.name)], [self.owner])
		with self.assertRaises(frappe.PermissionError):
			list_team_members(self.other_team.name)

	def test_desk_reads_team_records_and_session_activity_only(self):
		frappe.set_user(self.support)
		for doc in (self.team, self.site, self.server):
			self.assertTrue(frappe.has_permission(doc.doctype, "read", doc.name), doc.doctype)
			self.assertEqual(frappe.get_list(doc.doctype, {"name": doc.name}, pluck="name"), [doc.name])
			self.assertFalse(frappe.has_permission(doc.doctype, "write", doc.name), doc.doctype)
		team = frappe.get_doc("Team", self.team.name)
		team.apply_fieldlevel_read_permissions()
		self.assertEqual([member.user for member in team.members], [self.owner])
		self.assertEqual(frappe.get_list("Activity Event", {"team": self.team.name}), [])

		self._open_session()
		event = frappe.get_all("Activity Event", {"team": self.team.name}, pluck="name")[0]
		self.assertEqual(
			{row.team for row in frappe.get_list("Activity Event", fields=["team"])}, {self.team.name}
		)
		self.assertTrue(frappe.has_permission("Activity Event", "read", event))
		self.assertFalse(frappe.has_permission("Activity Event", "write", event))

	def test_billing_lookup_needs_a_session_on_the_team(self):
		frappe.set_user(self.support)
		with self.assertRaises(frappe.PermissionError):
			billing_lookup.execute({"team": self.team.name})

		self._open_session()
		billing_lookup.execute({"team": self.team.name})
		with self.assertRaises(frappe.PermissionError):
			billing_lookup.execute({"team": self.other_team.name})

	def test_a_support_operator_reads_only_their_own_sessions(self):
		colleague = ensure_support_operator("support.colleague@example.test")
		self._open_session()
		session = frappe.get_all(
			"Support Session", {"operator": self.support, "team": self.team.name}, pluck="name"
		)[0]

		for user, operators in ((self.support, {self.support}), (colleague, set())):
			frappe.set_user(user)
			self.assertEqual(frappe.has_permission("Support Session", "read", session), bool(operators), user)
			self.assertEqual(set(frappe.get_list("Support Session", pluck="operator")), operators, user)
		self.assertFalse(frappe.has_permission("Support Session", "write", session, user=self.support))

		frappe.set_user(self.owner)
		self.assertFalse(frappe.has_permission("Support Session", "read", session))
		with self.assertRaises(frappe.PermissionError):
			frappe.get_list("Support Session")

	def test_only_the_stored_operator_ends_a_session(self):
		colleague = ensure_support_operator("support.colleague@example.test")
		self._open_session()
		session = frappe.get_last_doc("Support Session", {"operator": self.support, "team": self.team.name})

		frappe.set_user(colleague)
		# A test has no HTTP request, and the method check reads it.
		with patch("frappe.handler.is_valid_http_method"), self.assertRaises(frappe.PermissionError):
			run_doc_method(method="end", docs=frappe.as_json(session.as_dict() | {"operator": colleague}))
		self.assertFalse(frappe.db.get_value("Support Session", session.name, "ended_at"))

	def test_only_an_operator_finds_the_team_that_owns_a_server(self):
		resource_id = self.server.resource_id
		frappe.set_user(self.owner)
		with self.assertRaises(frappe.PermissionError):
			get_server_owner(resource_id)

		frappe.set_user(self.support)
		self.assertEqual(
			get_server_owner(resource_id),
			{"team": self.team.name, "label": self.team.team_name, "is_read_only": True},
		)

		frappe.set_user("Administrator")
		self.assertFalse(get_server_owner(resource_id)["is_read_only"])
		with self.assertRaises(frappe.DoesNotExistError):
			get_server_owner("no-such-server")

	def _open_session(self) -> None:
		frappe.set_user(self.support)
		with patch("central.notification.engine.dispatch"):
			impersonate_team_owner(self.team.name, "Customer asked for help", notify_owner=1)

	def _team(self, name: str):
		return frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": f"{name} {self.suffix}",
				"owner_user": self.owner,
				"members": [{"user": self.owner, "role": "Owner", "status": "Active"}],
			}
		).insert()

	def _server(self):
		return frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": f"support-{self.suffix}",
				"team": self.team.name,
				"region": ensure_atlas_instance(f"support-{self.suffix}"),
				"status": "Running",
			}
		).insert(ignore_permissions=True)

	def _site(self):
		return frappe.get_doc(
			{
				"doctype": "Site",
				"site_name": f"support-{self.suffix}.example.test",
				"team": self.team.name,
				"server": self.server.name,
			}
		).insert(ignore_permissions=True)
