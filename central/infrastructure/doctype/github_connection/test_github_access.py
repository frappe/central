# Copyright (c) 2026, frappe and Contributors
# See license.txt

import json
from unittest.mock import patch

import frappe
import requests
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate

from central.api.integrations.github import disconnect, repository_token, status
from central.infrastructure.doctype.github_connection import daily_checks
from central.infrastructure.doctype.github_connection.github_connection import (
	GitHubConnection,
	GitHubConnectionAttempt,
	GitHubRepositoryNotGranted,
)
from central.infrastructure.doctype.github_connection.test_github_connection import (
	GITHUB_USER_ID,
	INSTALLATION,
	OTHER,
	PRIVATE,
	make_team,
)
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.integrations.github import GitHubApp, GitHubError
from central.notification import get_reference_server
from central.patches.v0_0.set_end_date_on_old_github_connections import execute as set_end_date
from central.tests.test_iam import ensure_user

ANOTHER_USER_ID = "502"


class FakeGitHub:
	"""GitHub's answers about tokens, users and repository permissions, at the HTTP level."""

	def __init__(self) -> None:
		self.logins = {GITHUB_USER_ID: "ada", ANOTHER_USER_ID: "grace"}
		self.permissions: dict[tuple[str, str], str] = {}
		self.failures: dict[str, requests.Response | Exception] = {}
		self.calls: list[str] = []
		self.token_permissions: list[dict] = []

	def request(self, method, url, headers=None, json=None, timeout=None) -> requests.Response:
		path = url.removeprefix("https://api.github.com")
		self.calls.append(path)
		for part, failure in self.failures.items():
			if part in path:
				if isinstance(failure, Exception):
					raise failure
				return failure

		if path.endswith("/access_tokens"):
			self.token_permissions.append(json["permissions"])
			return answer(201, {"token": "ghs_token", "expires_at": "2099-01-01T00:00:00Z"})
		if path.startswith("/user/"):
			login = self.logins.get(path.rpartition("/")[2])
			return answer(200, {"login": login}) if login else answer(404)

		full_name, _, rest = path.removeprefix("/repos/").partition("/collaborators/")
		login = rest.removesuffix("/permission")
		user_id = next(user_id for user_id, name in self.logins.items() if name == login)
		permission = self.permissions.get((login, full_name), "admin")
		return answer(200, {"permission": permission, "role_name": "custom", "user": {"id": int(user_id)}})


def answer(status_code: int, body: dict | None = None, headers: dict | None = None) -> requests.Response:
	response = requests.Response()
	response.status_code = status_code
	response._content = json.dumps(body or {}).encode()
	response.headers.update(headers or {})
	return response


