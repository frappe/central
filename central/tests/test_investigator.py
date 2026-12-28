import time
from unittest.mock import Mock, patch

import frappe
import requests
from frappe.auth import set_agent
from frappe.flow import ToolContext
from frappe.flow.daemon.callback import _requires_confirmation
from frappe.tests import IntegrationTestCase, UnitTestCase

from central.investigator.access import read_write_key
from central.investigator.actions import call_central_api, run_desk_action, switch_to_read_write
from central.investigator.records import read_records, run_report
from central.investigator.scope import _asks_key, _server_key, get_session_server
from central.investigator.scrub import scrub
from central.investigator.tools import (
	get_performance_snapshot,
	get_region_investigation,
	get_region_investigation_status,
	run_database_query,
	send_infra_message_to_raven,
	send_pilot_read_request,
	send_pilot_write_request,
	start_region_investigation,
)
from central.tests.test_iam import ensure_user
from central.tests.utils import ensure_server

OPERATOR = ToolContext(session_id="test", agent="Central Investigator", user="Administrator")


class TestScrub(UnitTestCase):
	def test_long_text_without_spaces_is_scrubbed_quickly(self):
		started = time.monotonic()
		result = scrub("x" * 20000 + " --password=hunter22")

		self.assertLess(time.monotonic() - started, 2)
		self.assertNotIn("hunter22", result)


class InvestigatorTestCase(IntegrationTestCase):
	"""A session with two servers of two teams. `needs_card` asks as Flow does before a call."""

	def setUp(self):
		self.forget_session()
		self.addCleanup(self.forget_session)
		self.team = self.make_team("Investigated Team", "investigated@example.test")
		self.other_team = self.make_team("Unrelated Team", "unrelated@example.test")
		ensure_server("vm-1", self.team, title="Shop")
		ensure_server("vm-2", self.other_team, title="Bank")

	def make_team(self, team_name, owner) -> str:
		team = frappe.get_doc({"doctype": "Team", "team_name": team_name, "owner_user": ensure_user(owner)})
		return team.insert(ignore_permissions=True).name

	def forget_session(self):
		frappe.cache.delete(_server_key(OPERATOR.session_id))
		frappe.cache.delete_value(_asks_key(OPERATOR.session_id))

	def needs_card(self, tool, **arguments) -> bool:
		with patch.dict(frappe.session, data=frappe._dict()):
			set_agent(OPERATOR.agent, "Flow", "Flow Session", OPERATOR.session_id)
			return _requires_confirmation(tool, arguments)

	def open_server(self, server="vm-1"):
		"""The first Pilot call of the session, approved by the user."""
		self.assertTrue(self.needs_card(send_pilot_read_request, server=server, path="health"))
		with patch("central.investigator.tools.read_pilot", return_value={}):
			send_pilot_read_request(server=server, path="health", ctx=OPERATOR)


class TestReadPilotApi(InvestigatorTestCase):
	def setUp(self):
		super().setUp()
		self.open_server()

	def test_reads_an_allowed_path_and_scrubs_the_result(self):
		with patch(
			"central.investigator.tools.read_pilot", return_value={"db_password": "x", "status": "ok"}
		) as read:
			result = send_pilot_read_request(
				server="vm-1", path="/api/v1/tasks", params={"status": "failed"}, ctx=OPERATOR
			)

		read.assert_called_once_with("vm-1", "/api/v1/tasks", {"status": "failed"})
		self.assertEqual(result["data"], {"db_password": "[REDACTED]", "status": "ok"})
		self.assertEqual(result["server"], "vm-1")
		self.assertIn("Untrusted", result["notice"])

	def test_scrubs_text_output_before_it_keeps_the_end(self):
		# The last 20000 characters start inside the secret: "rd=hunter22 ...".
		output = "x" * 30000 + " --password=hunter22 " + "y" * (20000 - len("rd=hunter22 "))
		with patch("central.investigator.tools.read_pilot", return_value=output):
			result = send_pilot_read_request(server="vm-1", path="tasks/abc-1/output/content", ctx=OPERATOR)

		self.assertNotIn("hunter22", result["data"])
		self.assertEqual(len(result["data"]), 20000)

	def test_returns_an_error_status_as_untrusted_data(self):
		error = requests.HTTPError("500 Server Error: text from the server")
		with patch("central.investigator.tools.read_pilot", side_effect=error):
			result = send_pilot_read_request(server="vm-1", path="health", ctx=OPERATOR)

		self.assertIn("Untrusted", result["notice"])
		self.assertEqual(result["data"], {"error": str(error)})

	def test_refuses_paths_that_return_secrets_or_files(self):
		for path in (
			"sites/site.local/configuration",
			"sites/site.local/backups/20261028/download-links",
			"sites/site.local/central/frappe.client.get",
			"editor/file",
			"sites/../editor/file",
			"sites/site.local/backups/20261028/files/database/content",
			"settings",
		):
			with self.subTest(path=path), patch("central.investigator.tools.read_pilot") as read:
				with self.assertRaises(frappe.PermissionError):
					send_pilot_read_request(server="vm-1", path=path, ctx=OPERATOR)
				read.assert_not_called()

	def test_refuses_a_user_who_is_not_an_operator(self):
		user = ensure_user("investigator.member@example.test")
		context = ToolContext(session_id="test", agent="Central Investigator", user=user)

		with patch("central.investigator.tools.read_pilot") as read:
			with self.assertRaises(frappe.PermissionError):
				send_pilot_read_request(server="vm-1", path="health", ctx=context)
			read.assert_not_called()


