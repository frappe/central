from datetime import timedelta
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import frappe
from frappe.handler import run_doc_method
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from central.api.identity import my_teams
from central.api.models.teams import TeamSupportAccess
from central.api.support import (
	answer_site_access,
	answer_support_access,
	list_support_access,
	record_site_access_consent,
	request_site_access,
)
from central.iam import can, clear_grants_cache
from central.identity.doctype.support_access.support_access import (
	SupportAccess,
	add_helpdesk_note,
	expire_support_access,
)
from central.identity.doctype.support_session.support_session import SupportSession
from central.infrastructure.doctype.site.site import Site
from central.integrations.helpdesk import HelpdeskClient, HelpdeskRequestFailed, HelpdeskUnavailable
from central.notification import list_notifications
from central.tests.test_iam import ensure_user
from central.tests.test_support_operator import ensure_support_operator
from central.tests.utils import (
	assert_matches_model,
	ensure_atlas_instance,
	ensure_server,
	set_helpdesk_caller,
)

LOGIN_URL = "https://site.example.test/app?sid=one-time"


class TestSupportAccess(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.suffix = frappe.generate_hash(length=8)
		self.owner = ensure_user(f"access.owner.{self.suffix}@example.test")
		self.viewer = ensure_user(f"access.viewer.{self.suffix}@example.test")
		self.outsider = ensure_user(f"access.outsider.{self.suffix}@example.test")
		self.support = ensure_support_operator("access.support@example.test")
		self.caller = ensure_user("access.helpdesk.caller@example.test")
		set_helpdesk_caller(self, self.caller)
		self.team = frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": f"Access Customer {self.suffix}",
				"owner_user": self.owner,
				"members": [
					{"user": self.owner, "role": "Owner", "status": "Active"},
					{"user": self.viewer, "role": "Viewer", "status": "Active"},
				],
			}
		).insert()
		server = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": f"access-{self.suffix}",
				"team": self.team.name,
				"region": ensure_atlas_instance(f"access-{self.suffix}"),
				"status": "Running",
			}
		).insert(ignore_permissions=True)
		self.site = frappe.get_doc(
			{
				"doctype": "Site",
				"site_name": f"access-{self.suffix}.example.test",
				"team": self.team.name,
				"server": server.name,
			}
		).insert(ignore_permissions=True)
		self.ticket = f"9{frappe.generate_hash(length=6)}"
		self.helpdesk = MagicMock()
		self.helpdesk.get_ticket.side_effect = lambda ticket: self.ticket_fields
		self.helpdesk.has_ticket_field_changes.return_value = False
		self.ticket_fields = self._ticket(self.owner)
		patcher = patch(
			"central.identity.doctype.support_access.support_access.HelpdeskClient.from_settings",
			return_value=self.helpdesk,
		)
		patcher.start()
		self.addCleanup(patcher.stop)
		mailer = patch("central.identity.doctype.support_access.support_access.frappe.sendmail")
		self.sendmail = mailer.start()
		self.addCleanup(mailer.stop)
		clear_grants_cache()

	def test_a_yes_on_the_ticket_gives_seven_days_of_access_once(self):
		frappe.set_user(self.support)
		state = self._record_consent()

		access = frappe.get_doc("Support Access", state["name"])
		self.assertEqual(
			(access.status, access.answered_by, access.source), ("Accepted", self.owner, "Ticket Consent")
		)
		self.assertAlmostEqual(
			(access.access_allowed_till - now_datetime()).total_seconds(),
			timedelta(days=7).total_seconds(),
			delta=60,
		)
		self.assertTrue(self._activity("server.support_access_allowed"))
		self.assertEqual(self._record_consent()["name"], access.name)
		self.assertEqual(frappe.db.count("Support Access", {"ticket": self.ticket}), 1)

	def test_a_ticket_without_the_raisers_consent_gives_no_access(self):
		cases = (
			{"custom_allow_database_access": "No"},
			{"owner": "agent@example.test"},
			self._ticket(self.outsider),
			self._ticket(self.viewer),
		)
		frappe.set_user(self.support)
		for fields in cases:
			self.ticket_fields = self._ticket(self.owner) | fields
			with self.assertRaises(frappe.PermissionError, msg=fields):
				self._record_consent()
		self.assertFalse(frappe.db.exists("Support Access", {"ticket": self.ticket}))

	def test_a_closed_access_is_not_given_again_by_the_ticket(self):
		frappe.set_user(self.support)
		access = frappe.get_doc("Support Access", self._record_consent()["name"])
		access.revoke()

		self.assertEqual(self._record_consent()["status"], "Revoked")
		self.ticket_fields["custom_site_name"] = self._other_site()
		self.assertEqual(self._record_consent()["name"], access.name)

	def test_a_request_is_answered_from_the_emailed_link(self):
		self.ticket_fields = self._ticket(self.viewer)
		frappe.set_user(self.support)
		access = frappe.get_doc(
			"Support Access", request_site_access(self.ticket, "Check the error log")["name"]
		)
		self.assertEqual((access.status, access.requested_by), ("Pending", self.support))
		self.assertEqual(self.sendmail.call_args.kwargs["recipients"], [self.owner])
		self.assertEqual(self.sendmail.call_count, 1)

		email, signature = self._link(access, self.owner)
		for user in ("Guest", self.viewer):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError, msg=user):
				answer_site_access(access.name, email, signature, "accept")
		frappe.set_user(self.owner)
		with self.assertRaises(frappe.PermissionError):
			answer_site_access(access.name, self.viewer, signature, "accept")
		self.assertEqual(answer_site_access(access.name, email, signature, "accept")["status"], "Accepted")

		frappe.set_user("Guest")
		self.assertEqual(answer_site_access(access.name, email, signature, "revoke")["status"], "Revoked")
		self.assertTrue(self._activity("server.support_access_revoked"))

	def test_a_request_shows_in_the_console_for_who_may_allow_it(self):
		self.ticket_fields = self._ticket(self.viewer)
		frappe.set_user(self.support)
		access = request_site_access(self.ticket, "Check the error log")["name"]

		notification = frappe.get_doc("Team Notification", {"reference_name": access})
		self.assertEqual(
			(notification.event_type, notification.required_cap, notification.action_route),
			("support_access_requested", "server:console", f"/servers/{self.site.server}/access"),
		)
		self.assertEqual(
			[item["name"] for item in list_notifications(self.team.name, user=self.owner)["items"]],
			[notification.name],
		)
		self.assertEqual(list_notifications(self.team.name, user=self.viewer)["items"], [])

		frappe.set_user(self.owner)
		rows = list_support_access(self.team.name)
		self.assertEqual(
			[(row["name"], row["status"], row["can_answer"]) for row in rows], [(access, "Pending", True)]
		)
		assert_matches_model(self, rows[0], TeamSupportAccess)
		frappe.set_user(self.viewer)
		with self.assertRaises(frappe.PermissionError):
			answer_support_access(access, "accept")

		frappe.set_user(self.owner)
		answer_support_access(access, "accept")
		self.assertEqual(frappe.db.get_value("Support Access", access, "status"), "Accepted")

	def test_a_server_has_one_open_request_or_access(self):
		self.ticket_fields = self._ticket(self.viewer)
		frappe.set_user(self.support)
		request = request_site_access(self.ticket, "Check the error log")["name"]
		self.assertEqual(request_site_access("HD-OTHER", "Check the error log")["name"], request)
		self.assertEqual(self.sendmail.call_count, 1)

		frappe.set_user("Administrator")
		first = SupportAccess.allow_from_console("HD-OTHER", self.site.server, self.site.name, self.owner)
		self.assertEqual(frappe.db.get_value("Support Access", request, "status"), "Expired")
		second = SupportAccess.allow_from_console("HD-THIRD", self.site.server, self.site.name, self.owner)
		self.assertEqual(frappe.db.get_value("Support Access", first.name, "status"), "Revoked")
		self.assertTrue(self._activity("server.support_access_revoked"))
		self.assertEqual(SupportAccess.find_open(self.site.server).name, second.name)

	def test_a_server_without_a_site_gives_access(self):
		self.ticket_fields = self._ticket(self.owner) | {"custom_site_name": None}
		frappe.set_user(self.support)
		access = frappe.get_doc("Support Access", self._record_consent()["name"])

		self.assertEqual((access.status, access.site), ("Accepted", None))
		self.assertTrue(self._activity("server.support_access_allowed"))
		SupportSession.start(self.team.name, "Investigating ticket 1", notify_owner=False)
		self.assertTrue(can(self.support, self.team.name, "server:console", server=self.site.server))
		with self.assertRaises(frappe.ValidationError):
			access.open_site()

	def test_a_ticket_site_that_central_does_not_manage_is_ignored(self):
		self.ticket_fields = self._ticket(self.owner) | {"custom_site_name": "bench.example.test"}
		frappe.set_user(self.support)
		access = frappe.get_doc("Support Access", self._record_consent()["name"])

		self.assertEqual((access.status, access.site), ("Accepted", None))

	def test_a_server_from_another_team_is_refused(self):
		other_team = frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": f"Other Access {self.suffix}",
				"owner_user": self.outsider,
				"members": [{"user": self.outsider, "role": "Owner", "status": "Active"}],
			}
		).insert()
		other_server = ensure_server(f"access-other-{self.suffix}", other_team.name)
		self.ticket_fields = self._ticket(self.owner) | {
			"custom_server_name": other_server,
			"custom_site_name": None,
		}
		frappe.set_user(self.support)

		with self.assertRaises(frappe.PermissionError):
			self._record_consent()
		self.assertFalse(frappe.db.exists("Support Access", {"ticket": self.ticket}))

	def test_a_site_on_another_server_is_refused(self):
		other_server = ensure_server(f"access-other-{self.suffix}", self.team.name)
		other_site = self._other_site(other_server)
		self.ticket_fields = self._ticket(self.owner) | {"custom_site_name": other_site}
		frappe.set_user(self.support)

		with self.assertRaises(frappe.ValidationError):
			self._record_consent()
		self.assertFalse(frappe.db.exists("Support Access", {"ticket": self.ticket}))

	def test_an_older_ticket_finds_its_server_from_the_site(self):
		self.ticket_fields = self._ticket(self.owner) | {"custom_server_name": None}
		frappe.set_user(self.support)
		access = frappe.get_doc("Support Access", self._record_consent()["name"])

		self.assertEqual(
			(access.status, access.server, access.site), ("Accepted", self.site.server, self.site.name)
		)

	def test_a_request_without_a_site_asks_for_the_server(self):
		self.ticket_fields = self._ticket(self.viewer) | {"custom_site_name": None}
		frappe.set_user(self.support)
		access = frappe.get_doc(
			"Support Access", request_site_access(self.ticket, "Check the error log")["name"]
		)

		self.assertEqual((access.status, access.server, access.site), ("Pending", self.site.server, None))
		self.assertEqual(self.sendmail.call_count, 1)
		self.assertEqual(self.sendmail.call_args.kwargs["recipients"], [self.owner])

	def test_a_terminated_server_is_refused_even_when_an_open_access_exists(self):
		frappe.set_user(self.support)
		pending = request_site_access(self.ticket, "Check the error log")["name"]
		frappe.db.set_value("Virtual Machine", self.site.server, "status", "Terminated")
		other_ticket = f"HD-TERM-{self.suffix}"
		consent_ticket = f"HD-CONSENT-{self.suffix}"

		with self.assertRaises(frappe.ValidationError):
			request_site_access(other_ticket, "Check the error log")
		frappe.set_user(self.caller)
		with self.assertRaises(frappe.ValidationError):
			record_site_access_consent(consent_ticket)
		frappe.set_user(self.owner)
		with self.assertRaises(frappe.ValidationError):
			answer_support_access(pending, "accept")
		self.assertFalse(frappe.db.exists("Support Access", {"ticket": other_ticket}))
		self.assertFalse(frappe.db.exists("Support Access", {"ticket": consent_ticket}))

	def test_the_page_opens_only_from_a_signed_link(self):
		from central.www import support_access as page

		frappe.set_user(self.support)
		access = frappe.get_doc(
			"Support Access", request_site_access(self.ticket, "Check the <b>email</b> queue")["name"]
		)
		email, signature = self._link(access, self.owner)

		def render(user: str, signature: str) -> str:
			frappe.set_user(user)
			context = frappe._dict()
			form = frappe._dict(access=access.name, email=email, _signature=signature)
			with patch.object(frappe.local, "form_dict", form):
				page.get_context(context)
			return frappe.render_template("central/www/support-access.html", context | {"lang": "en"})

		self.assertIn("This link is not valid", render("Guest", "forged"))
		html = render("Guest", signature)
		self.assertIn("Sign in to allow", html)
		self.assertIn("/dashboard/login?redirect-to=%2Fsupport-access%3F", html)
		self.assertNotIn('value="accept"', html)
		self.assertIn('value="reject"', html)
		self.assertIn("&lt;b&gt;email&lt;/b&gt;", html)
		self.assertNotIn("<b>email", html)
		self.assertIn("Sign out, then sign in as", render(self.viewer, signature))
		self.assertIn('value="accept"', render(self.owner, signature))

	def test_a_request_needs_a_raiser_on_the_sites_team(self):
		self.ticket_fields = self._ticket(self.outsider)
		frappe.set_user(self.support)
		with self.assertRaises(frappe.PermissionError):
			request_site_access(self.ticket, "Check the error log")
		self.assertFalse(frappe.db.exists("Support Access", {"ticket": self.ticket}))
		self.sendmail.assert_not_called()

	def test_whoever_allowed_access_can_end_it_after_losing_console_access(self):
		admin = ensure_user(f"access.admin.{self.suffix}@example.test")
		self.team.append("members", {"user": admin, "role": "Admin", "status": "Active"})
		self.team.save()
		self.ticket_fields = self._ticket(admin)
		frappe.set_user(self.support)
		access = frappe.get_doc("Support Access", self._record_consent()["name"])
		self.assertEqual(access.answered_by, admin)

		frappe.set_user("Administrator")
		self.team.reload()
		next(row for row in self.team.members if row.user == admin).role = "Viewer"
		self.team.save()
		clear_grants_cache()
		frappe.set_user("Guest")
		email, signature = self._link(access, admin)
		self.assertEqual(answer_site_access(access.name, email, signature, "revoke")["status"], "Revoked")

	def test_only_a_member_with_console_access_answers(self):
		frappe.set_user(self.support)
		access = frappe.get_doc(
			"Support Access", request_site_access(self.ticket, "Check the error log")["name"]
		)

		for user in (self.viewer, self.outsider):
			frappe.set_user(user)
			email, signature = self._link(access, user)
			with self.assertRaises(frappe.PermissionError, msg=user):
				answer_site_access(access.name, email, signature, "accept")

		frappe.set_user("Guest")
		email, signature = self._link(access, self.owner)
		self.assertEqual(answer_site_access(access.name, email, signature, "reject")["status"], "Rejected")
		frappe.set_user(self.owner)
		with self.assertRaises(frappe.ValidationError):
			answer_site_access(access.name, email, signature, "accept")

	def test_only_support_signs_in_and_only_while_access_is_active(self):
		frappe.set_user(self.support)
		access = frappe.get_doc("Support Access", self._record_consent()["name"])

		with (
			patch("central.integrations.pilot.is_site_reachable", return_value=False),
			patch("central.integrations.pilot.fetch_site_login_url", return_value=LOGIN_URL),
			patch.object(Site, "get_pilot_access", return_value=("https://pilot.example.test", "pilot-1")),
		):
			self.assertTrue(access.open_site())
			event = {"team": self.team.name, "event": ("like", "site.%signed_in")}
			self.assertEqual(
				frappe.get_all("Activity Event", event, ["event", "actor", "reference_name"], as_list=True),
				(("site.support_signed_in", self.support, access.name),),
			)

			frappe.set_user(self.owner)
			with self.assertRaises(frappe.PermissionError):
				access.open_site()

			frappe.set_user(self.support)
			access.db_set("access_allowed_till", now_datetime() - timedelta(minutes=1))
			with self.assertRaises(frappe.PermissionError):
				access.open_site()

		expire_support_access()
		self.assertEqual(frappe.db.get_value("Support Access", access.name, "status"), "Expired")

	def test_open_access_gives_support_console_access_to_the_ticket_server_only(self):
		server = self.site.server
		other_server = (
			frappe.get_doc(
				{
					"doctype": "Virtual Machine",
					"resource_id": f"access-other-{self.suffix}",
					"team": self.team.name,
					"region": frappe.db.get_value("Virtual Machine", server, "region"),
					"status": "Running",
				}
			)
			.insert()
			.name
		)
		other_support = ensure_support_operator("access.other.support@example.test")
		frappe.set_user(self.support)
		access = frappe.get_doc("Support Access", self._record_consent()["name"])
		self.assertFalse(can(self.support, self.team.name, "server:console", server=server))

		session = SupportSession.start(self.team.name, "Investigating ticket 1", notify_owner=False)
		self.assertTrue(can(self.support, self.team.name, "server:console", server=server))
		[team] = [team for team in my_teams(view_as=self.team.name) if team["name"] == self.team.name]
		self.assertEqual([(row.name, row.ticket) for row in team["support_servers"]], [(server, self.ticket)])
		self.assertFalse(can(other_support, self.team.name, "server:console", server=server))
		self.assertFalse(can(self.support, self.team.name, "server:console", server=other_server))
		self.assertFalse(can(self.support, self.team.name, "server:console"))
		self.assertFalse(can(self.outsider, self.team.name, "server:console", server=server))

		frappe.db.set_value("Site", self.site.name, "server", other_server)
		clear_grants_cache()
		self.assertTrue(can(self.support, self.team.name, "server:console", server=server))
		self.assertFalse(can(self.support, self.team.name, "server:console", server=other_server))
		with self.assertRaises(frappe.ValidationError):
			access.open_site()
		frappe.db.set_value("Site", self.site.name, "server", server)

		frappe.db.set_value("Virtual Machine", server, "status", "Terminated")
		clear_grants_cache()
		self.assertFalse(can(self.support, self.team.name, "server:console", server=server))
		frappe.db.set_value("Virtual Machine", server, "status", "Running")
		clear_grants_cache()

		session.end()
		self.assertFalse(can(self.support, self.team.name, "server:console", server=server))

		SupportSession.start(self.team.name, "Investigating ticket 1", notify_owner=False)
		access.revoke()
		self.assertFalse(can(self.support, self.team.name, "server:console", server=server))

	def test_a_support_operator_cannot_skip_the_email_when_they_open_the_server(self):
		frappe.set_user(self.support)
		self._record_consent()
		SupportSession.start(self.team.name, "Investigating ticket 1", notify_owner=False)
		machine = frappe.get_doc("Virtual Machine", self.site.server)

		with (
			patch.object(type(machine), "get_bench_login_url", return_value="https://pilot.example.test"),
			patch("central.notification.engine.queue_event") as queue_event,
		):
			machine.open_bench("Investigating ticket 1", notify_team=False)

		queue_event.assert_called_once()

	def test_moving_the_server_to_another_team_ends_the_grant(self):
		frappe.set_user(self.support)
		access = frappe.get_doc("Support Access", self._record_consent()["name"])
		SupportSession.start(self.team.name, "Investigating ticket 1", notify_owner=False)
		frappe.set_user("Administrator")
		other_team = (
			frappe.get_doc(
				{
					"doctype": "Team",
					"team_name": f"Moved Access {self.suffix}",
					"owner_user": self.outsider,
					"members": [{"user": self.outsider, "role": "Owner", "status": "Active"}],
				}
			)
			.insert()
			.name
		)

		frappe.db.set_value("Virtual Machine", self.site.server, "team", other_team)
		clear_grants_cache()
		self.assertFalse(can(self.support, self.team.name, "server:console", server=self.site.server))
		frappe.set_user(self.support)
		with self.assertRaises(frappe.ValidationError):
			access.open_site()

	def test_desk_actions_use_the_stored_access_not_the_posted_one(self):
		frappe.set_user(self.support)
		access = frappe.get_doc("Support Access", self._record_consent()["name"])
		access.db_set("status", "Rejected")
		forged = frappe.as_json(access.as_dict() | {"status": "Accepted"})

		# A test has no HTTP request, and the method check reads it.
		with (
			patch("frappe.handler.is_valid_http_method"),
			patch("central.infrastructure.doctype.site.site.Site.get_login_url", return_value=LOGIN_URL),
		):
			with self.assertRaises(frappe.PermissionError):
				run_doc_method(method="open_site", docs=forged)
			with self.assertRaises(frappe.ValidationError):
				run_doc_method(method="revoke", docs=forged)
		self.assertEqual(frappe.db.get_value("Support Access", access.name, "status"), "Rejected")

	def test_the_ticket_hears_the_answer(self):
		frappe.set_user(self.support)
		access = self._record_consent()["name"]

		add_helpdesk_note(access)
		self.helpdesk.add_ticket_comment.assert_called_once()
		self.assertEqual(self.helpdesk.add_ticket_comment.call_args.args[0], self.ticket)

	def test_support_and_the_team_read_support_access_and_nobody_writes_it(self):
		access = self._record_consent()["name"]
		for user, may_read in ((self.support, True), (self.owner, True), (self.outsider, False)):
			frappe.set_user(user)
			self.assertEqual(frappe.has_permission("Support Access", "read", access), may_read, user)
			self.assertFalse(frappe.has_permission("Support Access", "write", access), user)

		frappe.set_user(self.owner)
		for call in (
			lambda: record_site_access_consent(self.ticket),
			lambda: request_site_access(self.ticket, "x"),
		):
			with self.assertRaises(frappe.PermissionError):
				call()

	def test_only_the_configured_helpdesk_caller_asks_for_access_and_never_signs_in(self):
		helpdesk = ensure_user("access.helpdesk@example.test")
		frappe.get_doc("User", helpdesk).add_roles("Staff Viewer")
		frappe.set_user(helpdesk)
		for call in (
			lambda: record_site_access_consent(self.ticket),
			lambda: request_site_access(self.ticket, "x"),
		):
			with self.assertRaises(frappe.PermissionError):
				call()

		set_helpdesk_caller(self, helpdesk)
		access = frappe.get_doc("Support Access", record_site_access_consent(self.ticket)["name"])
		self.assertEqual(access.status, "Accepted")

		with patch("central.infrastructure.doctype.site.site.Site.get_login_url", return_value=LOGIN_URL):
			for action in (access.open_site, access.revoke):
				with self.assertRaises(frappe.PermissionError, msg=action.__name__):
					action()

	def test_only_helpdesk_may_record_consent(self):
		for user in (self.support, "Administrator"):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError, msg=user):
				record_site_access_consent(self.ticket)
		self.assertFalse(frappe.db.exists("Support Access", {"ticket": self.ticket}))

		self.assertEqual(self._record_consent()["status"], "Accepted")

	def test_an_answer_changed_after_the_ticket_was_raised_gives_no_access(self):
		for outcome in (True, HelpdeskUnavailable("down")):
			self.helpdesk.has_ticket_field_changes.side_effect = (
				outcome if isinstance(outcome, Exception) else None
			)
			self.helpdesk.has_ticket_field_changes.return_value = outcome
			with self.assertRaises((frappe.PermissionError, HelpdeskUnavailable), msg=outcome):
				self._record_consent()
		self.assertFalse(frappe.db.exists("Support Access", {"ticket": self.ticket}))
		self.helpdesk.has_ticket_field_changes.assert_called_with(
			self.ticket, ("custom_allow_database_access", "custom_server_name", "custom_site_name")
		)

	def test_helpdesk_reads_field_changes_from_the_ticket_versions(self):
		client = HelpdeskClient("https://helpdesk.example.test", "key", "secret")
		cases = (
			([{"data": '{"changed": [["custom_site_name", null, "a.example.test"]]}'}], True),
			([{"data": '{"changed": [["status", "Open", "Replied"]]}'}, {"data": "{}"}], False),
			([], False),
		)
		for versions, expected in cases:
			with patch.object(client, "call", return_value=versions):
				self.assertEqual(
					client.has_ticket_field_changes("1", ("custom_site_name",)), expected, versions
				)
		with patch.object(client, "call", return_value={}), self.assertRaises(HelpdeskRequestFailed):
			client.has_ticket_field_changes("1", ("custom_site_name",))

	def test_the_team_lists_its_open_support_access_in_the_console(self):
		access = self._record_consent()["name"]
		other = self._other_team_access()

		frappe.set_user(self.owner)
		rows = list_support_access(self.team.name)
		self.assertEqual([(row["name"], row["can_answer"]) for row in rows], [(access, True)])
		assert_matches_model(self, rows[0], TeamSupportAccess)
		self.assertNotIn(other, [row["name"] for row in rows])

		frappe.set_user(self.viewer)
		self.assertEqual([row["can_answer"] for row in list_support_access(self.team.name)], [False])

		frappe.set_user(self.outsider)
		with self.assertRaises(frappe.PermissionError):
			list_support_access(self.team.name)

	def test_a_member_scoped_to_one_server_sees_only_its_access(self):
		other_server = ensure_server(f"access-other-{self.suffix}", self.team.name)
		scoped = ensure_user(f"access.scoped.{self.suffix}@example.test")
		self.team.append(
			"members",
			{
				"user": scoped,
				"role": "Developer",
				"resource_type": "Server",
				"resource_name": self.site.server,
				"status": "Active",
			},
		)
		self.team.save()
		clear_grants_cache()
		mine = self._open_access(self.team.name, self.site.server)
		theirs = self._open_access(self.team.name, other_server)

		frappe.set_user(scoped)
		self.assertEqual([row["name"] for row in list_support_access(self.team.name)], [mine])
		self.assertTrue(frappe.get_doc("Support Access", mine).has_permission("read"))
		self.assertFalse(frappe.get_doc("Support Access", theirs).has_permission("read"))

	def test_a_closed_or_ended_access_is_not_listed(self):
		access = frappe.get_doc("Support Access", self._record_consent()["name"])
		access.db_set("access_allowed_till", now_datetime() - timedelta(minutes=1))

		frappe.set_user(self.owner)
		self.assertEqual(list_support_access(self.team.name), [])

	def test_a_member_who_may_allow_access_revokes_it_from_the_console(self):
		access = self._record_consent()["name"]

		frappe.set_user(self.outsider)
		with self.assertRaises(frappe.PermissionError):
			answer_support_access(access, "revoke")
		frappe.set_user(self.viewer)
		with self.assertRaisesRegex(frappe.PermissionError, "cannot end access"):
			answer_support_access(access, "revoke")
		self.assertEqual(frappe.db.get_value("Support Access", access, "status"), "Accepted")

		frappe.set_user(self.owner)
		answer_support_access(access, "revoke")
		self.assertEqual(frappe.db.get_value("Support Access", access, "status"), "Revoked")
		self.assertTrue(self._activity("server.support_access_revoked"))
		with self.assertRaises(frappe.ValidationError):
			answer_support_access(access, "revoke")

	def _other_team_access(self) -> str:
		team = frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": f"Other Access {self.suffix}",
				"owner_user": self.outsider,
				"members": [{"user": self.outsider, "role": "Owner", "status": "Active"}],
			}
		).insert()
		return self._open_access(team.name, ensure_server(f"access-other-{self.suffix}", team.name))

	def _open_access(self, team: str, server: str) -> str:
		return (
			frappe.get_doc(
				{
					"doctype": "Support Access",
					"ticket": f"8{frappe.generate_hash(length=6)}",
					"team": team,
					"server": server,
					"source": "Support Request",
					"reason": "Open access",
					"status": "Accepted",
					"access_allowed_till": now_datetime() + timedelta(days=1),
				}
			)
			.insert()
			.name
		)

	def _record_consent(self) -> dict:
		user = frappe.session.user
		frappe.set_user(self.caller)
		try:
			return record_site_access_consent(self.ticket)
		finally:
			frappe.set_user(user)

	def _ticket(self, raised_by: str) -> dict:
		return {
			"name": self.ticket,
			"owner": raised_by,
			"raised_by": raised_by,
			"customer": self.team.name,
			"custom_allow_database_access": "Yes",
			"custom_server_name": self.site.server,
			"custom_site_name": self.site.name,
		}

	def _other_site(self, server: str | None = None) -> str:
		return (
			frappe.get_doc(
				{
					"doctype": "Site",
					"site_name": f"other-{self.suffix}.example.test",
					"team": self.team.name,
					"server": server or self.site.server,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _link(self, access: SupportAccess, email: str) -> tuple[str, str]:
		query = parse_qs(urlsplit(access.get_link(email)).query)
		return query["email"][0], query["_signature"][0]

	def _activity(self, event: str) -> bool:
		return bool(frappe.db.exists("Activity Event", {"team": self.team.name, "event": event}))
