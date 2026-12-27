# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Notification engine — the dispatch layer that wires Event Types to the feed."""

from typing import ClassVar
from unittest.mock import patch

import frappe

from central.billing.tests.utils import BillingTestCase as IntegrationTestCase
from central.billing.tests.utils import ensure_team, make_user, run_enqueued_inline

TEAM = "team-engine"


_FIXTURE_FIELDS = [
	"category",
	"severity",
	"required_cap",
	"direct_recipients",
	"in_app_title",
	"in_app_body",
	"action_label",
	"action_route",
	"create_in_app",
	"is_critical",
	"reportable_by",
]


class EngineTestBase(IntegrationTestCase):
	_created_event_types: ClassVar[set[str]] = set()
	_displaced_fixtures: ClassVar[list[dict]] = []

	def setUp(self):
		frappe.set_user("Administrator")
		ensure_team(TEAM)
		self.__class__._created_event_types = set()
		self.__class__._displaced_fixtures = []
		self._purge()

	def tearDown(self):
		self._purge()

	def _purge(self):
		frappe.db.delete("Team Notification", {"team": TEAM})
		frappe.db.delete("Notification Digest Setting", {"team": TEAM})
		pref_names = frappe.get_all("User Notification Preference", {"team": TEAM}, pluck="name")
		if pref_names:
			frappe.db.delete("Notification Event Preference", {"parent": ["in", pref_names]})
		created = self.__class__._created_event_types
		if created:
			frappe.db.delete("Notification Event Type", {"name": ["in", list(created)]})
		displaced = self.__class__._displaced_fixtures
		if displaced:
			for record in displaced:
				if not frappe.db.exists("Notification Event Type", record["event_type"]):
					frappe.get_doc({"doctype": "Notification Event Type", **record}).insert(
						ignore_permissions=True
					)
			self.__class__._displaced_fixtures = []
		frappe.db.delete("User Notification Preference", {"team": TEAM})
		frappe.db.commit()

	def _ensure_event_type(
		self,
		event_type,
		*,
		category="Server",
		severity="Warning",
		required_cap="server:view",
		in_app_title="Event happened",
		in_app_body="Something broke",
		direct_recipients="None",
		create_in_app=True,
		action_label=None,
		action_route=None,
		is_critical=False,
		reportable_by="Pilot",
	):
		if frappe.db.exists("Notification Event Type", event_type):
			original = frappe.db.get_value(
				"Notification Event Type", event_type, _FIXTURE_FIELDS, as_dict=True
			)
			if original:
				self.__class__._displaced_fixtures.append(
					{"event_type": event_type, **{k: original[k] for k in _FIXTURE_FIELDS}}
				)
			frappe.db.delete("Notification Event Type", {"name": event_type})
			frappe.db.commit()
		doc = frappe.get_doc(
			{
				"doctype": "Notification Event Type",
				"event_type": event_type,
				"category": category,
				"severity": severity,
				"required_cap": required_cap,
				"in_app_title": in_app_title,
				"in_app_body": in_app_body,
				"direct_recipients": direct_recipients,
				"create_in_app": int(create_in_app),
				"action_label": action_label,
				"action_route": action_route,
				"is_critical": int(is_critical),
				"reportable_by": reportable_by,
			}
		).insert(ignore_permissions=True)
		self.__class__._created_event_types.add(event_type)
		return doc


class TestDispatchCreatesFeedEntry(EngineTestBase):
	def test_resource_event_is_queued_after_commit_and_deduplicated(self):
		from central.notification.engine import dispatch, queue_event

		with patch("central.notification.engine.frappe.enqueue") as enqueue:
			queue_event(
				TEAM,
				"backup_failure",
				reference_doctype="Site",
				reference_name="my-site",
			)

		enqueue.assert_called_once_with(
			dispatch,
			team=TEAM,
			event_type="backup_failure",
			message=None,
			context=None,
			reference_doctype="Site",
			reference_name="my-site",
			affected_user=None,
			queue="short",
			enqueue_after_commit=True,
			job_id="notification:backup_failure:my-site",
			deduplicate=True,
		)

	def test_dispatch_creates_team_notification_with_required_cap(self):
		"""dispatch() writes a Team Notification whose required_cap matches the Event Type registry."""
		self._ensure_event_type("backup_failure")

		from central.notification.engine import dispatch

		dispatch(
			TEAM,
			"backup_failure",
			message="Backup failed",
			reference_doctype="Site",
			reference_name="my-site",
		)

		rows = frappe.get_all(
			"Team Notification",
			{"team": TEAM, "event_type": "backup_failure"},
			[
				"title",
				"message",
				"category",
				"severity",
				"required_cap",
				"reference_doctype",
				"reference_name",
			],
		)
		self.assertEqual(len(rows), 1)
		row = rows[0]
		self.assertEqual(row.required_cap, "server:view")
		self.assertEqual(row.category, "Server")
		self.assertEqual(row.severity, "Warning")
		self.assertEqual(row.reference_doctype, "Site")
		self.assertEqual(row.reference_name, "my-site")

	def test_dispatch_renders_jinja_title_and_body(self):
		"""The in-app title and body are rendered from the Event Type's Jinja templates."""
		self._ensure_event_type(
			"backup_failure",
			in_app_title="Backup failed for {{ reference_name }}",
			in_app_body="Backup on {{ team }} failed: {{ message }}",
		)

		from central.notification.engine import dispatch

		dispatch(
			TEAM,
			"backup_failure",
			message="pg_dump error",
			reference_doctype="Site",
			reference_name="my-site",
		)

		row = frappe.get_all(
			"Team Notification",
			{"team": TEAM, "event_type": "backup_failure"},
			["title", "message"],
		)[0]
		self.assertEqual(row.title, "Backup failed for my-site")
		self.assertIn("pg_dump error", row.message)


