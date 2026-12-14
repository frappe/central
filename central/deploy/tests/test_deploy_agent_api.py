from unittest.mock import MagicMock, patch

import frappe
from frappe.tests import IntegrationTestCase

from central.deploy import api
from central.deploy.doctype.deploy_request.deploy_request import (
	LOG_HEAD_CHARACTERS,
	MAX_LOG_CHARACTERS,
	DeployRequest,
	get_log_key,
)
from central.infrastructure.doctype.github_connection.test_github_connection import make_team
from central.infrastructure.doctype.github_installation.test_github_installation import (
	make_installation,
)
from central.tests.test_iam import ensure_user

BUILD = {
	"deploy_request": "DR-1",
	"repository": "https://github.com/example/app",
	"commit": "a" * 40,
	"token": "token",
	"health_path": "/",
	"health_timeout": 60,
	"secrets": {},
}


class IntegrationTestDeployAgentAPI(IntegrationTestCase):
	"""The deploy agent gets its app's build and reports on it with the app's token."""

	def setUp(self):
		frappe.set_user("Administrator")
		team = make_team("Deploy Agent Team", ensure_user("deploy.agent.owner@example.test"))
		installation = make_installation(team).name
		self.app = self.make_app(team, installation, "11")
		self.other_app = self.make_app(team, installation, "12")
		with patch.object(DeployRequest, "after_insert"):
			self.request = DeployRequest.queue(self.app.name, "a" * 40)
		self.request.set_status("Building")
		patch.object(DeployRequest, "get_build_payload", return_value=BUILD).start()
		self.addCleanup(patch.stopall)
		for field in ("build_log", "release_log"):
			self.addCleanup(frappe.cache.delete_value, get_log_key(self.request.name, field))

	def make_app(self, team: str, installation: str, repository_id: str):
		return frappe.get_doc(
			{
				"doctype": "Deploy App",
				"team": team,
				"installation": installation,
				"repository": f"octo/app-{repository_id}",
				"repository_id": repository_id,
				"branch": "main",
			}
		).insert()

	def call_as(self, app, method, **kwargs):
		credential = f"{app.name}:{app.get_password('agent_token')}"
		with patch.object(api.frappe, "get_request_header", return_value=credential):
			return method(**kwargs)

	def test_the_agent_gets_a_build_until_it_reports_on_it(self):
		self.assertEqual(self.call_as(self.app, api.get_build).model_dump(), BUILD)
		self.assertFalse(frappe.db.get_value("Deploy Request", self.request.name, "build_status"))
		self.assertEqual(self.call_as(self.app, api.get_build).model_dump(), BUILD)
		self.call_as(self.app, api.report_build, deploy_request=self.request.name, status="Running")
		self.assertIsNone(self.call_as(self.app, api.get_build))

	def test_another_apps_agent_gets_nothing_and_cannot_report(self):
		self.assertIsNone(self.call_as(self.other_app, api.get_build))
		with self.assertRaises(frappe.PermissionError):
			self.call_as(
				self.other_app, api.report_build, deploy_request=self.request.name, status="Succeeded"
			)

	def test_a_wrong_token_is_refused(self):
		with (
			patch.object(api.frappe, "get_request_header", return_value=f"{self.app.name}:wrong"),
			self.assertRaises(frappe.AuthenticationError),
		):
			api.get_build()

	def report_build(self, status: str, log: str) -> dict:
		return self.call_as(
			self.app, api.report_build, deploy_request=self.request.name, status=status, log=log
		)

	def get_saved_log(self, field: str) -> str | None:
		return frappe.db.get_value("Deploy Request", self.request.name, field)

	def test_build_reports_collect_in_redis_until_the_deploy_finishes(self):
		self.report_build("Running", "one\n")
		reply = self.report_build("Failed", "two\n")
		self.assertEqual(reply.model_dump(), {"cancel": False})
		self.assertIsNone(self.get_saved_log("build_log"))
		self.assertEqual(
			frappe.get_doc("Deploy Request", self.request.name).get_log("build_log"), "one\ntwo\n"
		)

		self.request.set_status("Failed")
		self.assertEqual(self.get_saved_log("build_log"), "one\ntwo\n")

	def test_a_deploy_central_fails_saves_the_log_the_agent_never_finished(self):
		self.report_build("Running", "one\n")
		with patch("central.deploy.doctype.deploy_request.deploy_request.notify"):
			self.request.on_pipeline_failure(MagicMock(pipeline_traceback="DeployTimeoutError: silent"))
		self.assertEqual(self.get_saved_log("build_log"), "one\n")

	def test_clearing_the_cache_keeps_a_running_log(self):
		self.report_build("Running", "one\n")
		frappe.clear_cache()
		self.assertEqual(frappe.cache.llen(get_log_key(self.request.name, "build_log")), 1)

	def test_a_long_build_log_keeps_its_start_and_its_newest_lines(self):
		self.report_build("Running", "h" * LOG_HEAD_CHARACTERS + "m" * MAX_LOG_CHARACTERS)
		self.report_build("Failed", "error")
		self.request.set_status("Failed")
		log = self.get_saved_log("build_log")
		self.assertEqual(len(log), MAX_LOG_CHARACTERS)
		self.assertTrue(log.startswith("h" * LOG_HEAD_CHARACTERS + "\n... earlier output skipped ...\n"))
		self.assertTrue(log.endswith("m" + "error"))

	def test_a_superseded_build_tells_the_agent_to_cancel(self):
		with patch.object(DeployRequest, "after_insert"):
			DeployRequest.queue(self.app.name, "b" * 40)
		reply = self.call_as(self.app, api.report_build, deploy_request=self.request.name, status="Running")
		self.assertEqual(reply.model_dump(), {"cancel": True})

	def test_a_late_report_on_a_failed_build_tells_the_agent_to_cancel(self):
		self.request.set_status("Failed")
		reply = self.call_as(self.app, api.report_build, deploy_request=self.request.name, status="Running")
		self.assertEqual(reply.model_dump(), {"cancel": True})

	def report_release(self, app, status: str, logs: str = ""):
		return self.call_as(
			app, api.report_deployment_status, deploy_request=self.request.name, status=status, logs=logs
		)

	def test_release_reports_are_saved_when_the_deploy_finishes(self):
		self.report_release(self.app, "Releasing", "started\n")
		self.report_release(self.app, "Failed", "unhealthy\n")
		self.request.set_status("Failed")
		status, log, reported_at = frappe.db.get_value(
			"Deploy Request", self.request.name, ["release_status", "release_log", "release_reported_at"]
		)
		self.assertEqual((status, log), ("Failed", "started\nunhealthy\n"))
		self.assertIsNotNone(reported_at)

	def test_a_release_report_on_a_finished_deploy_is_ignored(self):
		self.request.set_status("Failed")
		self.report_release(self.app, "Live", "late\n")

		self.assertEqual(frappe.db.get_value("Deploy Request", self.request.name, "release_status"), "")
		self.assertFalse(frappe.cache.lrange(get_log_key(self.request.name, "release_log"), 0, -1))

	def test_another_apps_agent_cannot_report_a_release(self):
		with self.assertRaises(frappe.PermissionError):
			self.report_release(self.other_app, "Live")

	def test_an_unknown_release_status_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.report_release(self.app, "Succeeded")
