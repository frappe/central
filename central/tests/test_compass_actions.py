import json
from unittest.mock import Mock, call, patch

import frappe
from frappe.flow import ToolContext
from frappe.tests import IntegrationTestCase

from central.api.teams import set_compass_actions
from central.assistant import access, actions, agents, tools
from central.central.doctype.activity_event.compass import is_compass_action
from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine
from central.tests.test_iam import ensure_user
from central.tests.utils import ensure_server

CONSOLE_AGENT = agents.ASSISTANT_FLOW_AGENT


class CompassTestCase(IntegrationTestCase):
	"""Teams, users, servers and sessions for the Compass action tests."""

	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.owner = ensure_user("compass.owner@example.test")
		cls.admin = ensure_user("compass.admin@example.test")
		cls.viewer = ensure_user("compass.viewer@example.test")
		cls.stranger = ensure_user("compass.stranger@example.test")
		cls.team = make_team("Compass A", cls.owner, {cls.admin: "Admin", cls.viewer: "Viewer"})
		cls.other_team = make_team("Compass B", cls.stranger, {})

	def setUp(self):
		frappe.set_user("Administrator")
		frappe.cache.delete_keys("central.assistant.actions:")
		self.enterContext(patch("frappe.db.commit"))
		self.enterContext(patch.object(VirtualMachine, "sync_subscription_on_status_change"))

	def tearDown(self):
		frappe.set_user("Administrator")

	def get_switch(self, team: str) -> int:
		return frappe.db.get_value("Team", team, "compass_actions")

	def turn_on(self, team: str | None = None) -> None:
		team = team or self.team
		frappe.db.set_value("Team", team, "compass_actions", 1)
		self.addCleanup(frappe.db.set_value, "Team", team, "compass_actions", 0)

	def make_session(self, mode: str = "Ask", agent: str | None = None) -> str:
		# A fixture: the test sets approval_mode directly, which a customer cannot.
		return (
			frappe.get_doc({"doctype": "Flow Session", "agent": agent or make_agent(), "approval_mode": mode})
			.insert(ignore_permissions=True)
			.name
		)

	def make_compass_session(self, mode: str = "Ask") -> str:
		return self.make_session(mode, agent=ensure_compass_agent())

	def make_server(self, team: str | None = None, title: str = "E2E Server", **fields) -> str:
		return ensure_server(
			"compass-" + frappe.generate_hash(length=8), team or self.team, title=title, **fields
		)

	def act(self, session: str, operation: str, arguments=None) -> str:
		ctx = ToolContext(session_id=session, agent=CONSOLE_AGENT, user=frappe.session.user)
		return actions.act(operation=operation, arguments=arguments, ctx=ctx)

	def make_subscribed_server(self) -> str:
		server = self.make_server(vcpus=2, memory_megabytes=4096, disk_gigabytes=80)
		# A fixture without hooks: a Subscription's hooks call billing and the region.
		subscription = frappe.get_doc(
			{"doctype": "Subscription", "team": self.team, "server_id": server, "enabled": 1}
		)
		subscription.name = frappe.generate_hash(length=10)
		subscription.db_insert()
		return server

	def offer_plans(self, disk_gigabytes: int = 80) -> Mock:
		row = {
			"plan": "plan-4",
			"title": "Standard 4",
			"currency": "USD",
			"rate": 40,
			"billing_cycle": "Monthly",
		}
		self.enterContext(
			patch(
				"central.billing.catalog.subscriptions.get_plan_shape",
				return_value={"vcpus": 4, "memory_megabytes": 8192, "disk_gigabytes": disk_gigabytes},
			)
		)
		return self.enterContext(
			patch(
				"central.billing.catalog.server_plans.get_server_plans",
				return_value={"plans": {"General": [row]}},
			)
		)

	def resize_endpoint(self) -> list:
		calls = []

		def endpoint(
			team=None, resource_id=None, plan=None, includes=None, sub_category=None, disk_gigabytes=None
		):
			calls.append(
				{"team": team, "resource_id": resource_id, "plan": plan, "disk_gigabytes": disk_gigabytes}
			)
			return {}

		self.enterContext(patch.dict(actions.ACTION_FUNCTIONS, {"servers.resize_server": endpoint}))
		return calls

	def resize_card(self, arguments: dict) -> str:
		return actions.describe_action({"operation": "Resize server", "arguments": arguments})