class TestDeduplication(EngineTestBase):
	def test_suppresses_duplicate_unread_notification(self):
		"""An unread notification with the same event_type + reference_name blocks a second."""
		self._ensure_event_type("backup_failure")

		from central.notification.engine import dispatch

		first = dispatch(
			TEAM, "backup_failure", message="first", reference_doctype="Site", reference_name="my-site"
		)
		self.assertTrue(first["created"])

		second = dispatch(
			TEAM, "backup_failure", message="second", reference_doctype="Site", reference_name="my-site"
		)
		self.assertFalse(second["created"])
		self.assertEqual(second["reason"], "duplicate")

		count = frappe.db.count("Team Notification", {"team": TEAM, "event_type": "backup_failure"})
		self.assertEqual(count, 1)

	def test_allows_same_event_after_window_expires(self):
		"""Once the dedup window expires, a new notification can be created."""
		self._ensure_event_type("backup_failure")

		from central.notification.engine import DEDUP_WINDOW_MINUTES, dispatch

		result = dispatch(
			TEAM, "backup_failure", message="first", reference_doctype="Site", reference_name="my-site"
		)
		self.assertTrue(result["created"])

		# Second dispatch within the window is suppressed.
		suppressed = dispatch(
			TEAM, "backup_failure", message="second", reference_doctype="Site", reference_name="my-site"
		)
		self.assertFalse(suppressed["created"])
		self.assertEqual(suppressed["reason"], "duplicate")

		# Simulate window expiry by moving the first notification's creation
		# timestamp outside the window.
		cutoff = frappe.utils.add_to_date(None, minutes=-(DEDUP_WINDOW_MINUTES + 1))
		frappe.db.set_value("Team Notification", result["notification"], "creation", cutoff)

		third = dispatch(
			TEAM, "backup_failure", message="third", reference_doctype="Site", reference_name="my-site"
		)
		self.assertTrue(third["created"])

	def test_allows_different_reference_name(self):
		"""Different reference_name values are not considered duplicates."""
		self._ensure_event_type("backup_failure")

		from central.notification.engine import dispatch

		dispatch(TEAM, "backup_failure", message="a", reference_doctype="Site", reference_name="site-a")
		second = dispatch(
			TEAM, "backup_failure", message="b", reference_doctype="Site", reference_name="site-b"
		)
		self.assertTrue(second["created"])
		self.assertEqual(frappe.db.count("Team Notification", {"team": TEAM}), 2)

	def test_allows_same_event_without_reference_name(self):
		"""Events without a reference_name are never deduplicated."""
		self._ensure_event_type("team_suspension")

		from central.notification.engine import dispatch

		dispatch(TEAM, "team_suspension", message="first")
		second = dispatch(TEAM, "team_suspension", message="second")
		self.assertTrue(second["created"])
		self.assertEqual(frappe.db.count("Team Notification", {"team": TEAM}), 2)

	def test_allows_new_incident_after_state_change(self):
		"""A different event type for the same ref signals state change — not a duplicate."""
		self._ensure_event_type("backup_failure")
		self._ensure_event_type("site_recovered")

		from central.notification.engine import dispatch

		first = dispatch(
			TEAM, "backup_failure", message="down", reference_doctype="Site", reference_name="my-site"
		)
		self.assertTrue(first["created"])

		# State changes: recovery event for the same reference.
		recovery = dispatch(
			TEAM, "site_recovered", message="back up", reference_doctype="Site", reference_name="my-site"
		)
		self.assertTrue(recovery["created"])

		# Same failure again — state changed since first occurrence → allowed.
		second = dispatch(
			TEAM, "backup_failure", message="down again", reference_doctype="Site", reference_name="my-site"
		)
		self.assertTrue(second["created"])

	def test_suppresses_when_state_unchanged(self):
		"""Same event repeated without state change is still deduped."""
		self._ensure_event_type("backup_failure")
		self._ensure_event_type("site_recovered")

		from central.notification.engine import dispatch

		dispatch(TEAM, "backup_failure", message="first", reference_doctype="Site", reference_name="my-site")

		# Different reference — unrelated, not a state change for my-site.
		dispatch(
			TEAM, "site_recovered", message="other", reference_doctype="Site", reference_name="other-site"
		)

		# Same failure, same ref, no state change for my-site → suppressed.
		dup = dispatch(
			TEAM, "backup_failure", message="second", reference_doctype="Site", reference_name="my-site"
		)
		self.assertFalse(dup["created"])
		self.assertEqual(dup["reason"], "duplicate")


class TestEmailFanout(EngineTestBase):
	def setUp(self):
		super().setUp()
		self.user_a = make_user("fanout-a@example.com")
		self.user_b = make_user("fanout-b@example.com")
		self._add_members([self.user_a, self.user_b])
		# The emails go out from a job after commit; run it in place.
		self.enqueue = self.enterContext(
			patch("central.notification.engine.frappe.enqueue", side_effect=run_enqueued_inline)
		)

	def test_emails_wait_for_the_commit(self):
		self._ensure_event_type("payment_failure", category="Billing", required_cap="billing:view")

		from central.notification.engine import dispatch, send_notification_emails

		dispatch(TEAM, "payment_failure", message="Card declined")
		self.assertEqual(self.enqueue.call_args.args[0], send_notification_emails)
		self.assertTrue(self.enqueue.call_args.kwargs["enqueue_after_commit"])

	def _add_members(self, users):
		"""Add users as active members of the test team (non-owner roles)."""
		team = frappe.get_doc("Team", TEAM)
		for u in users:
			team.append("members", {"user": u, "role": "Billing", "status": "Active"})
		team.save(ignore_permissions=True)

	@patch("central.notification.engine.frappe.sendmail")
	def test_email_says_the_in_app_sentence_with_the_team_name(self, mock_sendmail):
		self._ensure_event_type(
			"member_joined",
			category="Billing",
			required_cap="billing:view",
			in_app_title="New team member",
			in_app_body="{{ message }} has joined {{ team_name }}.",
		)

		from central.notification.engine import dispatch

		dispatch(TEAM, "member_joined", message="new.member@example.test")

		body = mock_sendmail.call_args.kwargs["message"]
		team_name = frappe.db.get_value("Team", TEAM, "team_name")
		self.assertIn(f"new.member@example.test has joined {team_name}.", body)
		self.assertNotIn("Reason", body)

	@patch("central.notification.engine.frappe.sendmail")
	def test_a_failed_email_is_logged_under_its_event_type(self, mock_sendmail):
		self._ensure_event_type("logged_event", category="Billing", required_cap="billing:view")
		mock_sendmail.side_effect = Exception("smtp down")

		from central.notification.engine import dispatch

		dispatch(TEAM, "logged_event", message="hello")

		self.assertTrue(
			frappe.get_all(
				"Error Log",
				limit=1,
				filters={"method": ("like", "Notification email send failed: logged_event -> %")},
			)
		)

	@patch("central.notification.engine.frappe.sendmail")
	def test_emails_qualified_members(self, mock_sendmail):
		"""All active members with the required capability receive an email."""
		self._ensure_event_type(
			"payment_failure",
			category="Billing",
			severity="Error",
			required_cap="billing:view",
			in_app_title="Payment failed",
			in_app_body="Payment failed",
		)

		from central.notification.engine import dispatch

		dispatch(
			TEAM,
			"payment_failure",
			message="Card declined",
			reference_doctype="Invoice",
			reference_name="INV-1",
		)

		recipients = sorted(
			call.kwargs.get("recipients", call.args[0] if call.args else [])
			for call in mock_sendmail.call_args_list
		)
		self.assertIn([self.user_a], recipients)
		self.assertIn([self.user_b], recipients)

	@patch("central.notification.engine.frappe.sendmail")
	def test_skips_member_with_email_disabled(self, mock_sendmail):
		"""A member with email_enabled=False for the category does not receive an email."""
		self._ensure_event_type(
			"payment_failure",
			category="Billing",
			severity="Error",
			required_cap="billing:view",
			in_app_title="Payment failed",
			in_app_body="Payment failed",
		)
		frappe.get_doc(
			{
				"doctype": "User Notification Preference",
				"user": self.user_a,
				"team": TEAM,
				"category": "Billing",
				"email_enabled": 0,
				"in_app_enabled": 1,
			}
		).insert(ignore_permissions=True)

		from central.notification.engine import dispatch

		dispatch(
			TEAM,
			"payment_failure",
			message="Card declined",
			reference_doctype="Invoice",
			reference_name="INV-1",
		)

		recipients = [
			call.kwargs.get("recipients", call.args[0] if call.args else [])
			for call in mock_sendmail.call_args_list
		]
		self.assertNotIn([self.user_a], recipients)
		self.assertIn([self.user_b], recipients)

	@patch("central.notification.engine.frappe.sendmail")
	def test_skips_member_without_required_capability(self, mock_sendmail):
		"""A member who lacks the required_cap does not receive an email."""
		self._ensure_event_type("backup_failure", required_cap="server:view")
		# Create a custom role with only billing:view (no server:view).
		role = frappe.get_doc(
			{
				"doctype": "Team Role",
				"role_name": f"Billing Only {frappe.generate_hash(4)}",
				"is_system": 0,
				"team": TEAM,
				"capabilities": [{"capability": "billing:view"}],
			}
		).insert(ignore_permissions=True)
		# Re-add user_b with the limited role.
		team = frappe.get_doc("Team", TEAM)
		team.members = [m for m in team.members if m.user != self.user_b]
		team.append("members", {"user": self.user_b, "role": role.name, "status": "Active"})
		team.save(ignore_permissions=True)

		from central.notification.engine import dispatch

		dispatch(
			TEAM,
			"backup_failure",
			message="Backup failed",
			reference_doctype="Site",
			reference_name="my-site",
		)

		all_recipients = [
			r
			for call in mock_sendmail.call_args_list
			for r in (call.kwargs.get("recipients", call.args[0] if call.args else []))
		]
		# user_b (lacking server:view) must not receive an email.
		self.assertNotIn(self.user_b, all_recipients)


