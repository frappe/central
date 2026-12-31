from unittest.mock import MagicMock, Mock, patch

import frappe
import requests
from frappe.utils import add_days, getdate, now_datetime, nowdate

from central.billing.catalog.trials import is_trial_plan
from central.infrastructure.doctype.site.site import Site
from central.infrastructure.doctype.site_domain.site_domain import SiteDomain
from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine
from central.integrations.proxy import ProxyError
from central.integrations.resource_actions import process_resize
from central.integrations.servers import observe_server
from central.resource_actions import submit_command, validate_trial_site
from central.signups import backup, credit, eligibility, trial
from central.tests.test_sites import SiteOnAMachine


class TrialOnAMachine(SiteOnAMachine):
	"""One machine that runs a free trial site."""

	def setUp(self):
		super().setUp()
		# The site takes its trial clock when Central records it, so the settings come first.
		self.enterContext(
			self.change_settings(
				"Central Settings", trial_days=14, trial_deletion_days=7, trial_notice_days=3
			)
		)
		frappe.get_doc(
			{
				"doctype": "Resource Action",
				"action": "create",
				"team": self.team.name,
				"region": self.region.name,
				"title": self.server.name,
				"server": self.server.name,
				"resource_type": "Site",
				"is_free_trial": 1,
				"request_key": "request-" + frappe.generate_hash(length=8),
				"request_payload": {"image_tags": {"purpose": "pilot"}, "site": {"product": None}},
			}
		).insert(ignore_permissions=True)
		self.enroll()
		self.enterContext(
			patch("central.integrations.pilot.rename_admin_domain", return_value={"task_id": "task-1"})
		)
		observe_server(self.server)
		self.notices = self.enterContext(patch("central.signups.trial.queue_event"))
		self.funnel = self.enterContext(patch("central.signups.trial.capture_trial_event"))
		self.enterContext(patch.object(frappe.db, "commit"))
		self.headroom = self.enterContext(
			patch("central.billing.catalog.subscriptions.remaining_headroom", return_value=1000)
		)

	def record_site_again(self):
		frappe.db.delete("Site", {"server": self.server.name})
		Site.create_once_addressable(self.server.name)
		return self.site()

	def run_on(self, days_from_today: int):
		trial.Trial(self.site()).advance(getdate(add_days(nowdate(), days_from_today)))
		return self.site()

	def send_on(self, days_from_today: int):
		trial.Trial(self.site()).send_due_email(getdate(add_days(nowdate(), days_from_today)))
		return self.site()

	def sent_events(self) -> list[str]:
		return [call.kwargs["event_type"] for call in self.notices.call_args_list]

	def funnel_events(self) -> list[str]:
		return [call.args[0] for call in self.funnel.call_args_list]

	def price_trial(self, rate: float) -> None:
		"""Put the trial's server on a plan at `rate` USD a month, the price its conversion charges."""
		from central.billing.tests.utils import complete_billing_profile, make_plan

		complete_billing_profile(self.team.name, currency="USD")
		plan = make_plan("trial-lifecycle-plan", rates=[{"cluster": "", "currency": "USD", "rate": rate}])
		frappe.db.set_value("Virtual Machine", self.server.name, "plan", plan)

	def trial_comments(self) -> str:
		return "\n".join(
			frappe.get_all(
				"Comment",
				filters={
					"reference_doctype": "Site",
					"reference_name": self.site().name,
					"comment_type": "Info",
				},
				pluck="content",
			)
		)