class TestCompassActions(CompassTestCase):
	def test_the_switch_is_off_by_default(self):
		self.assertEqual(self.get_switch(self.team), 0)

	def test_the_owner_turns_it_on_and_off(self):
		frappe.set_user(self.owner)
		self.assertEqual(set_compass_actions(self.team, True), {"compass_actions": True})
		self.assertEqual(self.get_switch(self.team), 1)

		self.assertEqual(set_compass_actions(self.team, False), {"compass_actions": False})
		self.assertEqual(self.get_switch(self.team), 0)

	def test_an_admin_and_a_viewer_are_refused(self):
		for user in (self.admin, self.viewer):
			frappe.set_user(user)
			with self.subTest(user=user), self.assertRaises(frappe.PermissionError):
				set_compass_actions(self.team, True)

		self.assertEqual(self.get_switch(self.team), 0)

	def test_an_owner_of_another_team_is_refused(self):
		frappe.set_user(self.stranger)
		with self.assertRaises(frappe.PermissionError):
			set_compass_actions(self.team, True)

		self.assertEqual(self.get_switch(self.team), 0)

	def test_the_actions_are_the_pinned_ones(self):
		self.assertEqual(
			tuple(actions.ACTIONS),
			(
				"servers.start_server",
				"servers.stop_server",
				"servers.restart_server",
				"servers.rename_server",
				"servers.resize_server",
				"snapshots.take_snapshot",
				"snapshots.keep_snapshot",
				"snapshots.set_automatic_snapshots",
			),
		)
		self.assertEqual(set(actions.ACTION_FUNCTIONS), set(actions.ACTIONS))

		methods = frappe.allowed_http_methods_for_whitelisted_func
		for operation, function in actions.ACTION_FUNCTIONS.items():
			self.assertTrue(function.is_public_api, operation)
			self.assertIn("POST", methods[function], operation)
			self.assertNotIn("GET", methods[function], operation)
			self.assertTrue(tools.is_plain_function(function), operation)

		for never in (
			"servers.terminate_server",
			"servers.create_server",
			"servers.set_termination_protection",
			"servers.set_server_public_ip",
			"servers.set_server_ipv4_internet",
			"servers.update_server_firewall",
			"snapshots.delete_snapshots",
			"firewall_rulesets.delete_firewall_ruleset",
			"firewall_rulesets.save_firewall_ruleset",
			"ssh_keys.create_team_ssh_key",
			"ssh_keys.rotate_team_ssh_key",
			"ssh_keys.delete_team_ssh_key",
			"servers.set_server_ssh_keys",
			"firewall_rulesets.set_server_firewall_rulesets",
		):
			self.assertNotIn(never, actions.ACTIONS)

		self.assertIn("Unknown change", self.act("test", "Terminate server", {}))

	def test_with_the_switch_off_act_refuses_and_calls_nothing(self):
		server = self.make_server()
		session = self.make_session()
		endpoint = Mock()
		frappe.set_user(self.owner)

		with patch.dict(actions.ACTION_FUNCTIONS, {"servers.restart_server": endpoint}):
			result = self.act(session, "Restart server", {"resource_id": server})

		self.assertIn("has not turned on changes by Compass", result)
		endpoint.assert_not_called()
		ctx = ToolContext(session_id=session, agent=CONSOLE_AGENT, user=self.owner)
		self.assertIn("has not turned on", actions.list_actions(team=self.team, ctx=ctx)["error"])
		self.assertIn("Unknown team", actions.list_actions(team="Compass A", ctx=ctx)["error"])
		self.assertIn("Restart server", [action["operation"] for action in actions.list_actions(ctx=ctx)])

	def test_a_session_that_does_not_ask_refuses(self):
		self.turn_on()
		server = self.make_server()
		frappe.set_user(self.owner)

		for mode in ("Auto", "Auto-approve"):
			session = self.make_session(mode)
			endpoint = Mock()
			with (
				self.subTest(mode=mode),
				patch.dict(actions.ACTION_FUNCTIONS, {"servers.restart_server": endpoint}),
			):
				result = self.act(session, "Restart server", {"resource_id": server})

			self.assertIn("after you approve it in the chat", result)
			endpoint.assert_not_called()

	def test_a_server_of_another_team_is_refused(self):
		self.turn_on(self.other_team)
		other_server = self.make_server(self.other_team, title="Hidden server")
		session = self.make_session()
		frappe.set_user(self.owner)

		result = self.act(session, "Restart server", {"resource_id": other_server})
		self.assertIn("could not find that resource", result)

		card = actions.describe_action(
			{"operation": "Restart server", "arguments": {"resource_id": other_server}}
		)
		self.assertEqual(card, "Unknown change. Deny this request.")
		self.assertNotIn("Hidden server", card)

	def test_a_viewer_gets_the_endpoints_permission_failure(self):
		self.turn_on()
		server = self.make_server()
		session = self.make_session()
		frappe.set_user(self.viewer)

		result = self.act(session, "Restart server", {"resource_id": server})
		self.assertTrue(result.startswith("The change failed:"), result)

	def test_a_change_calls_the_endpoint_once_with_cleaned_arguments(self):
		self.turn_on()
		server = self.make_server()
		session = self.make_session()
		calls = []

		def endpoint(team=None, resource_id=None):
			calls.append({"team": team, "resource_id": resource_id})
			return {"queued": True}

		frappe.set_user(self.owner)

		with patch.dict(actions.ACTION_FUNCTIONS, {"servers.restart_server": endpoint}):
			result = self.act(
				session,
				"Restart server",
				{"resource_id": server, "team": self.other_team, "title": "ignored"},
			)

		self.assertEqual(json.loads(result), {"queued": True})
		self.assertEqual(calls, [{"team": self.team, "resource_id": server}])

	def test_a_user_makes_a_limited_number_of_changes_an_hour(self):
		self.turn_on()
		server = self.make_server()
		session = self.make_session()
		calls = []

		def endpoint(team=None, resource_id=None):
			calls.append(resource_id)
			return {}

		frappe.set_user(self.owner)

		with patch.dict(actions.ACTION_FUNCTIONS, {"servers.restart_server": endpoint}):
			for _ in range(actions.MAX_ACTIONS_PER_HOUR):
				self.act(session, "Restart server", {"resource_id": server})
			result = self.act(session, "Restart server", {"resource_id": server})

		self.assertIn("most changes it allows in an hour", result)
		self.assertEqual(len(calls), actions.MAX_ACTIONS_PER_HOUR)

	def test_a_compass_chat_is_created_asking(self):
		session = frappe.get_doc("Flow Session", self.make_compass_session())

		with patch("frappe.flow.api.api.new_session", return_value=session) as new_session:
			access.create_session(agent=CONSOLE_AGENT, approval_mode="Auto-approve")

		self.assertEqual(
			new_session.call_args, call(CONSOLE_AGENT, model=None, title=None, approval_mode="Ask")
		)

	def test_a_chat_with_another_agent_keeps_its_mode(self):
		agent = make_agent()
		session = frappe.get_doc("Flow Session", self.make_session(agent=agent))

		with patch("frappe.flow.api.api.new_session", return_value=session) as new_session:
			access.create_session(agent=agent, approval_mode="Auto-approve")

		self.assertEqual(
			new_session.call_args, call(agent, model=None, title=None, approval_mode="Auto-approve")
		)

		with patch("frappe.flow.api.api.new_session", return_value=session) as new_session:
			access.create_session(approval_mode="Auto")

		self.assertEqual(new_session.call_args, call(None, model=None, title=None, approval_mode="Auto"))

	def test_a_compass_chat_refuses_any_mode_but_ask(self):
		session = self.make_compass_session()

		with patch.object(
			access.flow_api, "set_approval_mode", return_value={"approval_mode": "Ask"}
		) as set_mode:
			self.assertEqual(access.set_approval_mode(session, "Ask"), {"approval_mode": "Ask"})
			for mode in ("Auto", "Auto-approve"):
				with self.subTest(mode=mode), self.assertRaises(frappe.PermissionError):
					access.set_approval_mode(session, mode)

		self.assertEqual(set_mode.call_args_list, [call(session, "Ask")])
		self.assertEqual(frappe.db.get_value("Flow Session", session, "approval_mode"), "Ask")

	def test_another_agents_chat_can_change_its_mode(self):
		session = self.make_session(agent=make_agent())

		with patch.object(
			access.flow_api, "set_approval_mode", return_value={"approval_mode": "Auto"}
		) as set_mode:
			self.assertEqual(access.set_approval_mode(session, "Auto"), {"approval_mode": "Auto"})

		set_mode.assert_called_once_with(session, "Auto")

	def test_the_approval_overrides_are_on_both_paths(self):
		overrides = frappe.get_hooks("override_whitelisted_methods")
		for name in ("create_session", "set_approval_mode"):
			for path in (f"frappe.flow.api.{name}", f"frappe.flow.api.api.{name}"):
				self.assertEqual(overrides[path][-1], f"central.assistant.access.{name}")

	def test_a_change_written_in_the_request_is_marked(self):
		self.turn_on()
		server = self.make_server()
		session = self.make_session()
		frappe.set_user(self.owner)

		with patch.object(frappe, "in_test", False):
			result = self.act(
				session, "Rename server", {"resource_id": server, "title": "Renamed by Compass"}
			)

		self.assertEqual(json.loads(result), {"title": "Renamed by Compass"})
		event = frappe.get_last_doc("Activity Event", filters={"event": "server.renamed"})
		self.assertEqual(
			frappe.parse_json(event.details),
			[
				{"label": "Server name", "from": "E2E Server", "to": "Renamed by Compass"},
				{"label": "Via", "from": None, "to": "Compass"},
			],
		)

	def test_a_change_made_in_the_console_is_not_marked(self):
		server = self.make_server()
		rename = actions.ACTION_FUNCTIONS["servers.rename_server"]
		frappe.set_user(self.owner)

		with patch.object(frappe, "in_test", False):
			rename(team=self.team, resource_id=server, title="Renamed in the console")

		event = frappe.get_last_doc("Activity Event", filters={"event": "server.renamed"})
		self.assertEqual(
			frappe.parse_json(event.details),
			[{"label": "Server name", "from": "E2E Server", "to": "Renamed in the console"}],
		)

	@patch("frappe.enqueue")
	def test_a_change_written_after_the_request_is_marked_when_it_finishes(self, enqueue):
		self.turn_on()
		server = self.make_server(atlas_vm_id="vm-compass")
		session = self.make_session()
		frappe.set_user(self.owner)

		result = self.act(session, "Restart server", {"resource_id": server})
		action = frappe.get_last_doc("Resource Action", filters={"server": server})
		self.assertEqual(json.loads(result)["status"], "Queued")
		self.assertTrue(is_compass_action(action.name))

		action.set_status("Succeeded")

		event = frappe.get_last_doc("Activity Event", filters={"event": "server.restarted"})
		self.assertEqual((event.actor, event.status), (self.owner, "Succeeded"))
		self.assertEqual(
			frappe.parse_json(event.details),
			[{"label": "Via", "from": None, "to": "Compass"}],
		)

	def test_act_refuses_a_resize_the_card_refuses(self):
		self.turn_on()
		server = self.make_subscribed_server()
		session = self.make_session()
		self.offer_plans()
		calls = self.resize_endpoint()
		frappe.set_user(self.owner)

		for arguments in (
			{"resource_id": server, "plan": "plan-4", "disk_gigabytes": 500},
			{"resource_id": server, "plan": "plan-64"},
		):
			result = self.act(session, "Resize server", arguments)
			self.assertTrue(result.startswith("The change failed:"), result)
		# A refused resize does not use up the server's hour.
		self.act(session, "Resize server", {"resource_id": server, "plan": "plan-4"})

		self.assertEqual(
			calls, [{"team": self.team, "resource_id": server, "plan": "plan-4", "disk_gigabytes": None}]
		)

	def test_act_refuses_a_plan_that_changes_the_disk(self):
		self.turn_on()
		server = self.make_subscribed_server()
		session = self.make_session()
		self.offer_plans(disk_gigabytes=160)
		calls = self.resize_endpoint()
		frappe.set_user(self.owner)

		result = self.act(session, "Resize server", {"resource_id": server, "plan": "plan-4"})

		self.assertIn("changes the disk size", result)
		self.assertEqual(calls, [])

	def test_a_server_is_resized_at_most_once_an_hour(self):
		self.turn_on()
		server = self.make_subscribed_server()
		session = self.make_session()
		self.offer_plans()
		calls = self.resize_endpoint()
		frappe.set_user(self.owner)

		self.act(session, "Resize server", {"resource_id": server, "plan": "plan-4"})
		result = self.act(session, "Resize server", {"resource_id": server, "plan": "plan-4"})

		self.assertIn("already made this change to this server this hour", result)
		self.assertEqual(len(calls), 1)