class TestPilotFlapEmailLimit(EngineTestBase):
	"""A Pilot reports every failed probe, so the feed is busy but the inbox stops at four."""

	def setUp(self):
		super().setUp()
		self.user_a = make_user("flap-a@example.com")
		self.user_b = make_user("flap-b@example.com")
		team = frappe.get_doc("Team", TEAM)
		for user in (self.user_a, self.user_b):
			team.append("members", {"user": user, "role": "Billing", "status": "Active"})
		team.save(ignore_permissions=True)
		self.enqueue = self.enterContext(patch("central.notification.engine.frappe.enqueue"))

	def _ensure_pilot_events(self):
		self._ensure_event_type("site_unavailable", required_cap="billing:view")
		self._ensure_event_type("site_recovered", required_cap="billing:view")

	def _dispatch(self, event, message="down", reference_name="acme.frappe.cloud", team=TEAM):
		from central.notification.engine import dispatch

		return dispatch(
			team,
			event,
			message=message,
			reference_doctype="Site",
			reference_name=reference_name,
		)

	def _flap(self, reference_name="acme.frappe.cloud", team=TEAM):
		return [
			self._dispatch("site_unavailable", message="down", reference_name=reference_name, team=team),
			self._dispatch("site_recovered", message="up", reference_name=reference_name, team=team),
			self._dispatch("site_unavailable", message="down", reference_name=reference_name, team=team),
			self._dispatch("site_recovered", message="up", reference_name=reference_name, team=team),
		]

	def test_the_fifth_alert_for_a_reference_sends_no_email(self):
		self._ensure_pilot_events()

		for result in self._flap():
			self.assertTrue(result["created"])
			self.assertGreater(result["emails_queued"], 0)

		fifth = self._dispatch("site_unavailable", message="down again")

		self.assertTrue(fifth["created"])
		self.assertEqual(fifth["emails_queued"], 0)
		self.assertEqual(fifth["email_attempted"], 0)
		self.assertEqual(frappe.db.count("Team Notification", {"team": TEAM}), 5)

	def test_email_resumes_after_the_window(self):
		from central.notification.engine import DEDUP_WINDOW_MINUTES

		self._ensure_pilot_events()
		self._flap()

		cutoff = frappe.utils.add_to_date(None, minutes=-(DEDUP_WINDOW_MINUTES + 1))
		for name in frappe.get_all("Team Notification", {"team": TEAM}, pluck="name"):
			frappe.db.set_value("Team Notification", name, "creation", cutoff)

		again = self._dispatch("site_unavailable", message="down again")

		self.assertTrue(again["created"])
		self.assertGreater(again["emails_queued"], 0)

	def test_another_reference_on_the_same_team_still_emails(self):
		self._ensure_pilot_events()
		self._flap()

		other = self._dispatch("site_unavailable", reference_name="other.frappe.cloud")

		self.assertGreater(other["emails_queued"], 0)

	def test_the_same_reference_on_another_server_still_emails(self):
		from central.notification.engine import get_event_type, is_flapping

		self._ensure_pilot_events()
		for _ in range(4):
			row = frappe.get_doc(
				{
					"doctype": "Team Notification",
					"team": TEAM,
					"title": "down",
					"event_type": "site_unavailable",
					"reference_name": "main",
					"server": "vm-a",
				}
			)
			row.flags.ignore_links = True
			row.insert(ignore_permissions=True)

		event = get_event_type("site_unavailable")
		self.assertTrue(is_flapping(TEAM, event, "main", "vm-a"))
		self.assertFalse(is_flapping(TEAM, event, "main", "vm-b"))

	def test_the_same_reference_on_another_team_still_emails(self):
		other_team = ensure_team("team-engine-other")
		team = frappe.get_doc("Team", other_team)
		if self.user_a not in [member.user for member in team.members]:
			team.append("members", {"user": self.user_a, "role": "Billing", "status": "Active"})
			team.save(ignore_permissions=True)

		self._ensure_pilot_events()
		self._flap()

		other = self._dispatch("site_unavailable", team=other_team)

		self.assertGreater(other["emails_queued"], 0)

	def test_a_non_pilot_event_with_four_prior_alerts_still_emails(self):
		self._ensure_pilot_events()
		self._ensure_event_type("backup_failure", required_cap="billing:view", reportable_by=None)
		self._flap()

		backup = self._dispatch("backup_failure", message="backup failed")

		self.assertGreater(backup["emails_queued"], 0)

	def test_on_doctype_update_adds_the_flap_index(self):
		from central.notification.doctype.team_notification.team_notification import on_doctype_update

		on_doctype_update()

		self.assertTrue(frappe.db.has_index("tabTeam Notification", "team_reference_name_creation_index"))