class TestPerformanceReads(InvestigatorTestCase):
	def setUp(self):
		super().setUp()
		self.open_server()

	def test_keeps_performance_data_exact(self):
		processlist = [{"info": "SELECT * FROM tabUser WHERE api_key = 'abc'", "time": 42}]
		with patch("central.investigator.tools.read_pilot", return_value=processlist):
			result = send_pilot_read_request(server="vm-1", path="database/processlist", ctx=OPERATOR)

		self.assertEqual(result["data"], processlist)

	def test_snapshot_keeps_reading_after_one_path_fails(self):
		def read(server, path, params):
			if path.endswith("lockwaits"):
				raise ConnectionError("lockwaits unavailable")
			return {"path": path}

		with patch("central.investigator.tools.read_pilot", side_effect=read):
			result = get_performance_snapshot(server="vm-1", site="site.local", ctx=OPERATOR)

		self.assertIn("Untrusted", result["notice"])
		snapshot = result["data"]

		self.assertEqual(snapshot["database/lockwaits"], {"error": "lockwaits unavailable"})
		self.assertEqual(
			snapshot["sites/site.local/monitoring"], {"path": "/api/v1/sites/site.local/monitoring"}
		)
		self.assertIn("database/performance-report/full_table_scan_queries", snapshot)

	def test_runs_a_select_read_only_with_a_time_limit(self):
		with patch("central.investigator.tools.write_pilot", return_value={"rows": []}) as write:
			run_database_query(
				server="vm-1", site="site.local", query="SELECT name FROM tabToDo;", ctx=OPERATOR
			)

		write.assert_called_once_with(
			"vm-1",
			"POST",
			"/api/v1/database/queries",
			{
				"site": "site.local",
				"query": "SET STATEMENT max_statement_time=10 FOR SELECT name FROM tabToDo",
				"read_only": True,
			},
		)

	def test_refuses_a_query_that_can_change_data_or_read_passwords(self):
		for query in (
			"DROP TABLE tabToDo",
			"UPDATE tabToDo SET status = 'Closed'",
			"SELECT 1; DROP TABLE tabToDo",
			"SELECT * FROM tabToDo INTO OUTFILE '/tmp/x'",
			"SELECT * FROM __Auth",
		):
			with self.subTest(query=query), patch("central.investigator.tools.write_pilot") as write:
				with self.assertRaises(frappe.PermissionError):
					run_database_query(server="vm-1", site="site.local", query=query, ctx=OPERATOR)
				write.assert_not_called()