class TestTrialLifecycle(TrialOnAMachine):
	"""A trial site runs for its days, warns, closes, then is terminated."""

	def test_a_trial_refuses_a_state_its_lifecycle_does_not_allow(self):
		self.site().db_set("trial_state", "Converted")

		with self.assertRaises(trial.InvalidTrialTransition):
			trial.Trial(self.site()).move_to("Active")

	def test_a_terminated_trial_server_closes_its_trial_at_once(self):
		self.server.db_set("status", "Terminated")
		frappe.get_doc("Virtual Machine", self.server.name).close_trial()

		site = self.site()
		self.assertEqual(site.trial_state, "Deleted")
		self.assertEqual(self.sent_events(), ["trial_deleted"])
		self.assertIsNone(eligibility.get_open_trial_of_owner(self.team.name))

	def test_a_new_trial_site_gets_its_end_date_before_it_is_ready(self):
		site = self.site()

		self.assertIsNone(site.ready_at)
		self.assertEqual(site.trial_state, "Active")
		self.assertEqual(getdate(site.trial_ends_on), getdate(add_days(nowdate(), 14)))

	def test_a_product_sets_its_own_trial_length(self):
		product = frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": "raven-trial",
				"title": "Raven",
				"signup_app": "raven",
				"trial_days": 30,
			}
		).insert()

		self.assertEqual(trial.TrialSettings(product.name).days, 30)
		self.assertEqual(trial.TrialSettings(product.name).deletion_days, 7)

	def test_the_patch_starts_a_trial_site_recorded_before_trials_started_on_insert(self):
		from central.patches.v0_0 import start_unready_trials

		self.site().db_set({"trial_state": "", "trial_ends_on": None})
		start_unready_trials.execute()

		site = self.site()
		self.assertEqual(site.trial_state, "Active")
		self.assertEqual(getdate(site.trial_ends_on), getdate(add_days(nowdate(), 14)))

	def test_the_patch_leaves_a_site_from_before_trials_that_was_opened(self):
		from central.patches.v0_0 import start_unready_trials

		self.site().db_set({"trial_state": "", "trial_ends_on": None, "claimed_at": now_datetime()})
		start_unready_trials.execute()

		self.assertFalse(self.site().trial_state)

	def test_a_team_that_pays_has_no_trial(self):
		frappe.db.set_value("Resource Action", {"server": self.server.name}, "is_free_trial", 0)
		site = self.record_site_again()

		self.assertEqual(site.trial_state, "Converted")
		self.assertIsNone(site.trial_ends_on)

	def test_only_a_product_signup_gets_a_free_trial(self):
		self.assertTrue(eligibility.is_free_trial_creation(self.team.name, "raven"))
		self.assertFalse(eligibility.is_free_trial_creation(self.team.name, None))

	def test_a_team_that_has_paid_before_gets_no_free_trial(self):
		invoice = frappe.get_doc({"doctype": "Invoice", "team": self.team.name, "status": "Outstanding"})
		invoice.db_insert()
		self.assertTrue(eligibility.is_free_trial_creation(self.team.name, "raven"))

		invoice.db_set("due_date", frappe.utils.nowdate())
		self.assertFalse(eligibility.is_free_trial_creation(self.team.name, "raven"))

	def test_a_team_with_a_subscription_gets_no_free_trial(self):
		frappe.get_doc({"doctype": "Subscription", "team": self.team.name}).db_insert()

		self.assertFalse(eligibility.is_free_trial_creation(self.team.name, "raven"))

	def test_a_card_cancelled_before_the_site_is_recorded_keeps_the_server_paid(self):
		frappe.db.set_value("Resource Action", {"server": self.server.name}, "is_free_trial", 0)
		with patch("central.signups.trial.has_active_payment_method", return_value=False):
			site = self.record_site_again()

		self.assertEqual(site.trial_state, "Converted")
		self.assertFalse(trial.is_billing_deferred(self.server.name))

	def test_a_card_added_before_the_site_is_recorded_converts_it_on_record(self):
		self.server.db_set("status", "Running")
		with patch("central.signups.trial.has_active_payment_method", return_value=True):
			site = self.record_site_again()

		self.assertEqual(site.trial_state, "Converted")
		self.assertEqual(self.sent_events(), ["trial_converted"])
		self.assert_conversion_queued()

	def test_the_patch_marks_creations_that_started_a_trial(self):
		from central.patches.v0_0 import set_free_trial_on_creations

		frappe.db.set_value("Resource Action", {"server": self.server.name}, "is_free_trial", 0)
		set_free_trial_on_creations.execute()

		self.assertEqual(
			frappe.db.get_value("Resource Action", {"server": self.server.name}, "is_free_trial"), 1
		)

	def test_the_patch_marks_a_pending_creation_that_has_no_server_yet(self):
		from central.patches.v0_0 import set_free_trial_on_creations

		pending = frappe.get_doc(
			{
				"doctype": "Resource Action",
				"action": "create",
				"team": self.team.name,
				"region": self.region.name,
				"title": "pending-" + frappe.generate_hash(length=8),
				"resource_type": "Site",
				"request_key": "request-" + frappe.generate_hash(length=8),
				"request_payload": {"image_tags": {"purpose": "pilot"}, "site": {"product": None}},
			}
		).insert(ignore_permissions=True)
		set_free_trial_on_creations.execute()

		self.assertEqual(frappe.db.get_value("Resource Action", pending.name, "is_free_trial"), 1)

	def test_a_site_that_is_not_a_trial_has_no_trial_state(self):
		frappe.db.delete("Resource Action", {"server": self.server.name})

		self.assertFalse(self.record_site_again().trial_state)

	def test_warnings_go_out_three_days_and_one_day_before_the_end_once_each(self):
		for days in (11, 12, 13, 13):
			self.send_on(days)

		self.assertEqual(self.sent_events(), ["trial_expiring", "trial_expiring"])
		self.assertEqual(self.site().trial_last_notice, "last day")

	def test_the_email_job_sends_its_emails_in_batch_jobs(self):
		self.site().db_set("trial_ends_on", add_days(nowdate(), 2))
		with patch("frappe.enqueue") as enqueue:
			trial.send_trial_emails()

		batches = [
			call.kwargs["notices"] for call in enqueue.call_args_list if call.args == (trial.send_notices,)
		]
		self.assertEqual(
			[[event["event_type"] for event in batch] for batch in batches], [["trial_expiring"]]
		)
		self.assertEqual(self.sent_events(), [])
		self.assertEqual(self.site().trial_last_notice, "ending")

	def test_a_full_job_queue_does_not_stop_a_batch_of_trial_emails(self):
		event = {
			"team": self.team.name,
			"event_type": "trial_expiring",
			"context": trial.Trial(self.site()).get_notice_context(),
			"reference_doctype": "Site",
			"reference_name": self.site().name,
		}
		with (
			patch("frappe.enqueue", side_effect=frappe.QueueOverloaded),
			patch("central.notification.engine.frappe.sendmail") as sendmail,
		):
			trial.send_notices([event])

		self.assertTrue(
			frappe.db.exists(
				"Team Notification",
				{"team": self.team.name, "event_type": "trial_expiring", "reference_name": self.site().name},
			)
		)
		sendmail.assert_called_once()

	def test_a_product_with_one_trial_ending_email_skips_the_last_day(self):
		product = frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": "raven-one-warning",
				"title": "Raven",
				"signup_app": "raven",
				"one_trial_warning": 1,
			}
		).insert()
		self.site().db_set("product", product.name)
		for days in (11, 12, 13):
			self.send_on(days)

		self.assertEqual(self.sent_events(), ["trial_expiring"])
		self.assertEqual(self.site().trial_last_notice, "ending")

	def test_trial_emails_spell_out_the_month(self):
		self.site().db_set({"trial_ends_on": "2026-12-04", "trial_deletes_on": "2026-12-11"})
		context = trial.Trial(self.site()).get_notice_context()

		self.assertEqual((context["ends_on"], context["deletes_on"]), ("4 December 2026", "11 December 2026"))

	def test_the_patch_clears_the_plan_an_ended_trial_chose_before_it_ended(self):
		from central.patches.v0_0 import clear_plans_of_ended_trials

		self.site().db_set({"trial_state": "Ended", "conversion_plan": "trial-lifecycle-plan"})
		clear_plans_of_ended_trials.execute()
		self.assertIsNone(self.site().conversion_plan)

		# An Active trial keeps its plan: a payment method converts it onto that plan.
		self.site().db_set({"trial_state": "Active", "conversion_plan": "trial-lifecycle-plan"})
		clear_plans_of_ended_trials.execute()
		self.assertEqual(self.site().conversion_plan, "trial-lifecycle-plan")

	def test_a_ready_site_that_nobody_opened_gets_one_reminder_the_next_day(self):
		self.site().db_set("ready_at", now_datetime())
		self.send_on(0)
		self.send_on(1)
		self.send_on(2)

		self.assertEqual(self.sent_events(), ["trial_unopened"])

	def test_a_product_sends_its_tips_and_check_in_on_their_days_once_each(self):
		product = frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": "raven-tips",
				"title": "Raven",
				"signup_app": "raven",
				"email_notes": [
					{"event_type": "trial_tips", "send_on_day": 3, "note": "Create a channel."},
					{"event_type": "trial_check_in", "send_on_day": 7, "note": "Reply if you need help."},
				],
			}
		).insert()
		self.site().db_set(
			{"product": product.name, "ready_at": now_datetime(), "claimed_at": now_datetime()}
		)
		for days in range(11):
			self.send_on(days)

		self.assertEqual(self.sent_events(), ["trial_tips", "trial_check_in"])

	def test_an_opened_site_gets_no_reminder(self):
		self.site().db_set({"ready_at": now_datetime(), "claimed_at": now_datetime()})
		self.send_on(1)

		self.assertEqual(self.sent_events(), [])

	def test_the_daily_job_sends_no_warning_or_early_email(self):
		self.site().db_set("ready_at", now_datetime())
		with patch.object(trial.Trial, "enqueue_job"):
			for days in (1, 11, 13):
				self.run_on(days)
			self.site().db_set({"trial_state": "Ended", "trial_deletes_on": add_days(nowdate(), 2)})
			self.run_on(0)

		self.assertEqual(self.sent_events(), [])

	def test_an_ended_trial_is_warned_once_before_its_deletion_after_it_hears_it_ended(self):
		self.site().db_set(
			{
				"trial_state": "Ended",
				"trial_deletes_on": add_days(nowdate(), 3),
				"trial_last_notice": "last day",
			}
		)
		self.send_on(0)
		self.assertEqual(self.sent_events(), [])

		self.site().db_set("trial_last_notice", "ended")
		for days in (1, 2, 3):
			self.send_on(days)

		self.assertEqual(self.sent_events(), ["trial_deletion_soon"])

	def test_a_trial_paid_before_the_email_job_gets_no_warning(self):
		self.site().db_set("trial_state", "Converted")
		self.send_on(11)

		self.assertEqual(self.sent_events(), [])

	def test_a_team_that_added_a_card_converts_before_the_email_job_warns_it(self):
		self.price_trial(30)
		self.server.db_set("status", "Running")
		with patch("central.signups.trial.has_active_payment_method", return_value=True):
			site = self.send_on(11)

		self.assertEqual(site.trial_state, "Converted")
		self.assertEqual(self.sent_events(), ["trial_converted"])

	def test_a_failed_email_keeps_the_reason_the_midnight_step_left(self):
		for existing, expected in (
			("Termination protection is on.", "Termination protection is on."),
			(None, "email job failed"),
		):
			self.site().db_set("trial_error", existing)
			with (
				self.subTest(existing=existing),
				patch.object(trial.Trial, "send_due_email", side_effect=RuntimeError("mail down")),
				patch.object(frappe.db, "rollback"),
			):
				trial.send_trial_emails()
				self.assertIn(expected, self.site().trial_error)

	def test_the_retry_button_sends_todays_email_only_after_the_email_job_ran(self):
		self.site().db_set("trial_ends_on", add_days(nowdate(), 3))
		for hour, sent in ((9, []), (15, ["trial_expiring"])):
			with (
				self.subTest(hour=hour),
				patch("central.signups.trial.now_datetime", return_value=now_datetime().replace(hour=hour)),
			):
				self.site().retry_trial_step()
				self.assertEqual(self.sent_events(), sent)

	def test_the_end_date_closes_the_site_and_sets_the_deletion_date(self):
		self.site().db_set("conversion_plan", "trial-lifecycle-plan")
		with patch.object(trial.Trial, "enqueue_job") as enqueue_job:
			site = self.run_on(14)

		self.assertEqual(site.trial_state, "Ended")
		self.assertEqual(getdate(site.trial_deletes_on), getdate(add_days(nowdate(), 21)))
		# A plan chosen while the trial ran is not a choice to keep the ended site.
		self.assertIsNone(site.conversion_plan)
		enqueue_job.assert_called_once_with(trial.close_site, "trial-close")
		self.assertEqual(self.sent_events(), [])
		self.assertEqual(self.funnel_events(), ["trial_ended"])

	def test_the_team_hears_the_trial_ended_once_the_site_is_closed(self):
		self.site().db_set("trial_state", "Ended")
		with (
			patch("central.integrations.pilot.update_site_configuration") as update_site_configuration,
			patch.object(SiteDomain, "apply_site_routes") as apply_site_routes,
		):
			trial.close_site(self.site().name)

		# The proxy alone closes the site, so the server does not wake.
		update_site_configuration.assert_not_called()
		apply_site_routes.assert_called_once_with(self.site().name)
		self.assertTrue(self.site().trial_site_closed)
		self.assertEqual(self.sent_events(), ["trial_ended"])

	def test_a_closed_trial_site_address_redirects_to_the_closed_page(self):
		route = frappe.get_doc(
			{
				"doctype": "Site Domain",
				"site": self.site().name,
				"route_type": "Site",
				"domain": "acme.frappe.cloud",
			}
		)
		self.assertEqual(route.get_site_address("fd00::1"), "fd00::1")

		self.site().db_set("trial_site_closed", 1)
		self.assertTrue(
			route.get_site_address("fd00::1").endswith(
				"/site-unavailable?state=closed&site=acme.frappe.cloud"
			)
		)

	def test_a_stopped_servers_site_closes_at_the_proxy_and_starts_only_to_open(self):
		self.site().db_set("trial_state", "Ended")
		self.server.db_set({"status": "Stopped", "sleep_state": None})
		with (
			patch("central.integrations.servers.start_server") as start_server,
			patch("central.integrations.pilot.update_site_configuration") as update_site_configuration,
			patch.object(SiteDomain, "apply_site_routes") as apply_site_routes,
		):
			trial.close_site(self.site().name)

			# Nothing boots: the proxy page alone closes a server that serves nothing.
			start_server.assert_not_called()
			update_site_configuration.assert_not_called()
			apply_site_routes.assert_called_once_with(self.site().name)
			self.assertTrue(self.site().trial_site_closed)

			self.site().db_set("trial_state", "Converted")
			trial.Trial(self.site()).open_site()

		start_server.assert_called_once_with(self.server.name)
		update_site_configuration.assert_called_once_with(
			self.server.name, self.site().get_pilot_site_names(), trial.OPEN_SITE_CONFIGURATION
		)
		self.assertFalse(self.site().trial_site_closed)

	def test_the_daily_job_closes_an_ended_site_then_keeps_its_backup(self):
		self.site().db_set(
			{
				"trial_state": "Ended",
				"trial_ends_on": "2026-12-13",
				"trial_deletes_on": add_days(nowdate(), 7),
			}
		)
		with patch.object(trial.Trial, "enqueue_job") as enqueue_job:
			self.run_on(0)
		enqueue_job.assert_called_once_with(trial.close_site, "trial-close")

		self.site().db_set("trial_site_closed", 1)
		with patch.object(trial.Trial, "enqueue_job") as enqueue_job:
			self.run_on(0)
		enqueue_job.assert_called_once_with(trial.keep_backup, "trial-keep-backup")

		self.site().db_set("trial_backup_taken_on", now_datetime())
		with patch.object(trial.Trial, "enqueue_job") as enqueue_job:
			self.run_on(0)
		enqueue_job.assert_not_called()

	def test_paused_backups_skip_the_close_and_resume_on_the_next_daily_run(self):
		self.site().db_set(
			{
				"trial_state": "Ended",
				"trial_ends_on": "2026-12-13",
				"trial_deletes_on": add_days(nowdate(), 7),
			}
		)
		with (
			self.change_settings("Central Settings", pause_trial_backups=1),
			patch("central.integrations.pilot.update_site_configuration"),
			patch.object(SiteDomain, "apply_site_routes"),
			patch.object(trial.Trial, "enqueue_job") as enqueue_job,
		):
			trial.close_site(self.site().name)
			self.run_on(0)
		enqueue_job.assert_not_called()

		with patch.object(trial.Trial, "enqueue_job") as enqueue_job:
			self.run_on(0)
		enqueue_job.assert_called_once_with(trial.keep_backup, "trial-keep-backup")

	def test_the_daily_job_keeps_no_backup_of_a_trial_that_ended_before_kept_backups(self):
		self.site().db_set(
			{
				"trial_state": "Ended",
				"trial_ends_on": "2026-12-12",
				"trial_deletes_on": add_days(nowdate(), 7),
				"trial_site_closed": 1,
			}
		)
		with patch.object(trial.Trial, "enqueue_job") as enqueue_job:
			self.run_on(0)
		enqueue_job.assert_not_called()

	def test_the_deletion_date_terminates_the_server_and_deletes_the_site_once_it_is_gone(self):
		self.site().db_set({"trial_state": "Ended", "trial_deletes_on": nowdate()})

		site = self.run_on(0)

		self.assertEqual(site.trial_state, "Ended")
		action = frappe.get_last_doc("Resource Action", {"server": self.server.name, "action": "terminate"})
		self.assertEqual(action.requested_by, "Administrator")
		self.assertEqual(self.sent_events(), [])

		frappe.db.set_value("Virtual Machine", self.server.name, "status", "Terminated")
		site = self.run_on(0)

		self.assertEqual(site.trial_state, "Deleted")
		self.assertEqual(self.sent_events(), ["trial_deleted"])
		self.assertEqual(self.funnel_events(), ["trial_deleted"])

	def test_a_trial_deleted_on_its_date_keeps_its_backup_for_the_retention_days(self):
		self.site().db_set(
			{"trial_state": "Ended", "trial_deletes_on": nowdate(), "trial_backup_taken_on": now_datetime()}
		)
		frappe.db.set_value("Virtual Machine", self.server.name, "status", "Terminated")

		with (
			self.change_settings("Central Settings", trial_backup_retention_days=0),
			patch.object(backup.TrialBackup, "has_backup", return_value=True),
		):
			site = self.run_on(0)

		self.assertEqual(site.trial_state, "Deleted")
		self.assertEqual(getdate(site.trial_backup_deletes_on), getdate(add_days(nowdate(), 90)))

	def test_a_bucket_that_pilot_uploaded_nothing_to_is_deleted_at_once(self):
		self.site().db_set(
			{"trial_state": "Ended", "trial_deletes_on": nowdate(), "trial_backup_taken_on": now_datetime()}
		)
		frappe.db.set_value("Virtual Machine", self.server.name, "status", "Terminated")

		with (
			patch.object(backup.TrialBackup, "has_backup", return_value=False),
			patch.object(frappe, "log_error") as log_error,
		):
			site = self.run_on(0)

		self.assertEqual(getdate(site.trial_backup_deletes_on), getdate(nowdate()))
		self.assertEqual(log_error.call_args.kwargs["title"], "Trial backup missing")
		self.assertEqual(log_error.call_args.kwargs["reference_name"], site.name)

	def test_a_trial_without_a_kept_backup_holds_nothing(self):
		self.site().db_set({"trial_state": "Ended", "trial_deletes_on": nowdate()})
		self.server.db_set("status", "Terminated")

		site = self.run_on(0)

		self.assertEqual(site.trial_state, "Deleted")
		self.assertIsNone(site.trial_backup_deletes_on)

	def test_a_refused_termination_stays_selectable_and_is_asked_again(self):
		self.site().db_set({"trial_state": "Ended", "trial_deletes_on": nowdate()})
		self.run_on(0)
		frappe.db.set_value(
			"Resource Action",
			{"server": self.server.name, "action": "terminate"},
			"status",
			"Failed",
		)

		site = self.run_on(0)

		self.assertEqual(site.trial_state, "Ended")
		self.assertIn("did not terminate", site.trial_error)
		self.assertEqual(
			frappe.db.count("Resource Action", {"server": self.server.name, "action": "terminate"}), 2
		)

	def test_a_protected_trial_server_is_kept_with_the_reason(self):
		self.site().db_set({"trial_state": "Ended", "trial_deletes_on": nowdate()})
		frappe.db.set_value("Virtual Machine", self.server.name, "is_termination_protected", 1)

		site = self.run_on(0)

		self.assertEqual(site.trial_state, "Ended")
		self.assertIn("Termination protection is on", site.trial_error)
		self.assertFalse(
			frappe.db.exists("Resource Action", {"server": self.server.name, "action": "terminate"})
		)

	def test_a_refused_route_leaves_the_site_to_close_again_tomorrow(self):
		self.site().db_set("trial_state", "Ended")
		with (
			patch.object(SiteDomain, "apply_site_routes", side_effect=ProxyError("refused")),
			patch.object(frappe.db, "rollback"),
		):
			trial.close_site(self.site().name)

		self.assertIn("could not close", self.site().trial_error)
		self.assertEqual(self.sent_events(), [])

	def test_a_converted_trial_is_not_closed(self):
		self.site().db_set("trial_state", "Converted")
		with patch.object(SiteDomain, "apply_site_routes") as apply_site_routes:
			trial.close_site(self.site().name)

		apply_site_routes.assert_not_called()

	def test_a_trial_server_has_no_subscription_until_it_converts(self):
		self.assertTrue(trial.is_billing_deferred(self.server.name))

		self.site().db_set("trial_state", "Converted")
		self.assertFalse(trial.is_billing_deferred(self.server.name))

	def test_a_bought_server_is_billed_at_once(self):
		frappe.db.set_value(
			"Resource Action",
			{"server": self.server.name},
			{
				"resource_type": "Server",
				"is_free_trial": 0,
				"request_payload": '{"image_tags": {"purpose": "pilot"}}',
			},
		)
		self.record_site_again()

		self.assertFalse(trial.is_billing_deferred(self.server.name))

	def activate_payment_method(self) -> None:
		"""Activate a payment method for the team, then run the conversion job it queues."""
		method = Mock(team=self.team.name, status="Active")
		method.get_doc_before_save.return_value = Mock(status="Pending Validation")

		with patch("central.signups.credit.grant_welcome_credits"):
			credit.on_payment_method_update(method)

		frappe.enqueue.assert_any_call(
			"central.signups.trial.convert_team",
			team=self.team.name,
			enqueue_after_commit=True,
			job_id=f"trial-convert-team:{self.team.name}",
			deduplicate=True,
		)
		# The job runs after the save commits, when the team's method is Active.
		with patch("central.signups.trial.has_active_payment_method", return_value=True):
			trial.convert_team(self.team.name)

	def test_a_failed_conversion_cannot_undo_the_payment_method(self):
		method = Mock(team=self.team.name, status="Active")
		method.get_doc_before_save.return_value = Mock(status="Pending Validation")

		with (
			patch("central.signups.credit.grant_welcome_credits"),
			patch.object(trial, "convert_team", side_effect=frappe.ValidationError("catalog unavailable")),
		):
			credit.on_payment_method_update(method)

		self.assertEqual(self.site().trial_state, "Active")

	def test_an_active_payment_method_converts_the_team_trials(self):
		self.price_trial(30)
		frappe.db.set_value(
			"Site", self.site().name, "creation", add_days(now_datetime(), -3), update_modified=False
		)
		self.server.db_set("status", "Running")

		self.activate_payment_method()

		site = self.site()
		self.assertEqual(site.trial_state, "Converted")
		self.assertAlmostEqual(site.trial_cost, 3, places=1)
		self.funnel.assert_called_once_with(
			"trial_converted", self.team.name, None, site=site.name, days_in_trial=3
		)
		self.assertEqual(self.sent_events(), ["trial_converted"])
		VirtualMachine.ensure_subscription_enabled.assert_called()
		self.assert_conversion_queued()

	def test_a_trial_plan_converts_by_moving_to_the_paid_plan_before_it_is_billed(self):
		from central.billing.tests.utils import make_plan

		self.price_trial(15)
		frappe.db.set_value("Plan", "trial-lifecycle-plan", "available_on_trial", 1)
		small, large = make_plan("trial-lifecycle-small"), make_plan("trial-lifecycle-large")
		choices = [{"name": small}, {"name": large}]
		plan_choices = self.enterContext(
			patch("central.signups.trial.Trial.get_plan_choices", return_value=choices)
		)

		self.assertEqual(trial.Trial(self.site()).get_conversion_plan(), small)
		self.site().db_set("conversion_plan", large)
		with patch("central.signups.trial.has_active_payment_method", return_value=True):
			trial.convert_team(self.team.name)

		# The trial plan is never billed: the subscription opens once the server runs the paid plan.
		self.assertTrue(trial.is_billing_deferred(self.server.name))
		# The move goes to the plan checked at conversion, even after the catalog changes.
		plan_choices.return_value = []
		trial.finish_conversion(self.site().name)
		move = frappe.get_doc("Resource Action", {"server": self.server.name, "action": "resize"})
		configuration = move.get_resize_configuration()
		self.assertEqual((configuration.plan, configuration.subscription), (large, None))

		# A shape that already matches still runs the resize, which starts the server and ends idle sleep.
		# The server keeps its trial plan until billing confirms the move, so the resize sees it as a trial.
		self.server.db_set(configuration.shape.model_dump())
		VirtualMachine.ensure_subscription_enabled.reset_mock()
		plans_at_resize = []
		with patch(
			"central.integrations.servers.resize_server",
			side_effect=lambda server, _shape, _plan: plans_at_resize.append(server.plan),
		):
			process_resize(move)

		self.assertEqual(len(plans_at_resize), 1)
		self.assertTrue(is_trial_plan(plans_at_resize[0]))
		VirtualMachine.ensure_subscription_enabled.assert_called_once()
		self.assertEqual(frappe.db.get_value("Virtual Machine", self.server.name, "plan"), large)
		self.assertFalse(trial.is_billing_deferred(self.server.name))

	def test_a_trial_never_converts_onto_a_console_only_plan(self):
		from central.billing.tests.utils import make_plan

		self.price_trial(15)
		frappe.db.set_value("Plan", "trial-lifecycle-plan", "available_on_trial", 1)
		console_only, paid = (
			make_plan(name, rates=[{"cluster": "", "currency": "USD", "rate": rate}])
			for name, rate in (("trial-lifecycle-console-only", 15), ("trial-lifecycle-paid", 25))
		)
		frappe.db.set_value("Plan", console_only, "console_only", 1)
		caps = frappe._dict(
			max_spend=1000, allowed_plans=[console_only, paid], allowed_clusters=None, tier="Entry"
		)
		self.enterContext(patch("central.billing.catalog.server_plans.get_team_caps", return_value=caps))
		self.server.db_set("disk_gigabytes", 0)

		self.assertEqual(trial.Trial(self.site()).get_conversion_plan(), paid)

	def test_a_chosen_plan_that_is_no_longer_offered_holds_the_trial(self):
		self.price_trial(15)
		frappe.db.set_value("Plan", "trial-lifecycle-plan", "available_on_trial", 1)
		self.site().db_set("conversion_plan", "trial-lifecycle-plan")
		self.enterContext(patch("central.signups.trial.Trial.get_plan_choices", return_value=[]))

		with patch("central.signups.trial.has_active_payment_method", return_value=True):
			trial.convert_team(self.team.name)

		site = self.site()
		self.assertEqual(site.trial_state, "Active")
		self.assertIn("no longer offered", site.trial_error)

	def test_a_trial_above_the_spending_limit_stays_a_trial_until_the_limit_is_raised(self):
		self.price_trial(30)
		self.headroom.return_value = 20
		with patch("central.signups.trial.has_active_payment_method", return_value=True):
			trial.convert_team(self.team.name)

			site = self.site()
			self.assertEqual(site.trial_state, "Active")
			self.assertIn("spending limit", site.trial_error)
			self.assertTrue(trial.get_trial_status(self.server.name)["held"])

			self.headroom.return_value = 30
			site = self.run_on(1)

		self.assertEqual(site.trial_state, "Converted")
		self.assertFalse(site.trial_error)

	def test_a_converted_server_that_is_still_starting_holds_its_rate(self):
		self.price_trial(30)
		self.site().db_set("trial_state", "Converted")

		self.assertEqual(trial.get_starting_rate(self.team.name), 30)

	def test_a_terminated_server_from_a_failed_conversion_holds_no_rate(self):
		self.price_trial(30)
		self.site().db_set({"trial_state": "Converted", "trial_error": "Could not start"})
		self.server.db_set("status", "Terminated")

		self.assertEqual(trial.get_starting_rate(self.team.name), 0)

	def test_a_trial_waits_while_another_conversion_uses_the_limit(self):
		self.price_trial(30)
		self.headroom.return_value = 40
		with patch("central.signups.trial.get_starting_rate", return_value=20):
			self.assertFalse(trial.Trial(self.site()).convert_within_limit())

		self.assertEqual(self.site().trial_state, "Active")

	def test_an_ended_trial_above_the_spending_limit_is_held(self):
		self.price_trial(30)
		self.headroom.return_value = 0
		self.site().db_set({"trial_state": "Ended", "conversion_plan": "trial-lifecycle-plan"})
		with patch("central.signups.trial.has_active_payment_method", return_value=True):
			trial.convert_team(self.team.name)

			self.assertEqual(self.site().trial_state, "Ended")
			self.assertIn("spending limit", self.site().trial_error)
			self.assertTrue(trial.get_trial_status(self.server.name)["held"])

	def test_a_payment_method_leaves_an_ended_trial_closed(self):
		self.site().db_set("trial_state", "Ended")
		self.assertFalse(trial.get_trial_status(self.server.name)["can_keep"])

		self.activate_payment_method()

		self.assertEqual(self.site().trial_state, "Ended")
		with patch("central.signups.trial.has_active_payment_method", return_value=True):
			self.assertTrue(trial.get_trial_status(self.server.name)["can_keep"])

	def test_a_payment_method_keeps_an_ended_trial_whose_plan_was_chosen_after_it_ended(self):
		self.price_trial(30)
		self.site().db_set({"trial_state": "Ended", "conversion_plan": "trial-lifecycle-plan"})

		self.activate_payment_method()

		self.assertEqual(self.site().trial_state, "Converted")
		self.assert_conversion_queued()

	def test_choosing_a_plan_keeps_an_ended_trial_of_a_team_that_pays(self):
		self.price_trial(30)
		self.site().db_set("trial_state", "Ended")
		self.enterContext(
			patch(
				"central.signups.trial.Trial.get_plan_choices",
				return_value=[{"name": "trial-lifecycle-plan"}],
			)
		)
		with patch("central.signups.trial.has_active_payment_method", return_value=True):
			trial.Trial.load(self.site().name).choose_plan("trial-lifecycle-plan")

		self.assertEqual(self.site().trial_state, "Converted")
		self.assert_conversion_queued()
		self.funnel.assert_any_call(
			"trial_plan_picked", self.team.name, None, site=self.site().name, plan="trial-lifecycle-plan"
		)

	def test_the_daily_job_keeps_an_ended_trial_that_waits_for_its_payment(self):
		self.price_trial(30)
		self.site().db_set(
			{
				"trial_state": "Ended",
				"trial_deletes_on": add_days(nowdate(), 7),
				"conversion_plan": "trial-lifecycle-plan",
			}
		)
		with patch("central.signups.trial.has_active_payment_method", return_value=True):
			site = self.run_on(0)

		self.assertEqual(site.trial_state, "Converted")

	def test_only_a_billing_manager_is_offered_to_keep_a_trial(self):
		self.site().db_set("trial_state", "Ended")
		with (
			patch("central.signups.trial.has_active_payment_method", return_value=True),
			self.set_user("Guest"),
		):
			self.assertFalse(trial.get_trial_status(self.server.name)["can_keep"])

	def test_a_sleeping_server_is_subscribed_when_its_trial_converts(self):
		self.server.db_set("status", "Paused")
		VirtualMachine.ensure_subscription_enabled.reset_mock()

		trial.Trial(self.site()).convert()

		VirtualMachine.ensure_subscription_enabled.assert_called_once()

	def test_resize_options_say_a_converted_server_is_still_starting(self):
		from central.billing.api.dashboard.catalog import get_composed_config

		self.site().db_set("trial_state", "Converted")

		config = get_composed_config(self.server.name, self.team.name)

		self.assertTrue(config["starting"])
		self.assertIsNone(config["trial"])

	def assert_conversion_queued(self):
		frappe.enqueue.assert_any_call(
			trial.finish_conversion,
			site=self.site().name,
			queue="short",
			timeout=trial.CONVERSION_JOB_TIMEOUT_SECONDS,
			enqueue_after_commit=True,
			job_id=f"trial-convert:{self.site().name}",
			deduplicate=True,
		)

	def test_a_converted_server_that_the_trial_stopped_starts_again(self):
		self.site().db_set("trial_state", "Converted")
		self.server.db_set("status", "Stopped")
		with patch("central.integrations.servers.convert_trial_server") as convert_trial_server:
			trial.finish_conversion(self.site().name)

		convert_trial_server.assert_called_once_with(self.server.name, start=True)
		self.assertEqual(self.funnel_events(), ["trial_server_started"])

	def test_a_converted_server_that_was_running_sends_no_start_event(self):
		self.site().db_set("trial_state", "Converted")
		self.server.db_set("status", "Running")
		with patch("central.integrations.servers.convert_trial_server"):
			trial.finish_conversion(self.site().name)

		self.assertEqual(self.funnel_events(), [])

	def test_a_converted_trial_opens_the_site_that_its_end_closed(self):
		self.site().db_set({"trial_state": "Converted", "trial_site_closed": 1})
		with (
			patch("central.integrations.servers.convert_trial_server"),
			patch("central.integrations.pilot.update_site_configuration") as update_site_configuration,
			patch.object(SiteDomain, "apply_site_routes") as apply_site_routes,
		):
			trial.finish_conversion(self.site().name)

		update_site_configuration.assert_called_once_with(
			self.server.name, self.site().get_pilot_site_names(), trial.OPEN_SITE_CONFIGURATION
		)
		apply_site_routes.assert_called_once_with(self.site().name)
		self.assertFalse(self.site().trial_site_closed)
		self.assertIsNone(self.site().trial_error)

	def test_a_converted_site_that_stays_closed_is_retried_by_the_daily_job(self):
		self.site().db_set({"trial_state": "Converted", "trial_site_closed": 1})
		with (
			patch("central.integrations.servers.convert_trial_server"),
			patch("central.integrations.pilot.update_site_configuration", side_effect=RuntimeError("down")),
			patch.object(frappe.db, "rollback"),
		):
			trial.finish_conversion(self.site().name)

		self.assertIn("could not open", self.site().trial_error)

		self.site().db_set("trial_error", None)
		frappe.enqueue.reset_mock()
		trial.run_trials()
		self.assert_conversion_queued()

	def test_the_in_app_trial_status_carries_its_contract_fields(self):
		"""The site's billing tab reads these fields; their names are the contract with Pilot."""
		self.price_trial(40)
		frappe.db.set_value("Resource Action", {"server": self.server.name}, "reserved_monthly_rate", 30)
		status = trial.get_trial_status(self.server.name)

		self.assertEqual(
			set(status),
			{
				"state",
				"can_keep",
				"held",
				"ends_on",
				"days_left",
				"deletes_on",
				"plan",
				"app",
			},
		)
		# The reserved rate is older than the catalog; the subscription charges the catalog rate.
		self.assertEqual(
			status["plan"],
			{
				"name": "trial-lifecycle-plan",
				"title": "trial-lifecycle-plan",
				"monthly_rate": 40,
				"currency": "USD",
			},
		)

	def test_the_in_app_trial_status_names_the_app_the_trial_is_for(self):
		product = frappe.get_doc(
			{"doctype": "Product", "product_key": "crm-trial", "title": "CRM", "signup_app": "crm"}
		).insert()

		self.assertIsNone(trial.get_trial_status(self.server.name)["app"])

		self.site().db_set("product", product.name)
		self.assertEqual(trial.get_trial_status(self.server.name)["app"], "crm")

	def test_resize_options_say_the_trial_blocks_a_resize(self):
		from central.billing.api.dashboard.catalog import get_composed_config

		config = get_composed_config(self.server.name, self.team.name)

		self.assertFalse(config["resizable"])
		self.assertEqual(config["trial"]["state"], "Active")

	def test_resize_options_say_nothing_about_another_teams_trial(self):
		from central.billing.api.dashboard.catalog import get_composed_config

		other = frappe.get_doc(
			{"doctype": "Team", "team_name": "Other", "owner_user": "Administrator"}
		).insert()

		self.assertEqual(
			get_composed_config(self.server.name, other.name),
			get_composed_config("no-such-server", other.name),
		)

	def test_a_pending_action_defers_the_conversion_to_the_daily_job(self):
		"""Any pending action on the server, not only a resize, defers it with a reason to retry."""
		self.site().db_set("trial_state", "Converted")
		for action in ("resize", "restart"):
			pending = frappe.get_doc(
				{
					"doctype": "Resource Action",
					"action": action,
					"team": self.team.name,
					"region": self.region.name,
					"title": "pending",
					"resource_type": "Server",
					"server": self.server.name,
				}
			).insert(ignore_permissions=True)
			with patch("central.integrations.servers.convert_trial_server") as convert_trial_server:
				trial.finish_conversion(self.site().name)

			convert_trial_server.assert_not_called()
			self.assertIn("Another action is running", self.site().trial_error)
			pending.db_set("status", "Succeeded")

	def test_a_failed_conversion_leaves_the_reason_and_the_daily_job_retries_it(self):
		self.site().db_set("trial_state", "Converted")
		with (
			patch("central.integrations.servers.convert_trial_server", side_effect=RuntimeError("down")),
			patch.object(frappe.db, "rollback"),
		):
			trial.finish_conversion(self.site().name)

		self.assertIn("start its server", self.site().trial_error)

		frappe.enqueue.reset_mock()
		trial.run_trials()
		self.assert_conversion_queued()

	def test_a_team_that_pays_during_the_close_gets_its_site_back(self):
		self.site().db_set("trial_state", "Ended")

		def pay_during_close(*args):
			self.site().db_set("trial_state", "Converted")

		with (
			patch.object(SiteDomain, "apply_site_routes", side_effect=pay_during_close),
			patch("central.integrations.pilot.update_site_configuration") as update_site_configuration,
		):
			trial.close_site(self.site().name)

		# Its conversion job may have found the site open already, so the close opens it again itself.
		self.assertEqual(update_site_configuration.call_args.args[2], trial.OPEN_SITE_CONFIGURATION)
		self.assertFalse(self.site().trial_site_closed)
		self.assertEqual(self.sent_events(), [])

	def test_only_an_ended_trial_takes_a_backup_to_download(self):
		with self.assertRaisesRegex(frappe.ValidationError, "ended trial"):
			trial.Trial(self.site()).queue_backup()

		self.site().db_set("trial_state", "Ended")
		with patch.object(trial.Trial, "enqueue_job") as enqueue_job:
			trial.Trial(self.site()).queue_backup()
		enqueue_job.assert_called_once_with(trial.take_backup, "trial-backup")

	def test_a_trial_backup_starts_a_stopped_server(self):
		self.site().db_set("trial_state", "Ended")
		self.server.db_set({"status": "Stopped", "sleep_state": None})
		self.addCleanup(frappe.cache.delete_value, trial.Trial(self.site()).backup_task_key)
		with (
			patch("central.integrations.servers.start_server") as start_server,
			patch("central.integrations.pilot.queue_site_backup", return_value="task-1") as queue_site_backup,
		):
			trial.take_backup(self.site().name)

		start_server.assert_called_once_with(self.server.name)
		queue_site_backup.assert_called_once_with(self.server.name, self.site().get_pilot_site_names())

	def test_a_trial_backup_repairs_the_bucket_key_first(self):
		from central.infrastructure.doctype.virtual_machine.backup_key import BackupKey

		self.site().db_set("trial_state", "Ended")
		self.addCleanup(frappe.cache.delete_value, trial.Trial(self.site()).backup_task_key)
		steps = []
		with (
			patch.object(BackupKey, "repair", side_effect=lambda: steps.append("repair")),
			patch(
				"central.integrations.pilot.queue_site_backup",
				side_effect=lambda *args: steps.append("backup") or "task-1",
			),
		):
			trial.take_backup(self.site().name)
			self.site().db_set("trial_backup_taken_on", frappe.utils.now_datetime())
			trial.take_backup(self.site().name)

		self.assertEqual(steps, ["backup", "repair", "backup"])

	def test_a_trial_backup_offers_the_newest_files_and_a_config_with_only_the_encryption_keys(self):
		from central.api.sites import download_trial_site_backup

		database, config = (
			"20261201_120000-site-database.sql.gz",
			"20261201_120000-site-site_config_backup.json",
		)
		backup = {
			"timestamp": "20261201_120000",
			"created_at": "2026-12-01T12:00:00+00:00",
			"files": [
				{"filename": database, "kind": "database", "size_bytes": 10, "path": database},
				{"filename": config, "kind": "site_config", "size_bytes": 1, "path": config},
			],
		}
		self.site().db_set("trial_state", "Ended")
		ended = trial.Trial(self.site())
		self.enterContext(patch("central.integrations.pilot.get_latest_site_backup", return_value=backup))

		files = ended.get_latest_backup()["files"]
		self.assertEqual(
			[(file["file_id"], file["size_bytes"]) for file in files], [(database, 10), (config, None)]
		)
		for timestamp, file_id in (("20261130_120000", database), ("20261201_120000", "other.tar")):
			with self.assertRaises(frappe.DoesNotExistError):
				ended.open_backup_file(timestamp, file_id)

		site_config = Mock()
		site_config.json.return_value = {
			"db_name": "site",
			"db_password": "server-secret",
			"encryption_key": "fernet-key",
		}
		site_config.__enter__ = Mock(return_value=site_config)
		site_config.__exit__ = Mock(return_value=False)
		# The config is rewritten to its keys, so a resume asks for the whole file again.
		with (
			patch("central.integrations.pilot.open_site_backup_file", return_value=site_config) as open_file,
			patch("frappe.get_request_header", return_value="bytes=100-"),
		):
			response = download_trial_site_backup(self.site().name, "20261201_120000", config)

		open_file.assert_called_once_with(
			self.server.name,
			self.site().get_pilot_site_names(),
			"20261201_120000",
			config,
			None,
			stream=False,
		)
		self.assertEqual(frappe.parse_json(response.get_data(as_text=True)), {"encryption_key": "fernet-key"})
		self.assertIn("site_config_backup.json", response.headers["Content-Disposition"])

	def test_a_trial_backup_download_resumes_from_the_byte_the_browser_asks_for(self):
		from central.api.sites import download_trial_site_backup

		archive = "20261201_120000-site-private-files.tar"
		backup = {
			"timestamp": "20261201_120000",
			"created_at": "2026-12-01T12:00:00+00:00",
			"files": [{"filename": archive, "kind": "private-file", "size_bytes": 2048, "path": archive}],
		}
		self.site().db_set("trial_state", "Ended")
		self.enterContext(patch("central.integrations.pilot.get_latest_site_backup", return_value=backup))
		part = Mock(status_code=206)
		part.headers = {
			"Content-Length": "1024",
			"Content-Range": "bytes 1024-2047/2048",
			"Accept-Ranges": "bytes",
			"ETag": '"archive-1"',
		}
		part.iter_content.return_value = iter([b"x" * 1024])

		resume = {"Range": "bytes=1024-", "If-Range": '"archive-1"'}
		for asked, forwarded in ((resume, resume), ({**resume, "Range": "bytes=0-1,5-9"}, {})):
			with (
				patch("central.integrations.pilot.open_site_backup_file", return_value=part) as open_file,
				patch("frappe.get_request_header", side_effect=asked.get),
			):
				response = download_trial_site_backup(self.site().name, "20261201_120000", archive)

			self.assertEqual(open_file.call_args.args[4], forwarded)

		self.assertEqual(response.status_code, 206)
		self.assertEqual(response.headers["Content-Range"], "bytes 1024-2047/2048")
		self.assertEqual(response.headers["ETag"], '"archive-1"')
		self.assertEqual(response.headers["X-Accel-Buffering"], "no")

	def test_a_backup_file_that_is_only_in_the_bucket_is_read_from_the_bucket(self):
		from central.api.sites import download_trial_site_backup
		from central.integrations.object_storage import ObjectStorageNotFound

		archive, config = (
			"20261201_120000-site-private-files.tar",
			"20261201_120000-site-site_config_backup.json",
		)
		backup = {
			"timestamp": "20261201_120000",
			"created_at": "2026-12-01T12:00:00+00:00",
			"files": [
				{"filename": archive, "kind": "private-file", "size_bytes": 2048, "path": ""},
				{"filename": config, "kind": "site_config", "size_bytes": 1, "path": ""},
			],
		}
		self.site().db_set("trial_state", "Ended")
		self.enterContext(patch("central.integrations.pilot.get_latest_site_backup", return_value=backup))
		self.enterContext(patch.object(Site, "get_pilot_site_names", return_value=["new.name", "old.name"]))
		open_on_server = self.enterContext(patch("central.integrations.pilot.open_site_backup_file"))
		bucket = Mock()
		self.enterContext(patch.object(trial.TrialBackup, "get_bucket", return_value=bucket))
		folder = "backups/20261201/120000"
		resume = {"Range": "bytes=1024-", "If-Range": '"archive-1"'}

		part = Mock(status_code=206, headers={"Content-Range": "bytes 1024-2047/2048"})
		part.iter_content.return_value = iter([b"x"])
		bucket.open_object.side_effect = [ObjectStorageNotFound(), part]
		with patch("frappe.get_request_header", side_effect=resume.get):
			response = download_trial_site_backup(self.site().name, "20261201_120000", archive)

		self.assertEqual(
			[call.args for call in bucket.open_object.call_args_list],
			[
				(f"sites/new.name/{folder}/{archive}", resume, None),
				(f"sites/old.name/{folder}/{archive}", resume, None),
			],
		)
		self.assertEqual(response.headers["Content-Range"], "bytes 1024-2047/2048")

		# The config still leaves Central with only its keys, and is never streamed.
		content = MagicMock()
		content.json.return_value = {"db_password": "server-secret", "encryption_key": "fernet-key"}
		bucket.open_object.side_effect = [content]
		with patch("frappe.get_request_header", side_effect=resume.get):
			response = download_trial_site_backup(self.site().name, "20261201_120000", config)

		self.assertEqual(
			bucket.open_object.call_args.args, (f"sites/new.name/{folder}/{config}", None, 1024 * 1024)
		)
		self.assertEqual(frappe.parse_json(response.get_data(as_text=True)), {"encryption_key": "fernet-key"})

		bucket.open_object.side_effect = ObjectStorageNotFound
		with self.assertRaisesRegex(frappe.DoesNotExistError, "Take a new backup"):
			trial.Trial(self.site()).open_backup_file("20261201_120000", archive)
		open_on_server.assert_not_called()

	def test_the_console_hears_that_a_trial_backup_failed(self):
		self.site().db_set("trial_state", "Ended")
		self.addCleanup(frappe.cache.delete_value, trial.Trial(self.site()).backup_task_key)
		with (
			patch("central.integrations.pilot.queue_site_backup", side_effect=RuntimeError("down")),
			patch.object(Site, "log_error"),
		):
			trial.take_backup(self.site().name)

		self.assertEqual(trial.Trial(self.site()).get_backup_status(), {"failed": True, "backup": None})

		# A new request clears the failure, and a server that is still waking up has no backup yet.
		with patch.object(trial.Trial, "enqueue_job"):
			trial.Trial(self.site()).queue_backup()
		with patch(
			"central.integrations.pilot.get_latest_site_backup", side_effect=requests.ConnectionError()
		):
			self.assertEqual(trial.Trial(self.site()).get_backup_status(), {"failed": False, "backup": None})

		# Pilot can fail the backup after it queued it.
		with (
			patch("central.integrations.pilot.queue_site_backup", return_value="task-1"),
			patch("central.integrations.pilot.get_task", return_value={"status": "failed"}),
		):
			trial.take_backup(self.site().name)
			self.assertEqual(trial.Trial(self.site()).get_backup_status(), {"failed": True, "backup": None})
		frappe.cache.delete_value(trial.Trial(self.site()).backup_task_key)

		refused = requests.HTTPError(response=Mock(status_code=403))
		with (
			patch("central.integrations.pilot.get_latest_site_backup", side_effect=refused),
			self.assertRaises(requests.HTTPError),
		):
			trial.Trial(self.site()).get_backup_status()

	def test_only_an_owner_or_admin_downloads_a_trial_backup(self):
		from central.api.sites import backup_trial_site, get_trial_site_backup
		from central.tests.test_iam import ensure_user

		developer = ensure_user("trial.developer@example.test")
		admin = ensure_user("trial.admin@example.test")
		self.team.append("members", {"user": developer, "role": "Developer", "status": "Active"})
		self.team.append("members", {"user": admin, "role": "Admin", "status": "Active"})
		self.team.save()
		self.site().db_set("trial_state", "Ended")

		for user in ("Guest", developer):
			for route in (backup_trial_site, get_trial_site_backup):
				with self.subTest(user=user, route=route.__name__), self.set_user(user):
					with self.assertRaises(frappe.PermissionError):
						route(self.site().name)

		status = {"failed": False, "backup": None}
		with self.set_user(admin), patch.object(trial.Trial, "get_backup_status", return_value=status):
			self.assertEqual(get_trial_site_backup(self.site().name), status)

	def test_an_ended_trial_cannot_be_started(self):
		self.site().db_set("trial_state", "Ended")

		with self.assertRaisesRegex(frappe.ValidationError, "Add a payment method"):
			submit_command("start", self.team.name, self.server.name)
		with (
			patch("central.resource_actions.has_active_payment_method", return_value=True),
			self.assertRaisesRegex(frappe.ValidationError, "Upgrade from trial"),
		):
			submit_command("start", self.team.name, self.server.name)

	def test_a_team_has_a_limited_number_of_free_trial_sites(self):
		with self.change_settings("Central Settings", trial_servers_per_team=1):
			with self.assertRaisesRegex(frappe.ValidationError, f"trial at {self.site().name} is still open"):
				validate_trial_site(self.team.name)

	def test_an_owner_gets_no_new_trials_by_making_another_team(self):
		owner = frappe.get_doc(
			{
				"doctype": "User",
				"email": f"owner-{frappe.generate_hash(length=8)}@example.test",
				"first_name": "Owner",
			}
		).insert()
		self.team.db_set("owner_user", owner.name)
		other = frappe.get_doc({"doctype": "Team", "team_name": "Second", "owner_user": owner.name}).insert()

		with self.change_settings("Central Settings", trial_servers_per_team=1):
			with self.assertRaisesRegex(frappe.ValidationError, "is still open"):
				validate_trial_site(other.name)

			self.site().db_set("trial_state", "Deleted")
			validate_trial_site(other.name)

	def test_a_server_whose_site_is_not_recorded_yet_still_counts_toward_the_limit(self):
		frappe.db.delete("Site", {"server": self.server.name})

		with self.change_settings("Central Settings", trial_servers_per_team=1):
			with self.assertRaisesRegex(frappe.ValidationError, "still being set up"):
				validate_trial_site(self.team.name)

	def test_the_billing_panel_reads_the_open_trial_of_the_server(self):
		status = trial.get_trial_status(self.server.name)
		self.assertEqual(status["state"], "Active")
		self.assertEqual(status["days_left"], 14)
		self.assertIsNone(trial.get_trial_status(self.server.name, site="other.example.test"))

		self.site().db_set("trial_state", "Converted")
		self.assertIsNone(trial.get_trial_status(self.server.name))

	def test_an_operator_extends_an_ended_trial_and_its_site_opens(self):
		self.site().db_set(
			{
				"trial_state": "Ended",
				"trial_ends_on": nowdate(),
				"trial_deletes_on": nowdate(),
				"trial_site_closed": 1,
			}
		)

		self.site().extend_trial(7)

		site = self.site()
		self.assertEqual(site.trial_state, "Active")
		self.assertEqual(getdate(site.trial_ends_on), getdate(add_days(nowdate(), 7)))
		self.assertIsNone(site.trial_deletes_on)
		with (
			patch("central.integrations.pilot.update_site_configuration") as update_site_configuration,
			patch.object(SiteDomain, "apply_site_routes") as apply_site_routes,
		):
			trial.open_extended_site(site.name)
		update_site_configuration.assert_called_once_with(
			self.server.name, site.get_pilot_site_names(), trial.OPEN_SITE_CONFIGURATION
		)
		apply_site_routes.assert_called_once_with(site.name)
		self.assertFalse(self.site().trial_site_closed)

	def test_an_extended_trial_whose_server_an_earlier_flow_stopped_starts_it(self):
		self.site().db_set({"trial_state": "Ended", "trial_ends_on": nowdate()})
		self.server.db_set({"status": "Stopped", "sleep_state": None})

		self.site().extend_trial(7)

		self.assertTrue(frappe.db.exists("Resource Action", {"server": self.server.name, "action": "start"}))

	def test_an_operator_ends_an_active_trial_now(self):
		with patch.object(trial.Trial, "enqueue_job"):
			self.site().end_trial_now()

		self.assertEqual(self.site().trial_state, "Ended")

	def test_an_operator_converts_a_trial_without_a_payment_method(self):
		self.price_trial(30)

		with patch.object(trial.Trial, "enqueue_job"):
			self.site().convert_trial()

		self.assertEqual(self.site().trial_state, "Converted")
		self.assertIn("converted the trial", self.trial_comments())

	def test_an_operator_conversion_keeps_the_spending_limit(self):
		self.price_trial(30)
		self.headroom.return_value = 10

		with self.assertRaisesRegex(frappe.ValidationError, "spending limit"):
			self.site().convert_trial()

	def test_ending_a_trial_keeps_its_ai_key(self):
		with (
			patch.object(trial.Trial, "enqueue_job"),
			patch.object(trial.AITrialKey, "queue_revoke") as revoke,
		):
			self.site().end_trial_now()

		revoke.assert_not_called()

	def test_converting_a_trial_hands_its_ai_key_to_the_team_and_notes_a_trial_without_one(self):
		with (
			patch.object(trial.Trial, "enqueue_job"),
			patch.object(trial.AITrialKey, "queue_convert", return_value=True) as convert,
		):
			trial.Trial(self.site()).convert()
		convert.assert_called_once_with(self.server.name)
		self.assertNotIn("AI key", self.trial_comments())

		self.site().db_set("trial_state", "Active")
		with (
			patch.object(trial.Trial, "enqueue_job"),
			patch.object(trial.AITrialKey, "queue_convert", return_value=False),
		):
			trial.Trial(self.site()).convert()
		self.assertIn("no live AI key to hand over", self.trial_comments())

	def test_only_an_operator_changes_a_trial(self):
		with self.set_user("Guest"), self.assertRaises(frappe.PermissionError):
			self.site().extend_trial(7)