class TestSaveUserPreferences(EngineTestBase):
	def setUp(self):
		super().setUp()
		self.user = make_user("prefs-user@example.com")
		team = frappe.get_doc("Team", TEAM)
		team.append("members", {"user": self.user, "role": "Viewer", "status": "Active"})
		team.save(ignore_permissions=True)
		frappe.set_user(self.user)

	def test_saves_digest_and_event_overrides(self):
		from central.notification.api import save_user_preferences
		from central.notification.doctype.notification_digest_setting.notification_digest_setting import (
			NotificationDigestSetting,
		)

		save_user_preferences(
			team=TEAM,
			preferences=[
				{
					"category": "Billing",
					"email_enabled": 1,
					"in_app_enabled": 1,
					"frequency": "Daily",
					"events": [
						{"event_type": "payment_success", "email_enabled": 0},
						{"event_type": "payment_failure", "email_enabled": 1},
					],
				}
			],
			digest_hour=7,
		)

		name = frappe.db.get_value(
			"User Notification Preference",
			{"user": self.user, "team": TEAM, "category": "Billing"},
		)
		pref = frappe.db.get_value("User Notification Preference", name, ["frequency"], as_dict=True)
		self.assertEqual(pref.frequency, "Daily")
		self.assertEqual(NotificationDigestSetting.get_hour(self.user, TEAM), 7)
		events = frappe.get_all(
			"Notification Event Preference",
			filters={"parent": name},
			fields=["event_type", "email_enabled"],
		)
		self.assertEqual(events, [{"event_type": "payment_success", "email_enabled": 0}])

	def test_get_returns_the_digest_default_before_the_first_save(self):
		from central.notification.api import get_user_preferences
		from central.notification.doctype.notification_digest_setting.notification_digest_setting import (
			NotificationDigestSetting,
		)

		self.assertEqual(get_user_preferences(TEAM)["digest_hour"], NotificationDigestSetting.default_hour())

	def test_get_returns_catalog_and_event_overrides(self):
		from central.notification.api import get_user_preferences, save_user_preferences

		save_user_preferences(
			team=TEAM,
			preferences=[
				{
					"category": "Billing",
					"email_enabled": 1,
					"in_app_enabled": 1,
					"frequency": "Weekly",
					"events": [{"event_type": "payment_success", "email_enabled": 0}],
				}
			],
			digest_hour=9,
		)

		out = get_user_preferences(TEAM)
		billing = next(pref for pref in out["preferences"] if pref["category"] == "Billing")
		self.assertEqual(billing["frequency"], "Weekly")
		self.assertEqual(out["digest_hour"], 9)
		self.assertEqual(billing["events"], [{"event_type": "payment_success", "email_enabled": 0}])
		catalog = {
			group["category"]: [event["event_type"] for event in group["events"]] for group in out["catalog"]
		}
		self.assertNotIn("Billing", catalog)
		self.assertIn("backup_failure", catalog["Server"])
		self.assertIn("role_change", catalog["Team"])
		self.assertNotIn("member_joined", catalog["Team"])
		server = next(group for group in out["catalog"] if group["category"] == "Server")
		titles = {event["event_type"]: event["title"] for event in server["events"]}
		self.assertEqual(titles["backup_failure"], "Backup failure")

	def test_rejects_event_from_another_category(self):
		from central.notification.api import save_user_preferences

		with self.assertRaises(frappe.ValidationError):
			save_user_preferences(
				team=TEAM,
				preferences=[
					{
						"category": "Server",
						"email_enabled": 1,
						"in_app_enabled": 1,
						"events": [{"event_type": "payment_success", "email_enabled": 0}],
					}
				],
			)

	def test_rejects_duplicate_event_override(self):
		from central.notification.api import save_user_preferences

		with self.assertRaises(frappe.ValidationError):
			save_user_preferences(
				team=TEAM,
				preferences=[
					{
						"category": "Billing",
						"email_enabled": 1,
						"in_app_enabled": 1,
						"events": [
							{"event_type": "payment_success", "email_enabled": 0},
							{"event_type": "payment_success", "email_enabled": 0},
						],
					}
				],
			)

	def test_critical_event_with_category_email_off_reaches_only_the_owner(self):
		from central.notification.engine import _is_emailed_instantly

		event = frappe._dict(name="server_failed", is_critical=1, create_in_app=1, direct_recipients="None")
		preference = {"email_enabled": False, "frequency": "Daily", "events": {"server_failed": False}}

		self.assertTrue(_is_emailed_instantly(preference, event, is_owner=True))
		self.assertFalse(_is_emailed_instantly(preference, event))
		self.assertFalse(_is_emailed_instantly(preference, frappe._dict(event, is_critical=0), is_owner=True))
		self.assertTrue(_is_emailed_instantly({**preference, "email_enabled": True}, event))

	def test_pilot_patch_marks_server_events_once_and_leaves_other_categories(self):
		from central.patches.v0_0.mark_pilot_reportable_events import execute

		self._ensure_event_type("patch_server_event", reportable_by="None")
		self._ensure_event_type("patch_billing_event", category="Billing", reportable_by="None")

		for _run in range(2):
			execute()

		server, billing = (
			frappe.db.get_value("Notification Event Type", name, "reportable_by")
			for name in ("patch_server_event", "patch_billing_event")
		)
		self.assertEqual((server, billing), ("Pilot", "None"))

	def test_saves_one_digest_hour_for_all_categories(self):
		from central.notification.api import save_user_preferences
		from central.notification.doctype.notification_digest_setting.notification_digest_setting import (
			NotificationDigestSetting,
		)

		base = {"email_enabled": 1, "in_app_enabled": 1}
		save_user_preferences(team=TEAM, preferences=[{**base, "category": "Billing"}], digest_hour=14)
		save_user_preferences(team=TEAM, preferences=[{**base, "category": "Server"}])
		save_user_preferences(
			team=TEAM,
			preferences=[{**base, "category": "Team"}],
			digest_hour=9,
		)

		self.assertEqual(NotificationDigestSetting.get_hour(frappe.session.user, TEAM), 9)
		self.assertEqual(
			frappe.db.count("Notification Digest Setting", {"user": frappe.session.user, "team": TEAM}),
			1,
		)

	def test_a_save_without_events_keeps_the_muted_events(self):
		from central.notification.api import save_user_preferences

		base = {"category": "Billing", "email_enabled": 1, "in_app_enabled": 1}
		muted = [{"event_type": "payment_success", "email_enabled": 0}]
		save_user_preferences(team=TEAM, preferences=[{**base, "events": muted}])
		save_user_preferences(team=TEAM, preferences=[base])

		name = frappe.db.get_value(
			"User Notification Preference", {"user": frappe.session.user, "team": TEAM, "category": "Billing"}
		)
		self.assertEqual(
			frappe.get_all("Notification Event Preference", {"parent": name}, pluck="event_type"),
			["payment_success"],
		)

	def test_a_non_member_cannot_save_preferences(self):
		from central.notification.api import save_user_preferences

		outsider = make_user("preference-outsider@example.com")
		frappe.set_user(outsider)
		self.addCleanup(frappe.set_user, "Administrator")

		with self.assertRaises(frappe.PermissionError):
			save_user_preferences(
				team=TEAM, preferences=[{"category": "Billing", "email_enabled": 1, "in_app_enabled": 1}]
			)

	def test_rejects_an_unsupported_frequency(self):
		from central.notification.api import save_user_preferences

		with self.assertRaises(frappe.ValidationError):
			save_user_preferences(
				team=TEAM,
				preferences=[
					{
						"category": "Billing",
						"email_enabled": 1,
						"in_app_enabled": 1,
						"frequency": "Hourly",
					}
				],
			)

	def test_a_save_without_frequency_keeps_the_stored_choice(self):
		from central.notification.api import save_user_preferences
		from central.notification.doctype.notification_digest_setting.notification_digest_setting import (
			NotificationDigestSetting,
		)

		base = {"category": "Billing", "email_enabled": 1, "in_app_enabled": 1}
		save_user_preferences(team=TEAM, preferences=[{**base, "frequency": "Weekly"}], digest_hour=6)
		save_user_preferences(team=TEAM, preferences=[{**base, "email_enabled": 0}])

		saved = frappe.db.get_value(
			"User Notification Preference",
			{"user": frappe.session.user, "team": TEAM, "category": "Billing"},
			["frequency", "email_enabled"],
			as_dict=True,
		)
		self.assertEqual((saved.frequency, saved.email_enabled), ("Weekly", 0))
		self.assertEqual(NotificationDigestSetting.get_hour(frappe.session.user, TEAM), 6)

	def test_saves_midnight_as_a_digest_hour(self):
		from central.notification.api import save_user_preferences
		from central.notification.doctype.notification_digest_setting.notification_digest_setting import (
			NotificationDigestSetting,
		)

		save_user_preferences(
			team=TEAM,
			preferences=[{"category": "Billing", "email_enabled": 1, "in_app_enabled": 1}],
			digest_hour=0,
		)

		self.assertEqual(NotificationDigestSetting.get_hour(self.user, TEAM), 0)

	def test_rejects_a_fractional_digest_hour(self):
		from central.notification.doctype.notification_digest_setting.notification_digest_setting import (
			NotificationDigestSetting,
		)

		with self.assertRaises(frappe.ValidationError):
			NotificationDigestSetting.upsert(self.user, TEAM, 7.5)

	def test_rejects_a_digest_hour_outside_the_day(self):
		from central.notification.api import save_user_preferences

		for digest_hour in (24, -1):
			with self.subTest(digest_hour=digest_hour), self.assertRaises(frappe.ValidationError):
				save_user_preferences(
					team=TEAM,
					preferences=[
						{
							"category": "Billing",
							"email_enabled": 1,
							"in_app_enabled": 1,
							"frequency": "Daily",
						}
					],
					digest_hour=digest_hour,
				)

	def test_creates_preferences_for_user(self):
		"""save_user_preferences creates UserNotificationPreference records."""
		from central.notification.api import save_user_preferences

		save_user_preferences(
			team=TEAM,
			preferences=[
				{"category": "Billing", "email_enabled": 1, "in_app_enabled": 0},
				{"category": "Server", "email_enabled": 0, "in_app_enabled": 1},
			],
		)

		billing = frappe.db.get_value(
			"User Notification Preference",
			{"user": self.user, "team": TEAM, "category": "Billing"},
			["email_enabled", "in_app_enabled"],
			as_dict=True,
		)
		server = frappe.db.get_value(
			"User Notification Preference",
			{"user": self.user, "team": TEAM, "category": "Server"},
			["email_enabled", "in_app_enabled"],
			as_dict=True,
		)
		self.assertTrue(billing.email_enabled)
		self.assertFalse(billing.in_app_enabled)
		self.assertFalse(server.email_enabled)
		self.assertTrue(server.in_app_enabled)

	def test_updates_existing_preferences(self):
		"""Re-saving upserts the existing preference row."""
		from central.notification.api import save_user_preferences

		save_user_preferences(
			team=TEAM,
			preferences=[{"category": "Billing", "email_enabled": 1, "in_app_enabled": 1}],
		)
		save_user_preferences(
			team=TEAM,
			preferences=[{"category": "Billing", "email_enabled": 0, "in_app_enabled": 1}],
		)

		pref = frappe.db.get_value(
			"User Notification Preference",
			{"user": self.user, "team": TEAM, "category": "Billing"},
			["email_enabled", "in_app_enabled"],
			as_dict=True,
		)
		self.assertFalse(pref.email_enabled)
		self.assertTrue(pref.in_app_enabled)
		# Must be exactly one row, not two.
		count = frappe.db.count(
			"User Notification Preference",
			{"user": self.user, "team": TEAM, "category": "Billing"},
		)
		self.assertEqual(count, 1)

	def test_returns_saved_preferences(self):
		"""The endpoint returns the saved preferences for confirmation."""
		from central.notification.api import save_user_preferences

		out = save_user_preferences(
			team=TEAM,
			preferences=[{"category": "Billing", "email_enabled": 1, "in_app_enabled": 0}],
		)
		self.assertTrue(out["saved"])
		self.assertEqual(len(out["preferences"]), 1)
		self.assertEqual(out["preferences"][0]["category"], "Billing")

	def test_rejects_an_unsupported_category(self):
		from central.notification.api import save_user_preferences

		with self.assertRaises(frappe.ValidationError):
			save_user_preferences(
				team=TEAM,
				preferences=[{"category": "Other", "email_enabled": 1, "in_app_enabled": 1}],
			)