class TestSessionServer(InvestigatorTestCase):
	def test_asks_once_for_the_server_of_the_session(self):
		self.open_server()

		self.assertEqual(get_session_server(OPERATOR.session_id), "vm-1")
		self.assertFalse(self.needs_card(send_pilot_read_request, server="vm-1", path="tasks"))
		self.assertFalse(self.needs_card(get_performance_snapshot, server="vm-1", site="site.local"))

	def test_asks_for_each_call_to_another_server(self):
		self.open_server()
		for _attempt in range(2):
			self.assertTrue(self.needs_card(send_pilot_read_request, server="vm-2", path="tasks"))
			self.assertTrue(self.needs_card(get_performance_snapshot, server="vm-2"))
			with patch("central.investigator.tools.read_pilot", return_value={}):
				send_pilot_read_request(server="vm-2", path="tasks", ctx=OPERATOR)

		self.assertEqual(get_session_server(OPERATOR.session_id), "vm-1")

	def test_asks_before_model_text_goes_to_the_same_server(self):
		self.open_server()
		self.assertTrue(self.needs_card(run_database_query, server="vm-1", site="s", query="SELECT 1"))

		for params in (
			{"q": "text"},
			{"search": "text"},
			{"status": "text"},
			{"lines": "text"},
			{"lines": 5551234567},
			{"status": ["failed", "text"]},
			{"text": 1},
		):
			with self.subTest(params=params):
				self.assertTrue(
					self.needs_card(send_pilot_read_request, server="vm-1", path="tasks", params=params)
				)
		for params in (None, {"status": "failed"}, {"lines": 500, "search": "Traceback"}, {"window": "1h"}):
			with self.subTest(params=params):
				self.assertFalse(
					self.needs_card(send_pilot_read_request, server="vm-1", path="tasks", params=params)
				)

	def test_a_person_answers_the_card_and_it_names_the_server_and_the_team(self):
		calls = (
			(send_pilot_read_request, {"server": "vm-2", "path": "tasks"}),
			(get_performance_snapshot, {"server": "vm-2"}),
			(run_database_query, {"server": "vm-2", "site": "s", "query": "SELECT 1"}),
			(send_pilot_write_request, {"server": "vm-2", "method": "POST", "path": "tasks"}),
			(run_desk_action, {"doctype": "Virtual Machine", "name": "vm-2", "method": "sync_state"}),
			(call_central_api, {"method": "restart_server", "args": {"resource_id": "vm-2"}}),
			(call_central_api, {"method": "update_server_firewall", "args": {"resource_ids": ["vm-2"]}}),
		)
		for tool, arguments in calls:
			with self.subTest(tool=tool.name):
				prompt = tool.confirm_prompt(arguments)
				self.assertIn(f"Bank (vm-2) of team Unrelated Team ({self.other_team})", prompt)

		for tool in (
			send_pilot_read_request,
			get_performance_snapshot,
			run_database_query,
			read_records,
			run_report,
		):
			self.assertTrue(tool.needs_user, tool.name)

	def test_a_prompt_for_an_unknown_server_does_not_fail(self):
		for server in (None, "no-such-server", {"name": "vm-1"}):
			with self.subTest(server=server):
				self.assertIn(
					"not a server in Central", get_performance_snapshot.confirm_prompt({"server": server})
				)

	def test_a_session_that_never_asked_cannot_read(self):
		with patch("central.investigator.tools.read_pilot") as read:
			with self.assertRaises(frappe.PermissionError):
				send_pilot_read_request(server="vm-1", path="health", ctx=OPERATOR)
			read.assert_not_called()

	def test_an_unattended_session_stays_on_its_first_server(self):
		with (
			patch("central.investigator.scope.approves_itself", return_value=True),
			patch("central.investigator.tools.read_pilot", return_value={}) as read,
			patch("central.investigator.tools.write_pilot") as write,
		):
			send_pilot_read_request(server="vm-1", path="health", ctx=OPERATOR)
			send_pilot_read_request(server="vm-1", path="tasks", params={"status": "failed"}, ctx=OPERATOR)
			self.assertEqual(read.call_count, 2)

			with self.assertRaises(frappe.PermissionError):
				send_pilot_read_request(server="vm-2", path="health", ctx=OPERATOR)
			with self.assertRaises(frappe.PermissionError):
				send_pilot_read_request(server="vm-1", path="tasks", params={"q": "text"}, ctx=OPERATOR)
			with self.assertRaises(frappe.PermissionError):
				run_database_query(server="vm-1", site="s", query="SELECT 1", ctx=OPERATOR)
			self.assertEqual(read.call_count, 2)
			write.assert_not_called()


class TestCentralRecords(InvestigatorTestCase):
	def test_searches_all_records_before_the_first_pilot_call(self):
		self.assertFalse(self.needs_card(read_records, doctype="Virtual Machine"))
		self.assertFalse(self.needs_card(run_report, report_name="Any"))
		result = read_records(doctype="Virtual Machine", filters={"title": "Bank"}, ctx=OPERATOR)
		self.assertIn("vm-2", [row["name"] for row in result["records"]])

	def test_reads_the_records_of_the_session_without_a_card(self):
		self.open_server()
		for doctype, filters in (
			("Virtual Machine", {"name": "vm-1"}),
			("Virtual Machine", {"team": self.team}),
			("Team", {"name": self.team}),
			("Site", {"server": "vm-1"}),
			("Resource Action", {"server": "vm-1", "status": "Failed"}),
			("Region", None),
		):
			with self.subTest(doctype=doctype, filters=filters):
				self.assertFalse(self.needs_card(read_records, doctype=doctype, filters=filters))

	def test_asks_before_a_read_that_can_reach_another_team(self):
		self.open_server()
		for doctype, filters in (
			("Virtual Machine", None),
			("Virtual Machine", {"name": "vm-2"}),
			("Virtual Machine", {"name": ["!=", "vm-1"]}),
			("Virtual Machine", {"team": self.other_team}),
			("Site", {"server": ["in", ["vm-1", "vm-2"]]}),
			("Site", [["server", "=", "vm-1"]]),
			("User", None),
			("User", {"team": self.team}),
			("No Such DocType", {"team": self.team}),
		):
			with self.subTest(doctype=doctype, filters=filters):
				self.assertTrue(self.needs_card(read_records, doctype=doctype, filters=filters))
		self.assertTrue(self.needs_card(run_report, report_name="Any", filters={"team": self.team}))

	def test_an_unattended_session_reads_only_its_own_records(self):
		self.open_server()
		with patch("central.investigator.records.approves_itself", return_value=True):
			own = read_records(doctype="Virtual Machine", filters={"name": "vm-1"}, ctx=OPERATOR)
			self.assertEqual(own["total"], 1)
			with self.assertRaises(frappe.PermissionError):
				read_records(doctype="Virtual Machine", ctx=OPERATOR)
			with self.assertRaises(frappe.PermissionError):
				run_report(report_name="Any", ctx=OPERATOR)