class GitHubAccessTestCase(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.delete("GitHub Connection")
		frappe.db.delete("GitHub Connection Repository")
		frappe.db.set_single_value(
			"Central Settings",
			{"github_app_id": "1", "github_client_id": "client", "github_app_slug": "app"},
		)
		self.owner = ensure_user("github.access@example.test")
		self.credential = self.make_credential("GitHub Access Team", "pilot-github-access")
		self.github = FakeGitHub()
		self.addCleanup(patch.stopall)
		patch("central.integrations.github.requests.request", self.github.request).start()
		patch.object(GitHubApp, "_app_jwt", return_value="jwt").start()
		patch("frappe.get_request_header", return_value="pilot-token").start()
		patch("central.api.pilot.PilotCredential.verify", side_effect=lambda token: self.credential).start()
		self.commit = patch("frappe.db.commit").start()
		self.told = patch("central.notification.engine.queue_event").start()
		self.emailed = patch.object(daily_checks, "queue_event").start()

	def make_credential(self, team: str, name: str) -> PilotCredential:
		PilotCredential.mint(team=make_team(team, self.owner), pilot_credential_id=name)
		return frappe.get_doc("Pilot Credential", name)

	def grant(self, repositories: list[dict], user_id: str = GITHUB_USER_ID, credential=None):
		return GitHubConnection.grant(credential or self.credential, INSTALLATION, repositories, user_id)

	def make_old_connection(self) -> GitHubConnection:
		"""A connection made before Central recorded the GitHub user."""
		connection = self.grant([PRIVATE])
		connection.db_set("github_user_id", None)
		return connection

	def get_granted(self, connection: GitHubConnection) -> list[str]:
		return [row.full_name for row in frappe.get_doc(connection.doctype, connection.name).repositories]


class IntegrationTestGitHubTokenAccess(GitHubAccessTestCase):
	def test_a_person_who_can_write_keeps_the_token(self):
		connection = self.grant([PRIVATE])
		for permission in ("admin", "write"):
			with self.subTest(permission):
				self.github.permissions["ada", PRIVATE["full_name"]] = permission
				self.assertEqual(repository_token(PRIVATE["full_name"])["token"], "ghs_token")

		self.assertEqual(self.get_granted(connection), [PRIVATE["full_name"]])
		self.assertEqual(self.github.token_permissions[:2], [{"metadata": "read"}, {"contents": "read"}])
		self.told.assert_not_called()

	def test_a_lost_repository_leaves_the_grant_and_the_others_stay(self):
		for permission in ("read", "none"):
			with self.subTest(permission):
				connection = self.grant([PRIVATE, OTHER])
				self.told.reset_mock()
				self.commit.reset_mock()
				self.github.token_permissions.clear()
				self.github.permissions["ada", PRIVATE["full_name"]] = permission

				with self.assertRaises(GitHubRepositoryNotGranted):
					repository_token(PRIVATE["full_name"])
				self.assertEqual(self.github.token_permissions, [{"metadata": "read"}])
				self.assertEqual(self.get_granted(connection), [OTHER["full_name"]])
				self.assertEqual(self.commit.call_count, 2)
				self.assertEqual(
					self.told.call_args.kwargs["context"],
					{"github_user": "ada", "repositories": [PRIVATE["full_name"]]},
				)
				self.assertEqual(repository_token(OTHER["full_name"])["token"], "ghs_token")

		self.assertEqual(
			status()["reconnect"],
			[
				{
					"account": "octo",
					"reason": "ada no longer has write access to octo/private-app on GitHub.",
					"reconnect_before": None,
				}
			],
		)

	def test_a_person_whose_github_account_is_gone_loses_the_repository(self):
		connection = self.grant([PRIVATE])
		self.github.logins.pop(GITHUB_USER_ID)

		with self.assertRaises(GitHubRepositoryNotGranted):
			repository_token(PRIVATE["full_name"])
		self.assertEqual(self.get_granted(connection), [])

	def test_without_a_clear_answer_there_is_no_token_and_the_grant_stays(self):
		connection = self.grant([PRIVATE])
		moved_login = answer(200, {"permission": "none", "user": {"id": 999}})
		failures = {
			"no connection": ("/access_tokens", requests.ConnectionError("down")),
			"slow login": ("/user/", requests.Timeout("slow")),
			"server error": ("/permission", answer(502)),
			"rate limit": ("/permission", answer(403, headers={"x-ratelimit-remaining": "0"})),
			"not found": ("/permission", answer(404)),
			"login of another person": ("/permission", moved_login),
			"unknown permission": ("/permission", answer(200, {"permission": "new", "user": {"id": 501}})),
		}
		for name, (path, failure) in failures.items():
			with self.subTest(name):
				self.github.failures = {path: failure}
				with self.assertRaises(GitHubError):
					repository_token(PRIVATE["full_name"])
				self.assertNotIn({"contents": "read"}, self.github.token_permissions)

		connection.reload()
		self.assertEqual((connection.status, connection.version), ("Active", 1))
		self.assertEqual(self.get_granted(connection), [PRIVATE["full_name"]])
		self.told.assert_not_called()

	def test_a_check_does_not_undo_a_connection_made_meanwhile(self):
		connection = self.grant([PRIVATE])
		self.github.logins.pop(GITHUB_USER_ID)
		request = self.github.request

		def connect_again(method, url, **kwargs):
			if "/user/" in url:
				self.grant([PRIVATE], ANOTHER_USER_ID)
			return request(method, url, **kwargs)

		with patch("central.integrations.github.requests.request", connect_again):
			with self.assertRaises(frappe.PermissionError):
				repository_token(PRIVATE["full_name"])
		self.assertEqual(self.get_granted(connection), [PRIVATE["full_name"]])
		self.assertEqual(repository_token(PRIVATE["full_name"])["token"], "ghs_token")

	def test_a_connection_records_the_github_user_who_made_it(self):
		attempt = GitHubConnectionAttempt.start(self.credential, "https://bench.example.test/settings")
		attempt.set_user_token("ghu_user")
		repository = {**PRIVATE, "is_admin": True}
		with (
			patch.object(GitHubApp, "_request", return_value={"login": "ada", "id": 501}),
			patch.object(GitHubApp, "get_user_installations", return_value=[INSTALLATION]),
			patch.object(GitHubApp, "get_user_repositories", return_value=[repository]),
		):
			attempt.complete({INSTALLATION["installation_id"]: [PRIVATE["repository_id"]]})

		connection = GitHubConnection.get_active(self.credential)[0]
		self.assertEqual(connection.github_user_id, "501")


class IntegrationTestOldGitHubConnection(GitHubAccessTestCase):
	def test_an_old_connection_works_until_its_end_date(self):
		connection = self.make_old_connection()
		set_end_date()
		last_day = add_days(getdate(), 14)

		with self.freeze_time(last_day):
			daily_checks.end_overdue_connections()
			self.assertEqual(repository_token(PRIVATE["full_name"])["token"], "ghs_token")
			self.assertEqual(status()["reconnect"][0]["reconnect_before"], last_day)

		with self.freeze_time(add_days(last_day, 1)):
			with self.assertRaises(GitHubRepositoryNotGranted):
				repository_token(PRIVATE["full_name"])
			daily_checks.end_overdue_connections()
			self.assertEqual(frappe.db.get_value(connection.doctype, connection.name, "status"), "Disabled")
			self.assertEqual(status()["connections"], [])
			self.assertIn("access ended after", status()["reconnect"][0]["reason"])

	def test_a_later_run_does_not_move_the_end_date(self):
		connection = self.make_old_connection()
		recorded = self.grant([OTHER], credential=self.make_credential("Recorded Team", "pilot-recorded"))
		set_end_date()
		with self.freeze_time(add_days(getdate(), 5)):
			daily_checks.start_reconnect_period()

		self.assertEqual(connection.reload().reconnect_before, add_days(getdate(), 14))
		self.assertIsNone(recorded.reload().reconnect_before)

	def test_the_team_gets_one_email_at_the_start_and_one_near_the_end(self):
		self.make_old_connection()
		set_end_date()
		emails = {}
		for day in range(16):
			with self.freeze_time(add_days(getdate(), day)):
				self.emailed.reset_mock()
				for _run in range(2):
					daily_checks.end_overdue_connections()
					daily_checks.send_reconnect_emails()
				emails[day] = self.emailed.call_count

		self.assertEqual({day: count for day, count in emails.items() if count}, {0: 1, 11: 1})

	def test_a_removed_server_gets_no_email(self):
		self.make_old_connection()
		set_end_date()
		self.credential.revoke()
		daily_checks.send_reconnect_emails()
		self.emailed.assert_not_called()

	def test_connecting_or_disconnecting_clears_the_notice(self):
		connection = self.make_old_connection()
		set_end_date()
		self.grant([PRIVATE])
		self.assertEqual(status()["reconnect"], [])
		self.assertIsNone(connection.reload().reconnect_before)

		connection.disable("Connect again.")
		self.assertEqual(len(status()["reconnect"]), 1)
		disconnect()
		self.assertEqual(status()["reconnect"], [])


class IntegrationTestGitHubDailyCheck(GitHubAccessTestCase):
	def test_only_the_person_who_lost_access_loses_the_repository(self):
		other_team = self.make_credential("GitHub Access Other Team", "pilot-github-access-other")
		mine = self.grant([PRIVATE, OTHER])
		theirs = self.grant([PRIVATE], ANOTHER_USER_ID, other_team)
		self.github.permissions["ada", PRIVATE["full_name"]] = "read"
		with patch("frappe.enqueue") as enqueue:
			daily_checks.queue_access_checks()
		enqueue.assert_called_once()
		self.assertEqual(enqueue.call_args.kwargs["installation_id"], "101")

		daily_checks.check_installation("101")
		daily_checks.check_installation("101")

		self.assertEqual(self.get_granted(mine), [OTHER["full_name"]])
		self.assertEqual(self.get_granted(theirs), [PRIVATE["full_name"]])
		self.told.assert_called_once()

	def test_a_notification_about_a_grant_belongs_to_its_server(self):
		connection = self.grant([PRIVATE])
		connection.db_set("server", "github-access-vm")
		self.assertEqual(get_reference_server(connection.doctype, connection.name), "github-access-vm")

	def test_a_repository_with_no_clear_answer_does_not_stop_the_others(self):
		connection = self.grant([PRIVATE, OTHER])
		self.github.failures = {"/repos/octo/private-app": answer(404)}
		self.github.permissions["ada", OTHER["full_name"]] = "none"
		daily_checks.check_installation("101")
		self.assertEqual(self.get_granted(connection), [PRIVATE["full_name"]])

	def test_the_check_stops_and_removes_nothing_when_github_is_unavailable(self):
		connection = self.grant([PRIVATE, OTHER])
		failures = (
			requests.ConnectionError("down"),
			answer(503),
			answer(429),
			answer(403, {"message": "You have exceeded a secondary rate limit."}),
		)
		for failure in failures:
			self.github.calls.clear()
			self.github.failures = {"/permission": failure}
			daily_checks.check_installation("101")
			self.assertEqual(len([path for path in self.github.calls if "/permission" in path]), 1)

		self.github.failures = {"/access_tokens": answer(500)}
		daily_checks.check_installation("101")
		self.assertEqual(self.get_granted(connection), [PRIVATE["full_name"], OTHER["full_name"]])
		self.told.assert_not_called()

	def test_the_repositories_over_the_limit_are_checked_on_the_next_day(self):
		self.grant([PRIVATE, OTHER])
		checked = []
		with patch.object(daily_checks, "MAX_CHECKS_PER_INSTALLATION", 1):
			for day in (1, 2):
				self.github.calls.clear()
				with self.freeze_time(add_days(getdate(), day)):
					daily_checks.check_installation("101")
				checked += [path.split("/")[3] for path in self.github.calls if "/permission" in path]

		self.assertCountEqual(checked, ["private-app", "other-app"])