class TestCapabilityFilteredList(EngineTestBase):
	def setUp(self):
		super().setUp()
		self.user_billing_only = make_user("list-billing-only@example.com")
		self.user_viewer = make_user("list-viewer@example.com")
		# Custom role with only billing:view (no server:view) for the billing user.
		billing_only_role = frappe.get_doc(
			{
				"doctype": "Team Role",
				"role_name": f"Billing Only {frappe.generate_hash(4)}",
				"is_system": 0,
				"team": TEAM,
				"capabilities": [{"capability": "billing:view"}],
			}
		).insert(ignore_permissions=True)
		team = frappe.get_doc("Team", TEAM)
		team.append(
			"members", {"user": self.user_billing_only, "role": billing_only_role.name, "status": "Active"}
		)
		team.append("members", {"user": self.user_viewer, "role": "Viewer", "status": "Active"})
		team.save(ignore_permissions=True)

	def test_list_filters_by_required_cap(self):
		"""A notification with required_cap=billing:view is invisible to a user lacking it."""
		self._ensure_event_type("payment_failure", category="Billing", required_cap="billing:view")
		self._ensure_event_type("backup_failure", category="Server", required_cap="server:view")

		from central.notification.engine import dispatch

		dispatch(
			TEAM,
			"payment_failure",
			message="Card declined",
			reference_doctype="Invoice",
			reference_name="INV-1",
		)
		dispatch(
			TEAM,
			"backup_failure",
			message="Backup failed",
			reference_doctype="Site",
			reference_name="my-site",
		)

		from central import notification as feed

		# Viewer has server:view but not billing:view — should see only backup_failure.
		out = feed.list_notifications(TEAM, user=self.user_viewer)
		event_types = [i.event_type for i in out["items"]]
		self.assertIn("backup_failure", event_types)
		self.assertNotIn("payment_failure", event_types)

		# Billing-only has billing:view but not server:view — should see only payment_failure.
		out = feed.list_notifications(TEAM, user=self.user_billing_only)
		event_types = [i.event_type for i in out["items"]]
		self.assertIn("payment_failure", event_types)
		self.assertNotIn("backup_failure", event_types)