def make_agent(title: str | None = None, *, app: str | None = None) -> str:
	hash = frappe.generate_hash(length=8)
	# Fixtures: only an operator creates Flow Models and Agents.
	model = frappe.get_doc(
		{
			"doctype": "Flow Model",
			"title": f"Compass test model {hash}",
			"model_id": "openai/gpt-4o-mini",
		}
	).insert(ignore_permissions=True)
	agent = frappe.get_doc(
		{
			"doctype": "Flow Agent",
			"title": title or f"Compass test agent {hash}",
			"app": app,
			"model": model.name,
			"instructions": "Test agent.",
			"is_system_generated": 1,
		}
	).insert(ignore_permissions=True)
	return agent.name


def ensure_compass_agent() -> str:
	"""The console assistant's Flow Agent, as the app row Central ships."""
	if not frappe.db.exists("Flow Agent", agents.ASSISTANT_FLOW_AGENT):
		make_agent(agents.ASSISTANT_FLOW_AGENT, app="central")

	return agents.ASSISTANT_FLOW_AGENT


def make_team(team_name: str, owner: str, members: dict[str, str]) -> str:
	rows = [{"user": user, "role": role, "status": "Active"} for user, role in members.items()]
	rows.append({"user": owner, "role": "Owner", "status": "Active"})
	team = {"doctype": "Team", "team_name": team_name, "owner_user": owner, "members": rows}
	return frappe.get_doc(team).insert().name
