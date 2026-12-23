import importlib
import json
import pkgutil
import re
from pathlib import Path
from unittest.mock import patch

import frappe
import frappe.flow
from frappe.flow import ToolContext
from frappe.flow.assistant.assistant import ASSISTANT_AGENT_NAME, sync_builtin_assistant
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request

from central.assistant import access, agents, reads, tools
from central.identity.api_access import COMPASS_FLOW_METHODS
from central.investigator.agents import get_agents as investigator_agents
from central.tests.test_iam import ensure_user

INVESTIGATOR = "central/Central Investigator"
CONSOLE_AGENT = f"central/{agents.ASSISTANT_AGENT}"
# A new customer Flow endpoint fails test_flow_endpoints_are_the_reviewed_ones until it is checked.
REVIEWED_FLOW_ENDPOINTS = {
	"frappe.flow.api.api.abort",
	"frappe.flow.api.api.attach_file",
	"frappe.flow.api.api.boot",
	"frappe.flow.api.api.cancel_pending",
	"frappe.flow.api.api.cleanup_attachments",
	"frappe.flow.api.api.compact",
	"frappe.flow.api.api.create_session",
	"frappe.flow.api.api.delete_session",
	"frappe.flow.api.api.entries",
	"frappe.flow.api.api.find_users",
	"frappe.flow.api.api.is_enabled",
	"frappe.flow.api.api.list_sessions",
	"frappe.flow.api.api.list_shares",
	"frappe.flow.api.api.resume",
	"frappe.flow.api.api.rewind",
	"frappe.flow.api.api.run",
	"frappe.flow.api.api.save_secret",
	"frappe.flow.api.api.screen_result",
	"frappe.flow.api.api.session",
	"frappe.flow.api.api.set_approval_mode",
	"frappe.flow.api.api.set_general_access",
	"frappe.flow.api.api.set_model",
	"frappe.flow.api.api.set_prefs",
	"frappe.flow.api.api.set_title",
	"frappe.flow.api.api.share_session",
	"frappe.flow.api.api.skills",
	"frappe.flow.api.api.submit_feedback",
	"frappe.flow.api.api.sync_session",
	"frappe.flow.api.api.system_prompt",
	"frappe.flow.api.api.unshare_session",
	"frappe.flow.api.guest.can_stream",
	"frappe.flow.api.guest.entries",
	"frappe.flow.api.guest.send",
	"frappe.flow.api.guest.start",
	"frappe.flow.api.setup.add_model",
	"frappe.flow.api.setup.connect",
	"frappe.flow.api.setup.remove_provider",
	"frappe.flow.api.setup.services",
	"frappe.flow.api.setup.setup_options",
	"frappe.flow.api.setup.use_site_key",
	"frappe.flow.daemon.callback.callback",
	"frappe.flow.doctype.flow_knowledge_source.flow_knowledge_source.reconcile",
	"frappe.flow.doctype.flow_knowledge_source.flow_knowledge_source.resync",
	"frappe.flow.doctype.flow_model.flow_model.get_provider_models",
	"frappe.flow.doctype.flow_model.flow_model.test_connection",
	"frappe.flow.doctype.flow_tool.flow_tool.unavailable_tools",
}