class TestReportPilotEvent(EngineTestBase):
	def setUp(self):
		super().setUp()
		self._ensure_event_type(
			"backup_failure",
			category="Server",
			severity="Warning",
			required_cap="server:view",
			in_app_title="Backup failed for {{ reference_name }}",
			in_app_body="{{ message }}",
		)

	def test_pilot_event_creates_notification(self):
		"""A valid pilot event dispatches through the engine and creates a notification."""

		class FakeCredential:
			name = "pilot-test"
			team = TEAM
			server = None

		fake = FakeCredential()

		with (
			patch("central.api.pilot.PilotCredential.verify", return_value=fake),
			patch("frappe.get_request_header", return_value="fake-token"),
		):
			from central.notification.api import report_pilot_event

			out = report_pilot_event(
				event_type="backup_failure",
				message="pg_dump exited with code 1",
				reference_doctype="Site",
				reference_name="my-site",
				context={"error_code": "DISK_FULL"},
			)
		self.assertTrue(out["created"])

		rows = frappe.get_all(
			"Team Notification",
			{"team": TEAM, "event_type": "backup_failure"},
			["title", "message", "reference_name", "required_cap"],
		)
		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0].reference_name, "my-site")
		self.assertEqual(rows[0].required_cap, "server:view")

	def _report_with_limit(self, credential: str, reference_name: str | None = None) -> dict:
		"""Send one event in a request, because the limit counts only requests."""
		from central.notification.api import report_pilot_event

		verified = frappe._dict(name=credential, team=TEAM, server=None)
		with (
			patch("central.api.pilot.PilotCredential.verify", return_value=verified),
			patch("frappe.get_request_header", return_value="fake-token"),
			patch.object(frappe.local, "request", frappe._dict(method="POST", headers={}), create=True),
			patch.object(
				# A caller that names another credential in the body still counts against its own.
				frappe.local,
				"form_dict",
				frappe._dict(pilot_credential=frappe.generate_hash()),
			),
		):
			return report_pilot_event("backup_failure", message="disk full", reference_name=reference_name)

	def test_a_pilot_event_without_a_reference_is_deduplicated(self):
		credential = f"pilot-{frappe.generate_hash()}"

		first = self._report_with_limit(credential)
		repeat = self._report_with_limit(credential)

		self.assertTrue(first["created"])
		self.assertEqual((repeat["created"], repeat["reason"]), (False, "duplicate"))

	def test_a_burst_from_one_credential_is_told_and_then_limited(self):
		noisy, quiet = f"pilot-{frappe.generate_hash()}", f"pilot-{frappe.generate_hash()}"

		self.assertTrue(self._report_with_limit(noisy, "site-1")["created"])
		with patch("central.notification.engine.dispatch") as dispatch:
			for number in range(2, 61):
				self._report_with_limit(noisy, f"site-{number}")
		self.assertEqual(dispatch.call_count, 59)
		with self.assertRaises(frappe.RateLimitExceededError):
			self._report_with_limit(noisy, "site-61")

		self.assertTrue(self._report_with_limit(quiet, "quiet-site")["created"])

	def test_pilot_event_refuses_non_server_category(self):
		"""A pilot may only raise Server-domain events; a Billing event type is refused
		so a bench can't fan out billing emails to the team."""
		self._ensure_event_type(
			"payment_failure",
			category="Billing",
			severity="Error",
			required_cap="billing:view",
			in_app_title="Payment failed",
			in_app_body="{{ message }}",
		)

		class FakeCredential:
			name = "pilot-test"
			team = TEAM

		with (
			patch("central.api.pilot.PilotCredential.verify", return_value=FakeCredential()),
			patch("frappe.get_request_header", return_value="fake-token"),
		):
			from central.notification.api import report_pilot_event

			with self.assertRaises(frappe.PermissionError):
				report_pilot_event(event_type="payment_failure", message="x")

	def test_pilot_event_refuses_event_without_pilot_flag(self):
		self._ensure_event_type("event_not_from_pilot", reportable_by="None")

		class FakeCredential:
			name = "pilot-test"
			team = TEAM

		with (
			patch("central.api.pilot.PilotCredential.verify", return_value=FakeCredential()),
			patch("frappe.get_request_header", return_value="fake-token"),
		):
			from central.notification.api import report_pilot_event

			with self.assertRaises(frappe.PermissionError):
				report_pilot_event(event_type="event_not_from_pilot", message="x")

	def test_pilot_resource_alert_is_accepted_with_the_shipped_fixture(self):
		"""Pilot's sustained resource alert must match a Server-category fixture, and the
		shipped settings must render a feed entry from Pilot's payload."""
		fixture_path = frappe.get_app_path("central", "fixtures", "notification_event_type.json")
		fixture = next(
			record
			for record in frappe.parse_json(frappe.read_file(fixture_path))
			if record["name"] == "resource_limit_breached"
		)
		self._ensure_event_type(
			"resource_limit_breached", **{field: fixture[field] for field in _FIXTURE_FIELDS}
		)

		class FakeCredential:
			name = "pilot-test"
			team = TEAM
			server = None

		with (
			patch("central.api.pilot.PilotCredential.verify", return_value=FakeCredential()),
			patch("frappe.get_request_header", return_value="fake-token"),
		):
			from central.notification.api import report_pilot_event

			out = report_pilot_event(
				event_type="resource_limit_breached",
				message="my-bench: cpu_usage_limit at 95.0%",
				context={"bench": "my-bench", "breached_limits": []},
			)
		self.assertTrue(out["created"])

		row = frappe.get_all(
			"Team Notification",
			{"team": TEAM, "event_type": "resource_limit_breached"},
			["title", "message", "action_label", "action_route"],
		)[0]
		self.assertEqual(row.title, "Resource limit reached: my-bench")
		self.assertEqual(row.message, "my-bench: cpu_usage_limit at 95.0%")
		self.assertEqual((row.action_label, row.action_route), ("View server", "/servers/"))

	def test_pilot_certificate_alerts_are_accepted_with_the_shipped_fixture(self):
		"""Pilot sends certificate_expiry and certificate_failed with the domains of the certificate."""
		fixture_path = frappe.get_app_path("central", "fixtures", "notification_event_type.json")
		fixtures = {record["name"]: record for record in frappe.parse_json(frappe.read_file(fixture_path))}

		class FakeCredential:
			name = "pilot-test"
			team = TEAM
			server = None

		for event_type, title in (
			("certificate_expiry", "Certificate not renewing: a.example.com, b.example.com"),
			("certificate_failed", "Certificate failed: a.example.com, b.example.com"),
		):
			with self.subTest(event_type):
				self._ensure_event_type(
					event_type, **{field: fixtures[event_type][field] for field in _FIXTURE_FIELDS}
				)
				with (
					patch("central.api.pilot.PilotCredential.verify", return_value=FakeCredential()),
					patch("frappe.get_request_header", return_value="fake-token"),
				):
					from central.notification.api import report_pilot_event

					out = report_pilot_event(
						event_type=event_type,
						message="The certificate for a.example.com, b.example.com expired and has not renewed.",
						context={"bench": "my-bench", "domains": ["a.example.com", "b.example.com"]},
					)
				self.assertTrue(out["created"])
				row = frappe.get_all(
					"Team Notification", {"team": TEAM, "event_type": event_type}, ["title", "action_route"]
				)[0]
				self.assertEqual((row.title, row.action_route), (title, "/servers/"))


class TestTemplateContext(EngineTestBase):
	def test_reference_doctype_in_template_context(self):
		"""reference_doctype is available as a Jinja template variable."""
		self._ensure_event_type(
			"backup_failure",
			in_app_title="Backup failed for {{ reference_name }} ({{ reference_doctype }})",
			in_app_body="Type: {{ reference_doctype }}, Name: {{ reference_name }}",
		)

		from central.notification.engine import dispatch

		dispatch(
			TEAM,
			"backup_failure",
			message="pg_dump error",
			reference_doctype="Site",
			reference_name="my-site",
		)

		row = frappe.get_all(
			"Team Notification",
			{"team": TEAM, "event_type": "backup_failure"},
			["title", "message"],
		)[0]
		self.assertIn("Site", row.title)
		self.assertIn("Site", row.message)
		self.assertIn("my-site", row.message)