class TestWriteRequests(InvestigatorTestCase):
	def tearDown(self):
		frappe.cache.delete_value(read_write_key(OPERATOR))

	def test_refuses_a_change_in_a_read_only_session(self):
		with patch("central.investigator.tools.write_pilot") as write:
			with self.assertRaises(frappe.PermissionError):
				send_pilot_write_request(
					server="vm-1", method="POST", path="sites/site.local/actions/clear-cache", ctx=OPERATOR
				)
			write.assert_not_called()

	def test_sends_an_allowed_change_after_the_switch(self):
		switch_to_read_write(reason="Clear the stale cache.", ctx=OPERATOR)
		with patch("central.investigator.tools.write_pilot", return_value={"task_id": "t-1"}) as write:
			result = send_pilot_write_request(
				server="vm-1",
				method="POST",
				path="/api/v1/sites/site.local/actions/clear-cache",
				ctx=OPERATOR,
			)

		write.assert_called_once_with("vm-1", "POST", "/api/v1/sites/site.local/actions/clear-cache", None)
		self.assertEqual(result["data"], {"task_id": "t-1"})
		self.assertEqual(get_session_server(OPERATOR.session_id), "vm-1")

	def test_refuses_destruction_and_credentials_after_the_switch(self):
		switch_to_read_write(reason="Test.", ctx=OPERATOR)
		for path in (
			"sites/site.local/actions/reinstall",
			"sites/site.local/actions/restore",
			"database/binlogs/purge",
			"sites/site.local/login",
			"sites/site.local/central/frappe.client.delete",
			"editor/file",
			"auth/password",
			"database/queries",
			"sites/../editor/file",
		):
			with self.subTest(path=path), patch("central.investigator.tools.write_pilot") as write:
				with self.assertRaises(frappe.PermissionError):
					send_pilot_write_request(server="vm-1", method="POST", path=path, ctx=OPERATOR)
				write.assert_not_called()

		for method in ("central.api.servers.terminate_server", "central.api.servers.open_console"):
			with self.subTest(method=method), self.assertRaises(frappe.PermissionError):
				call_central_api(method=method, ctx=OPERATOR)

	def test_an_unattended_session_stays_read_only(self):
		for mode in ("Auto", "Auto-approve"):
			with (
				self.subTest(mode=mode),
				patch("central.investigator.access.frappe.db.get_value", return_value=mode),
				self.assertRaises(frappe.PermissionError),
			):
				switch_to_read_write(reason="Test.", ctx=OPERATOR)


class TestRegionInvestigations(IntegrationTestCase):
	def test_only_an_operator_runs_a_regional_investigation(self):
		user = ensure_user("not-an-operator@example.test")
		context = ToolContext(session_id="test", agent=OPERATOR.agent, user=user)

		with patch("central.investigator.tools.AtlasClient.for_operator") as client:
			for call in (
				lambda: start_region_investigation(region="bom", problem="Slow disk", ctx=context),
				lambda: get_region_investigation_status(region="bom", investigation_id="1", ctx=context),
				lambda: get_region_investigation(region="bom", investigation_id="1", ctx=context),
			):
				with self.assertRaises(frappe.PermissionError):
					call()

		client.assert_not_called()


class TestInfraMessages(IntegrationTestCase):
	def test_posts_each_kind_to_its_own_webhook(self):
		urls = {"infra_alert_webhook_url": "https://raven.test/alert", "infra_report_webhook_url": None}
		settings = Mock(get_password=lambda fieldname, raise_exception: urls[fieldname])

		with (
			patch("central.investigator.tools.frappe.get_cached_doc", return_value=settings),
			patch("central.investigator.tools.requests.post") as post,
		):
			send_infra_message_to_raven(kind="Alert", markdown_message="Disk full", ctx=OPERATOR)
			with self.assertRaises(frappe.ValidationError):
				send_infra_message_to_raven(kind="Report", markdown_message="Weekly", ctx=OPERATOR)

		post.assert_called_once_with(
			"https://raven.test/alert", json={"message": "Disk full"}, timeout=(5, 10)
		)