class TestAssistant(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		cls.owner = ensure_user("assistant.owner@example.test")
		cls.viewer = ensure_user("assistant.viewer@example.test")
		cls.stranger = ensure_user("assistant.stranger@example.test")
		cls.team = make_team("Assistant A", cls.owner, {cls.viewer: "Viewer"})
		cls.other_team = make_team("Assistant B", cls.stranger, {})

	def tearDown(self):
		frappe.set_user("Administrator")

	def read(self, operation: str, arguments=None) -> str:
		ctx = ToolContext(session_id="test", agent=CONSOLE_AGENT, user=frappe.session.user)
		return tools.read(operation=operation, arguments=arguments, ctx=ctx)

	def test_only_public_read_only_functions_and_the_reviewed_reads_are_operations(self):
		methods = frappe.allowed_http_methods_for_whitelisted_func
		for operation, function in tools.OPERATIONS.items():
			if operation not in reads.EXTRA_READS:
				self.assertTrue(function.is_public_api, operation)
				self.assertNotIn("POST", methods[function], operation)
		self.assertEqual(
			set(reads.EXTRA_READS),
			{
				"billing.get_forecast",
				"billing.list_invoices",
				"billing.get_next_payment",
				"billing.get_spend_history",
				"billing.get_cycle_costs",
				"sites.get_site",
				"support.list_tickets",
				"server_backups.list_backups",
				"teams.list_team_members",
				"wireguard.list_wireguard_devices",
			},
		)
		self.assertIn("servers.registry", tools.OPERATIONS)
		self.assertNotIn("servers.restart_server", tools.OPERATIONS)

		with patch("frappe.get_attr") as get_attr:
			for name in ("servers.restart_server", "frappe.client.delete", "os.system"):
				answer = self.read(name)
				self.assertTrue(answer.startswith("Unknown read"), name)
				self.assertIn("Servers and sites", answer)
				self.assertNotIn("servers.registry", answer)
		get_attr.assert_not_called()

	def test_the_model_sees_each_read_by_a_plain_name_only(self):
		self.assertEqual(set(reads.READ_LABELS), set(tools.OPERATIONS))
		self.assertEqual(len(set(reads.READ_LABELS.values())), len(reads.READ_LABELS))

		ctx = ToolContext(session_id="test", agent=CONSOLE_AGENT, user=self.viewer)
		text = json.dumps(tools.list_reads(ctx=ctx))
		for operation in tools.OPERATIONS:
			self.assertNotIn(operation, text)

	def test_billing_backups_and_wireguard_need_their_capability(self):
		frappe.set_user(self.owner)
		self.assertIsInstance(json.loads(self.read("Invoices", {"team": self.team})), list)

		for user, team in ((self.viewer, self.team), (self.owner, self.other_team)):
			frappe.set_user(user)
			for name in ("Bill forecast", "Invoices", "Spend history", "WireGuard devices"):
				with self.subTest(user=user, team=team, name=name):
					self.assertTrue(self.read(name, {"team": team}).startswith("The read failed"))

	def test_a_read_runs_as_the_user_and_stays_in_their_teams(self):
		frappe.set_user(self.viewer)
		self.assertIsInstance(json.loads(self.read("Servers and sites", {"team": self.team})), (dict, list))

		denied = self.read("Servers and sites", {"team": self.other_team})
		self.assertTrue(denied.startswith("The read failed"), denied)
		self.assertEqual(frappe.session.user, self.viewer)
		self.assertFalse(frappe.local.message_log)

	def test_arguments_are_cleaned_before_the_call(self):
		def takes_server(team: str, server: str | None = None):
			return server

		cleaned = tools.clean_arguments(takes_server, {"team": "A", "bogus": 1})
		self.assertEqual(cleaned, {"team": "A"})
		for bad in ({"team": ["a"]}, {"team": {"a": 1}}, {"team": "x" * 201}, {}, "not an object"):
			with self.subTest(bad=bad), self.assertRaises(frappe.ValidationError):
				tools.clean_arguments(takes_server, bad)

	def test_a_write_made_by_a_read_is_rolled_back(self):
		def writes(team: str):
			frappe.db.set_value("Team", team, "team_name", "Renamed by a read")
			return {"ok": True}

		before = frappe.db.get_value("Team", self.team, "team_name")
		with patch.dict(tools.OPERATIONS, {"servers.registry": writes}):
			text = self.read("Servers and sites", {"team": self.team})
		self.assertEqual(json.loads(text), {"ok": True})
		self.assertEqual(frappe.db.get_value("Team", self.team, "team_name"), before)

	def test_a_read_that_ends_the_transaction_still_answers(self):
		def ends_transaction(team: str):
			frappe.db.release_savepoint(tools.READ_SAVEPOINT)
			return {"ok": True}

		rollback = frappe.db.rollback
		full_rollbacks = []

		def fake_rollback(save_point=None, **kwargs):
			if save_point:
				return rollback(save_point=save_point, **kwargs)
			full_rollbacks.append(kwargs)

		with (
			patch.dict(tools.OPERATIONS, {"billing.get_forecast": ends_transaction}),
			patch.object(frappe.db, "rollback", fake_rollback),
		):
			text = self.read("Bill forecast", {"team": self.team})
		self.assertEqual(json.loads(text), {"ok": True})
		self.assertEqual(full_rollbacks, [{}])

	def test_the_docs_give_the_page_and_where_to_open_it(self):
		ctx = ToolContext(session_id="test", agent=CONSOLE_AGENT, user=self.viewer)
		page = tools.read_docs(topic="help me add wireguard to my server", ctx=ctx)
		self.assertEqual(page["docs"], "https://docs.frappe.io/cloud/new/servers/wireguard")
		self.assertEqual(
			page["links"],
			"[Read the guide](https://docs.frappe.io/cloud/new/servers/wireguard)"
			" · [Open in console](/dashboard/settings/wireguard)",
		)
		self.assertIn("Add device", page["text"])
		self.assertNotIn("console:", page["text"])
		self.assertIn("error", tools.read_docs(topic="zzqx", ctx=ctx))

	def test_every_console_link_is_a_console_route(self):
		router = Path(frappe.get_app_source_path("central"), "dashboard/src/router/index.ts").read_text()
		routes = []
		for path in re.findall(r"path: '([^']*)'", router):
			pattern = re.sub(r"/:\w+\(([^)]*)\)\?", r"(?:/(\1))?", path.lstrip("/"))
			pattern = re.sub(r"/:\w+\?", r"(?:/[^/]+)?", pattern)
			routes.append(re.compile(re.sub(r":\w+", r"[^/]+", pattern)))

		for page in tools.get_doc_pages().values():
			if console := page["console"]:
				path = console.removeprefix(tools.CONSOLE_PATH).lstrip("/").replace(":server", "vm-1")
				with self.subTest(console=console):
					self.assertTrue(any(route.fullmatch(path) for route in routes))

	def test_a_customer_gets_the_console_agent_and_not_staff_agents(self):
		frappe.get_doc(
			{
				"doctype": "Flow Model",
				"title": "Assistant Test Model",
				"model_id": "openai/gpt-4o-mini",
				"enabled": 1,
			}
		).insert()
		sync_builtin_assistant()
		# Knowledge bases need an embedding model; the roles do not depend on them.
		with patch("central.investigator.agents.get_knowledge_bases", return_value=[]):
			for agent in [*investigator_agents(), *agents.get_agents()]:
				agent.sync()
		access.setup_customer_access()
		compass = frappe.db.get_value(
			"Flow Agent", CONSOLE_AGENT, ["max_iterations", "instructions"], as_dict=True
		)
		self.assertEqual(compass.max_iterations, agents.MAX_ITERATIONS)
		self.assertIn(agents.OUT_OF_SCOPE_REPLY, compass.instructions)

		frappe.set_user(self.viewer)
		self.assertTrue(frappe.has_permission("Flow Session", "create"))
		self.assertFalse(frappe.has_permission("Flow Trigger", "create"))
		self.assertTrue(frappe.has_permission("Flow Agent", "read", CONSOLE_AGENT))
		for agent in (ASSISTANT_AGENT_NAME, INVESTIGATOR):
			self.assertFalse(frappe.has_permission("Flow Agent", "read", agent), agent)
		self.assertEqual(frappe.db.get_value("User", self.viewer, "user_type"), "Website User")

	def test_a_customer_may_chat_but_not_search_users_or_share_a_chat(self):
		frappe.set_user(self.viewer)
		for method in (*COMPASS_FLOW_METHODS, "central.assistant.page.set_page"):
			with self.subTest(method=method):
				frappe.is_whitelisted(frappe.get_attr(frappe.override_whitelisted_method(method)))

		for name in ("find_users", "share_session", "set_general_access"):
			for path in (f"frappe.flow.api.{name}", f"frappe.flow.api.api.{name}"):
				method = frappe.get_attr(frappe.override_whitelisted_method(path))
				with self.subTest(path=path), self.assertRaises(frappe.PermissionError):
					frappe.is_whitelisted(method)

		for call in (
			lambda: access.find_users("a"),
			lambda: access.share_session("any", self.stranger),
			lambda: access.set_general_access("any", "Everyone"),
		):
			with self.subTest(call=call), self.assertRaises(frappe.PermissionError):
				call()

		frappe.set_user("Administrator")
		self.assertIsInstance(access.find_users("a"), list)

	def test_a_user_sends_a_limited_number_of_messages_an_hour(self):
		self.assertEqual(
			frappe.get_hooks("override_whitelisted_methods")["frappe.flow.api.run"][-1],
			"central.assistant.access.run",
		)
		frappe.set_user(self.viewer)
		frappe.cache.delete_keys(f"rl:central.assistant.access.run:{self.viewer}")
		with patch.object(access.flow_api, "run", return_value={}) as flow_run:
			for _ in range(access.MESSAGES_PER_HOUR):
				set_request(method="POST", path="/api/method/frappe.flow.api.run")
				access.run("session", "hello")
			set_request(method="POST", path="/api/method/frappe.flow.api.run")
			with self.assertRaises(frappe.RateLimitExceededError):
				access.run("session", "hello")

		self.assertEqual(flow_run.call_count, access.MESSAGES_PER_HOUR)

	def test_flow_endpoints_are_the_reviewed_ones(self):
		for module in pkgutil.walk_packages(frappe.flow.__path__, "frappe.flow."):
			if "test" not in module.name:
				importlib.import_module(module.name)

		endpoints = {
			f"{function.__module__}.{function.__qualname__.rsplit('.', 1)[-1]}"
			for function in frappe.whitelisted
			if function.__module__.startswith("frappe.flow.")
		}
		self.assertEqual(endpoints, REVIEWED_FLOW_ENDPOINTS)

	def test_the_console_loads_flow_only_for_a_user_who_may_chat(self):
		with patch("central.assistant.agents.is_enabled", return_value=True):
			self.assertIn("flow_launcher", agents.get_flow_launcher()["src"])
			with patch.object(frappe, "has_permission", return_value=False):
				self.assertIsNone(agents.get_flow_launcher())
		with patch("central.assistant.agents.is_enabled", return_value=False):
			self.assertIsNone(agents.get_flow_launcher())


def make_team(team_name: str, owner: str, members: dict[str, str]) -> str:
	rows = [{"user": user, "role": role, "status": "Active"} for user, role in members.items()]
	rows.append({"user": owner, "role": "Owner", "status": "Active"})
	team = {"doctype": "Team", "team_name": team_name, "owner_user": owner, "members": rows}
	return frappe.get_doc(team).insert().name