class TestInAppEnabledFilter(EngineTestBase):
	def setUp(self):
		super().setUp()
		self.user_a = make_user("inapp-a@example.com")
		self.user_b = make_user("inapp-b@example.com")
		# Both users get Viewer role (has server:view and billing:view).
		team = frappe.get_doc("Team", TEAM)
		team.append("members", {"user": self.user_a, "role": "Viewer", "status": "Active"})
		team.append("members", {"user": self.user_b, "role": "Viewer", "status": "Active"})
		team.save(ignore_permissions=True)

	def test_user_with_in_app_disabled_does_not_see_notification(self):
		"""A user with in_app_enabled=0 for a category does not see those notifications."""
		self._ensure_event_type("backup_failure", category="Server", required_cap="server:view")
		# Disable in-app for user_a on Server category.
		frappe.get_doc(
			{
				"doctype": "User Notification Preference",
				"user": self.user_a,
				"team": TEAM,
				"category": "Server",
				"email_enabled": 1,
				"in_app_enabled": 0,
			}
		).insert(ignore_permissions=True)

		from central.notification.engine import dispatch

		dispatch(
			TEAM,
			"backup_failure",
			message="Backup failed",
			reference_doctype="Site",
			reference_name="my-site",
		)

		from central import notification as feed

		# user_a should NOT see the notification.
		out = feed.list_notifications(TEAM, user=self.user_a)
		event_types = [i.event_type for i in out["items"]]
		self.assertNotIn("backup_failure", event_types)

		# user_b (no preference = default enabled) SHOULD see it.
		out = feed.list_notifications(TEAM, user=self.user_b)
		event_types = [i.event_type for i in out["items"]]
		self.assertIn("backup_failure", event_types)

	def test_only_the_owner_sees_critical_events_with_in_app_off(self):
		from central import notification as feed
		from central.notification.engine import dispatch

		self._ensure_event_type(
			"server_failed", category="Server", required_cap="server:view", is_critical=True
		)
		self._ensure_event_type("backup_failure", category="Server", required_cap="server:view")
		frappe.db.set_value("Team", TEAM, "owner_user", self.user_a)
		for user in (self.user_a, self.user_b):
			frappe.get_doc(
				{
					"doctype": "User Notification Preference",
					"user": user,
					"team": TEAM,
					"category": "Server",
					"email_enabled": 1,
					"in_app_enabled": 0,
				}
			).insert()

		dispatch(TEAM, "server_failed", message="Server failed", reference_name="srv-1")
		dispatch(TEAM, "backup_failure", message="Backup failed", reference_name="srv-1")

		owner_events = [i.event_type for i in feed.list_notifications(TEAM, user=self.user_a)["items"]]
		member_events = [i.event_type for i in feed.list_notifications(TEAM, user=self.user_b)["items"]]
		self.assertEqual(owner_events, ["server_failed"])
		self.assertEqual(member_events, [])


class TestMemberInvitedSuppression(EngineTestBase):
	def test_member_invited_does_not_create_team_notification(self):
		"""member_invited event sends email but does NOT create a Team Notification."""
		self._ensure_event_type(
			"member_invited",
			category="Team",
			severity="Info",
			required_cap="team:manage_members",
			in_app_title="Team invitation",
			in_app_body="You have been invited to join {{ team }}.",
			direct_recipients="None",
			create_in_app=False,
		)

		from central.notification.engine import dispatch

		result = dispatch(TEAM, "member_invited", message="new-member@example.com")
		self.assertFalse(result["created"])
		self.assertIsNone(result["notification"])

		count = frappe.db.count("Team Notification", {"team": TEAM, "event_type": "member_invited"})
		self.assertEqual(count, 0)


class TestDirectRecipientsAffectedUser(EngineTestBase):
	def setUp(self):
		super().setUp()
		# The emails go out from a job after commit; run it in place.
		self.enterContext(
			patch("central.notification.engine.frappe.enqueue", side_effect=run_enqueued_inline)
		)

	@patch("central.notification.engine.frappe.sendmail")
	def test_affected_user_receives_email(self, mock_sendmail):
		"""Only the affected_user gets the email when direct_recipients='Affected User'."""
		self.user_a = make_user("direct-a@example.com")
		self.user_b = make_user("direct-b@example.com")
		team = frappe.get_doc("Team", TEAM)
		team.append("members", {"user": self.user_a, "role": "Viewer", "status": "Active"})
		team.append("members", {"user": self.user_b, "role": "Viewer", "status": "Active"})
		team.save(ignore_permissions=True)

		self._ensure_event_type("server_down", required_cap="server:view", direct_recipients="Affected User")

		from central.notification.engine import dispatch

		dispatch(
			TEAM,
			"server_down",
			message="Server is down",
			reference_doctype="Server",
			reference_name="srv-1",
			affected_user=self.user_a,
		)

		all_recipients = [
			r
			for call in mock_sendmail.call_args_list
			for r in (call.kwargs.get("recipients", call.args[0] if call.args else []))
		]
		self.assertIn(self.user_a, all_recipients)
		self.assertNotIn(self.user_b, all_recipients)

	@patch("central.notification.engine.frappe.sendmail")
	def test_no_email_when_affected_user_not_set(self, mock_sendmail):
		"""When direct_recipients='Affected User' but affected_user is None,
		no email is sent — the mode requires an explicit target."""
		self.user_a = make_user("direct-c@example.com")
		team = frappe.get_doc("Team", TEAM)
		team.append("members", {"user": self.user_a, "role": "Viewer", "status": "Active"})
		team.save(ignore_permissions=True)

		self._ensure_event_type("server_down2", required_cap="server:view", direct_recipients="Affected User")

		from central.notification.engine import dispatch

		result = dispatch(
			TEAM, "server_down2", message="Server is down", reference_doctype="Server", reference_name="srv-2"
		)

		# Assert on the dispatch's own accounting, not the global sendmail mock: Frappe
		# core Notification fixtures can call frappe.sendmail during the same request.
		self.assertEqual(result["email_attempted"], 0)
		self.assertEqual(result["emails_queued"], 0)

	@patch("central.notification.engine.frappe.sendmail")
	def test_affected_user_bypasses_capability(self, mock_sendmail):
		"""The affected_user receives the email even without the required capability."""
		self.user_a = make_user("direct-d@example.com")
		team = frappe.get_doc("Team", TEAM)
		team.append("members", {"user": self.user_a, "role": "Viewer", "status": "Active"})
		team.save(ignore_permissions=True)

		role = frappe.get_doc(
			{
				"doctype": "Team Role",
				"role_name": f"Billing Only {frappe.generate_hash(4)}",
				"is_system": 0,
				"team": TEAM,
				"capabilities": [{"capability": "billing:view"}],
			}
		).insert(ignore_permissions=True)
		team = frappe.get_doc("Team", TEAM)
		team.members = [m for m in team.members if m.user != self.user_a]
		team.append("members", {"user": self.user_a, "role": role.name, "status": "Active"})
		team.save(ignore_permissions=True)

		self._ensure_event_type("server_down3", required_cap="server:view", direct_recipients="Affected User")

		from central.notification.engine import dispatch

		dispatch(
			TEAM,
			"server_down3",
			message="Server is down",
			reference_doctype="Server",
			reference_name="srv-3",
			affected_user=self.user_a,
		)

		all_recipients = [
			r
			for call in mock_sendmail.call_args_list
			for r in (call.kwargs.get("recipients", call.args[0] if call.args else []))
		]
		self.assertIn(self.user_a, all_recipients)


class TestFeedPagination(EngineTestBase):
	"""`start` + `has_next_page` — what the console's 'Load More' pages on."""

	def setUp(self):
		super().setUp()
		self.user = make_user("paging@example.com")
		team = frappe.get_doc("Team", TEAM)
		team.append("members", {"user": self.user, "role": "Viewer", "status": "Active"})
		team.save(ignore_permissions=True)

	def _seed(self, count):
		from central.notification import create_notification

		for index in range(count):
			create_notification(TEAM, f"Notification {index}", category="Server", publish=False)

	def test_pages_do_not_overlap_and_report_next_page(self):
		self._seed(5)
		from central import notification as feed

		first = feed.list_notifications(TEAM, user=self.user, limit=2)
		self.assertEqual(len(first["items"]), 2)
		self.assertTrue(first["has_next_page"])

		second = feed.list_notifications(TEAM, user=self.user, start=2, limit=2)
		self.assertEqual(len(second["items"]), 2)
		self.assertTrue(second["has_next_page"])

		last = feed.list_notifications(TEAM, user=self.user, start=4, limit=2)
		self.assertEqual(len(last["items"]), 1)
		self.assertFalse(last["has_next_page"])

		names = [item.name for page in (first, second, last) for item in page["items"]]
		self.assertEqual(len(names), len(set(names)), "pages overlapped")

	def test_exact_page_boundary_has_no_next_page(self):
		"""A last page filled exactly to `limit` must not advertise another page."""
		self._seed(4)
		from central import notification as feed

		page = feed.list_notifications(TEAM, user=self.user, start=2, limit=2)
		self.assertEqual(len(page["items"]), 2)
		self.assertFalse(page["has_next_page"])

	def test_defaults_are_unchanged(self):
		"""Callers that never pass `start` keep the pre-pagination behaviour."""
		self._seed(3)
		from central import notification as feed

		page = feed.list_notifications(TEAM, user=self.user)
		self.assertEqual(len(page["items"]), 3)
		self.assertFalse(page["has_next_page"])


class TestReaderLanguage(EngineTestBase):
	"""One feed row serves the whole team, so each reader gets it in their own language."""

	GERMAN: ClassVar[dict] = {
		"Backup failed for {{ reference_name }}": "Sicherung fehlgeschlagen für {{ reference_name }}",
		"View site": "Website ansehen",
		"Your server reported a failure while trying to {action}, and it's now in a failed state.": (
			"Ihr Server meldete einen Fehler beim Versuch: {action}."
		),
		"resize": "Größe ändern",
	}

	def setUp(self):
		super().setUp()
		self._ensure_event_type(
			"backup_failure",
			in_app_title="Backup failed for {{ reference_name }}",
			in_app_body="{{ message }}",
			action_label="View site",
		)
		self.german = dict(self.GERMAN)
		self.translations = self.enterContext(
			patch(
				"frappe.translate.get_all_translations",
				side_effect=lambda language: self.german if language == "de" else {},
			)
		)

	def read_feed_in(self, language: str) -> dict:
		from central.notification import list_notifications

		previous = frappe.local.lang
		frappe.local.lang = language
		try:
			return list_notifications(TEAM, user="Administrator")["items"][0]
		finally:
			frappe.local.lang = previous

	def test_the_feed_fills_the_templates_in_the_readers_language(self):
		from central.notification.engine import dispatch

		dispatch(TEAM, "backup_failure", message="pg_dump error", reference_name="my-site")

		german = self.read_feed_in("de")
		english = self.read_feed_in("en")

		self.assertEqual(german.title, "Sicherung fehlgeschlagen für my-site")
		self.assertEqual(german.action_label, "Website ansehen")
		self.assertEqual(english.title, "Backup failed for my-site")
		self.assertNotIn("template_context", german)

	def test_a_row_without_a_context_keeps_its_stored_copy(self):
		from central.notification import create_notification

		create_notification(TEAM, "Stored title", event_type="backup_failure", publish=False)

		self.assertEqual(self.read_feed_in("de").title, "Stored title")

	@patch("central.notification.engine.frappe.sendmail")
	def test_each_recipient_gets_the_email_in_their_language(self, sendmail):
		from central.notification.engine import send_notification_emails

		languages = {make_user("de@example.test"): "de", make_user("en@example.test"): "en"}
		ctx = {"team": TEAM, "reference_name": "my-site", "reference_doctype": "", "message": ""}
		with patch("central.notification.engine.get_user_lang", side_effect=languages.get):
			send_notification_emails(list(languages), "backup_failure", ctx)

		subjects = {call.kwargs["recipients"][0]: call.kwargs["subject"] for call in sendmail.call_args_list}
		self.assertEqual(subjects["de@example.test"], "Sicherung fehlgeschlagen für my-site")
		self.assertEqual(subjects["en@example.test"], "Backup failed for my-site")

	def test_an_error_code_is_read_as_its_catalog_sentence(self):
		from central.notification.engine import dispatch

		context = {"error_code": "ACTION_FAILED", "action": "resize", "resource_id": "vm-1"}
		dispatch(TEAM, "backup_failure", context=context, reference_name="my-site")

		self.assertEqual(
			self.read_feed_in("de").message, "Ihr Server meldete einen Fehler beim Versuch: Größe ändern."
		)
		self.assertIn("trying to resize", self.read_feed_in("en").message)

	def test_a_broken_translation_keeps_the_stored_copy(self):
		from central.notification.engine import dispatch

		dispatch(TEAM, "backup_failure", message="pg_dump error", reference_name="my-site")
		self.german["Backup failed for {{ reference_name }}"] = "Sicherung {% if"

		self.assertEqual(self.read_feed_in("de").title, "Backup failed for my-site")


class TestOwnerEmailFailure(EngineTestBase):
	def setUp(self):
		super().setUp()
		self.admin = make_user("failover-admin@example.com")
		self.member = make_user("failover-member@example.com")
		team = frappe.get_doc("Team", TEAM)
		team.append("members", {"user": self.admin, "role": "Admin", "status": "Active"})
		team.append("members", {"user": self.member, "role": "Viewer", "status": "Active"})
		team.save()
		self._ensure_event_type("server_failed", category="Server", is_critical=True)

	def fail_email_to(self, recipient: str) -> list:
		"""Run Frappe's final-failure path for a critical email to *recipient*; return the Admin sends."""
		from central.notification.engine import dispatch

		with patch("central.notification.engine.frappe.enqueue"):
			notification = dispatch(TEAM, "server_failed", message="Server failed", reference_name="srv-9")[
				"notification"
			]
		queue = frappe.get_doc(
			{
				"doctype": "Email Queue",
				"status": "Error",
				"message": "Subject: Server failed\n\nbody",
				"reference_doctype": "Team Notification",
				"reference_name": notification,
				"recipients": [{"recipient": recipient}],
			}
		).insert()
		with patch("central.notification.failed_email.frappe.enqueue") as enqueue:
			frappe.get_doc(
				{
					"doctype": "Notification Log",
					"for_user": "Administrator",
					"type": "Alert",
					"document_type": "Email Queue",
					"document_name": queue.name,
					"subject": "Failed to send email",
				}
			).insert()
		return [call.kwargs["recipients"] for call in enqueue.call_args_list]

	def test_failed_owner_email_goes_to_admins(self):
		owner = frappe.db.get_value("Team", TEAM, "owner_user")

		self.assertEqual(self.fail_email_to(owner), [[self.admin]])

	def test_failed_member_email_is_not_forwarded(self):
		self.assertEqual(self.fail_email_to(self.member), [])
