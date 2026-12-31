from collections.abc import Callable, Iterable
from functools import cached_property
from urllib.parse import urlsplit

import frappe
import requests
from frappe import _
from frappe.utils import (
	add_days,
	cint,
	date_diff,
	flt,
	formatdate,
	get_datetime,
	getdate,
	now_datetime,
	nowdate,
)

from central.billing.catalog.trials import is_trial_plan
from central.iam import can
from central.infrastructure.doctype.resource_action.resource_action import PENDING_STATES
from central.infrastructure.doctype.site.site import Site
from central.notification.engine import dispatch, queue_event
from central.services.doctype.ai_trial_key.ai_trial_key import AITrialKey
from central.signups.backup import TrialBackup, keep_backup
from central.signups.doctype.product.product import get_email_product
from central.signups.eligibility import has_active_payment_method
from central.signups.funnel import capture_trial_event

OPEN_STATES = ("Active", "Ended")
# Trial emails spell out the month, so 04-12-2026 cannot read as 12 April.
NOTICE_DATE_FORMAT = "d MMMM yyyy"
# The Trial Last Notice values before the warnings, in the order the emails go out.
EARLY_NOTICES = ("", "unopened", "tips", "check-in")
# The product emails that go out on a day the product chooses, with their Trial Last Notice.
SCHEDULED_NOTICES = (("trial_tips", "tips"), ("trial_check_in", "check-in"))
# The hour of the first `send_trial_emails` run in hooks.py.
EMAIL_JOB_HOUR = 14
# How long the console reports that the backup it asked for failed.
# How long the console can follow the backup it asked for.
BACKUP_TASK_SECONDS = 60 * 60
BACKUP_FAILED = "failed"
# The daily job sends its emails in jobs of this many, so a busy night does not fill the queue.
NOTICE_BATCH_SIZE = 50
# The conversion runs on the short queue, so the nightly close and backup jobs on the long queue do
# not hold a paid site closed. Opening the site can wait for a server to start (15 minutes) and for
# Pilot to wake, longer than the short queue's default timeout.
CONVERSION_JOB_TIMEOUT_SECONDS = 25 * 60
FAILED_TASK_STATES = ("failed", "killed")
DOWNLOADABLE_BACKUP_KINDS = ("database", "public-file", "private-file", "site_config")
# The site config file also holds the server's database credentials, as Pilot keeps from a trial. A
# trial's backup gives only the keys that its encrypted passwords and encrypted backups need.
ENCRYPTION_CONFIG_KEYS = ("encryption_key", "backup_encryption_key")
# A trial that closed before Central closed sites only at the proxy has maintenance mode on, so opening
# a site turns it off. Remove this once those trials are deleted.
OPEN_SITE_CONFIGURATION = {"maintenance_mode": None, "allow_reads_during_maintenance": None}

# The states a trial may move to from each state. Converted and Deleted are final.
TRANSITIONS = {
	"": {"Active", "Converted"},
	"Active": {"Active", "Ended", "Converted", "Deleted"},
	"Ended": {"Active", "Ended", "Converted", "Deleted"},
	"Converted": set(),
	"Deleted": set(),
}


class InvalidTrialTransition(frappe.ValidationError):
	"""A trial state change that the lifecycle does not allow."""


class TrialSettings:
	"""The trial clock of one product: Central Settings, with the Product's own days when it sets them."""

	def __init__(self, product: str | None = None):
		settings = frappe.get_cached_doc("Central Settings")
		product_days = (
			frappe.db.get_value(
				"Product", product, ["trial_days", "trial_deletion_days", "one_trial_warning"], as_dict=True
			)
			if product
			else None
		) or frappe._dict()

		self.days = cint(product_days.trial_days) or cint(settings.trial_days)
		self.deletion_days = cint(product_days.trial_deletion_days) or cint(settings.trial_deletion_days)
		self.notice_days = cint(settings.trial_notice_days)
		self.backup_retention_days = cint(settings.trial_backup_retention_days) or 90
		self.backups_paused = bool(settings.pause_trial_backups)
		self.one_warning = bool(product_days.one_trial_warning)


class Trial:
	"""The free trial of one Site: its clock, its emails and its conversion to a paid site.

	Every state change goes through `move_to`, which refuses a change that `TRANSITIONS` does not allow."""

	def __init__(self, site: Site, notices: list[dict] | None = None):
		self.site = site
		# The daily job collects the emails here and sends them in batches. Elsewhere each one is queued.
		self.notices = notices

	@classmethod
	def load(cls, site: str, for_update: bool = False, notices: list[dict] | None = None) -> "Trial":
		return cls(frappe.get_doc("Site", site, for_update=for_update), notices)

	@classmethod
	def find_open(cls, server: str) -> "Trial | None":
		"""The open trial on `server`, or None."""
		site = frappe.db.get_value("Site", {"server": server, "trial_state": ["in", OPEN_STATES]})
		return cls.load(site) if site else None

	@cached_property
	def settings(self) -> TrialSettings:
		return TrialSettings(self.site.product)

	@property
	def state(self) -> str:
		return self.site.trial_state or ""

	@property
	def is_open(self) -> bool:
		return self.state in OPEN_STATES

	@property
	def address(self) -> str:
		"""The site's address as the customer knows it, the same one the notification emails name."""
		return urlsplit(self.site.routed_url).hostname

	def move_to(self, state: str, **values) -> None:
		"""Set the trial state, with the fields that change with it. A new site is not saved yet."""
		if state not in TRANSITIONS[self.state]:
			frappe.throw(
				_("A trial in state {0} cannot move to {1}.").format(self.state or _("none"), state),
				InvalidTrialTransition,
			)

		values = {"trial_state": state, **values}
		if self.site.is_new():
			self.site.update(values)
		else:
			self.site.db_set(values)

	def start(self) -> None:
		"""Start the clock on a new trial site, before it is saved. It does not wait for the
		customer to open the site, so an abandoned trial still ends. A team that already pays has no trial."""
		if self.state or not self.site.is_trial():
			return

		if not self.site.get_creation_request().is_free_trial:
			self.move_to("Converted")
			return

		self.move_to("Active", trial_ends_on=add_days(nowdate(), self.settings.days))

	@property
	def is_waiting_for_payment(self) -> bool:
		"""Whether an active payment method converts this trial. An Ended trial waits only when the
		customer chose a plan after it ended: that choice keeps the site. A card added for another
		product must not bring back and bill a site the customer left."""
		return self.state == "Active" or (self.state == "Ended" and bool(self.site.conversion_plan))

	def convert_if_paid(self) -> bool:
		"""Convert the trial when it waits for payment and its team has an active payment method.
		Returns whether it converted."""
		return (
			self.is_waiting_for_payment
			and has_active_payment_method(self.site.team)
			and self.convert_within_limit()
		)

	def convert_within_limit(self) -> bool:
		"""Convert the trial when its plan fits the team's spending limit. Otherwise it stays a
		trial, and the daily job tries again."""
		from central.billing.catalog.subscriptions import remaining_headroom

		team = self.site.team
		# A converted server gets its subscription only when it runs its paid plan, so its rate is held here.
		frappe.db.get_value("Team", team, "name", for_update=True)
		available = remaining_headroom(team, for_update=True) - get_starting_rate(team)
		if is_trial_plan(self.get_server_plan()) and not self.get_conversion_plan():
			self.site.db_set(
				"trial_error",
				_("No paid plan is available for this site, or the chosen plan is no longer offered."),
			)
			return False
		if self.get_monthly_rate() > available:
			self.site.db_set("trial_error", _("The site's plan is above the team's spending limit."))
			return False

		self.convert()
		return True

	def choose_plan(self, plan: str) -> None:
		"""Keep the paid plan the customer picked for the conversion. A team whose payment
		method is already active converts now."""
		if not self.is_open:
			frappe.throw(_("This site has no open trial."))
		if plan not in {choice["name"] for choice in self.get_plan_choices()}:
			frappe.throw(_("This plan is not available for this site. Choose a plan from the list."))

		self.site.db_set({"conversion_plan": plan, "trial_error": None})
		capture_trial_event(
			"trial_plan_picked", self.site.team, self.site.product, site=self.site.name, plan=plan
		)
		self.convert_if_paid()

	def convert(self) -> None:
		"""Start billing the site's server on its paid plan, keep it awake, and start it again if the
		trial stopped it.
		The trial's AI key is handed to the team in the background, best effort: its outcome is the
		AI Trial Key record's; a failure is a comment here and the key is revoked."""
		# The plan is checked once, here. The move goes to it even if the catalog changes after.
		self.move_to(
			"Converted", trial_error=None, conversion_plan=self.get_conversion_plan(), **self.get_cost()
		)
		if not AITrialKey.queue_convert(self.site.server):
			self.site.add_comment(
				"Info", _("The trial has no live AI key to hand over. The team creates one in the dashboard.")
			)
		capture_trial_event(
			"trial_converted",
			self.site.team,
			self.site.product,
			site=self.site.name,
			days_in_trial=date_diff(nowdate(), self.site.creation),
		)
		self.notify("trial_converted", "converted")

		# A sleeping server is paid for like a running one. A stopped server gets its subscription
		# when the conversion job starts it, and a server on a trial plan when it runs its paid plan.
		server = frappe.get_doc("Virtual Machine", self.site.server)
		if server.status in ("Running", "Paused"):
			server.ensure_subscription_enabled()

		self.queue_conversion()

	def finish_conversion(self) -> None:
		"""Open the site that the ended trial closed, and move the server off its trial plan, or else
		turn idle sleep off and start it when it is stopped. Safe to repeat, so the daily job runs it
		again after a failure."""
		from central.integrations.servers import convert_trial_server

		if self.state != "Converted":
			return

		# A resize or a power action also changes the server's power, so two jobs must not race
		# on it. The daily job runs the conversion again once that action is done.
		if frappe.db.exists(
			"Resource Action", {"resource_id": self.site.server, "status": ["in", PENDING_STATES]}
		):
			self.record_error(_("Another action is running on this server. The conversion retries tomorrow."))
			return

		TrialBackup(self).discard_on_conversion()
		server = frappe.db.get_value("Virtual Machine", self.site.server, ["plan", "status"], as_dict=True)
		try:
			if is_trial_plan(server.plan):
				# The site opens before the resize, which changes the server's power.
				self.open_site()
				self.queue_plan_move()
			else:
				convert_trial_server(self.site.server, start=server.status == "Stopped")
				self.open_site()
				if server.status == "Stopped":
					capture_trial_event(
						"trial_server_started", self.site.team, self.site.product, site=self.site.name
					)
		# This worker boundary records every failure, and the daily job runs the conversion again.
		except Exception:
			frappe.db.rollback()
			self.record_error(
				_("Central could not open this paid site or start its server. It retries tomorrow.")
			)
			return

		self.site.db_set("trial_error", None)

	def advance(self, today) -> None:
		"""Run today's step: convert, warn, end, close or delete."""
		if self.state == "Converted":
			self.queue_conversion()
		elif self.is_server_terminated():
			self.delete()
		elif self.state == "Active":
			self.advance_active(today)
		else:
			self.advance_ended(today)

	def advance_active(self, today) -> None:
		if self.convert_if_paid():
			return

		if self.site.trial_site_closed:
			# An extended trial whose site did not open yet.
			self.enqueue_job(open_extended_site, "trial-open")

		if date_diff(self.site.trial_ends_on, today) <= 0:
			self.end(today)

	def retry_step(self) -> None:
		"""Run today's step again and, once today's email job has run, today's email."""
		today = getdate(nowdate())
		self.advance(today)
		if now_datetime().hour >= EMAIL_JOB_HOUR:
			self.send_due_email(today)

	def send_due_email(self, today) -> None:
		"""Send the email that is due today: a warning before the end or before deletion, else an early email."""
		# A team that added a card since midnight converts here, before it is warned.
		if self.convert_if_paid():
			return

		if self.state == "Ended":
			self.send_deletion_warning(today)
			return

		days_left = date_diff(self.site.trial_ends_on, today)
		if self.state != "Active" or days_left <= 0:
			return

		if days_left > self.settings.notice_days:
			self.send_early_email(today)
		elif days_left > 1:
			self.notify("trial_expiring", "ending")
		elif not (self.settings.one_warning and self.site.trial_last_notice == "ending"):
			# A second warning goes out on the last day.
			self.notify("trial_expiring", "last day")

	def send_deletion_warning(self, today) -> None:
		"""Warn the team of an ended trial before its site is deleted."""
		# The warning waits for `trial_ended`, which goes out once the site is closed. So the
		# order stays right, and the warning cannot follow `trial_ended` a second time.
		days_left = date_diff(self.site.trial_deletes_on, today)
		if self.site.trial_last_notice == "ended" and 0 < days_left <= self.settings.notice_days:
			self.notify("trial_deletion_soon", "deletion")

	def send_early_email(self, today) -> None:
		"""Before the warnings: the unopened reminder, then the product's tips and check-in emails.
		Each goes out once, in that order, and a later one replaces an earlier one that is due."""
		sent = self.site.trial_last_notice or ""
		if sent not in EARLY_NOTICES:
			return

		product = get_email_product(self.site.product)
		day = date_diff(today, self.site.creation)
		for event_type, notice in reversed(SCHEDULED_NOTICES):
			send_on_day = product.get_email_day(event_type) if product else None
			if send_on_day and day >= send_on_day:
				if EARLY_NOTICES.index(sent) < EARLY_NOTICES.index(notice):
					self.notify(event_type, notice)
				return

		if (
			not sent
			and self.site.ready_at
			and not self.site.claimed_at
			and getdate(self.site.ready_at) < today
		):
			# One reminder, from the day after the site is ready, to a team that has not opened it.
			self.notify("trial_unopened", "unopened")

	def advance_ended(self, today) -> None:
		if self.convert_if_paid():
			return

		days_left = date_diff(self.site.trial_deletes_on, today)
		if days_left <= 0:
			self.delete()
		elif not self.site.trial_site_closed:
			self.enqueue_job(close_site, "trial-close")
		# A trial that ended before Central kept backups gets none, so their servers do not all wake at once.
		elif self.is_backup_due():
			self.enqueue_job(keep_backup, "trial-keep-backup")

	def extend(self, days: int) -> None:
		"""Give the trial `days` more from today, or from its end date when that is later. An ended
		trial runs again and its site opens; its AI key, if it still has one, works on."""
		if not self.is_open:
			frappe.throw(_("Only an active or ended trial can be extended."))
		if days <= 0:
			frappe.throw(_("Enter a positive number of days."))

		was_ended = self.state == "Ended"
		ends_on = add_days(max(getdate(self.site.trial_ends_on), getdate(nowdate())), days)
		self.move_to(
			"Active", trial_ends_on=ends_on, trial_deletes_on=None, trial_last_notice=None, trial_error=None
		)
		if not was_ended:
			return
		if self.site.trial_site_closed:
			self.enqueue_job(open_extended_site, "trial-open")
		elif self.is_server_held_stopped():
			self.queue_server_action("start")

	def end(self, today) -> None:
		"""Close the trial's site and set the day its server is terminated. The close job tells the team."""
		if self.state != "Active":
			frappe.throw(_("Only an active trial can be ended."))

		deletes_on = add_days(today, self.settings.deletion_days)
		# A plan chosen while the trial ran is not a choice to keep the ended site.
		self.move_to("Ended", trial_deletes_on=deletes_on, trial_error=None, conversion_plan=None)
		capture_trial_event("trial_ended", self.site.team, self.site.product, site=self.site.name)
		self.enqueue_job(close_site, "trial-close")

	def close_site(self) -> None:
		"""Close the ended trial's site at the proxy, unless the team paid in the meantime: each address of
		the site redirects to Central's closed page, and its custom domains stop. No request reaches the
		server, so the close does not wake it, and operators and Central still reach it. The team hears
		that the trial ended only once the site is closed."""
		from central.infrastructure.doctype.site_domain.site_domain import SiteDomain

		if self.state != "Ended":
			return

		try:
			self.site.db_set({"trial_site_closed": 1, "trial_error": None})
			SiteDomain.apply_site_routes(self.site.name)
		# This worker boundary records every failure, and the daily job sends the close again.
		except Exception:
			frappe.db.rollback()
			self.record_error(_("Central could not close this trial's site. It retries tomorrow."))
			return

		# The team can pay while the close runs, after its conversion job found the site open.
		self.site.reload()
		if self.state == "Converted":
			self.open_paid_site()
			return

		self.notify("trial_ended", "ended")
		if not self.settings.backups_paused:
			self.enqueue_job(keep_backup, "trial-keep-backup")

	def open_site(self) -> None:
		"""Take the site that the ended trial closed out of maintenance mode, then route its address
		to the server again. A stopped server is started first, because Pilot answers only on a
		running one. Raises when Pilot refuses."""
		from central.infrastructure.doctype.site_domain.site_domain import SiteDomain
		from central.integrations.pilot import update_site_configuration
		from central.integrations.servers import start_server

		if not self.site.trial_site_closed:
			return

		if self.is_server_held_stopped():
			start_server(self.site.server)
		update_site_configuration(self.site.server, self.site.get_pilot_site_names(), OPEN_SITE_CONFIGURATION)
		self.site.db_set("trial_site_closed", 0)
		SiteDomain.apply_site_routes(self.site.name)

	def open_paid_site(self) -> None:
		"""Open the site of a trial that converted while its close ran. The daily job tries again
		after a failure."""
		try:
			self.open_site()
		# This worker boundary records every failure, and the daily job opens the site again.
		except Exception:
			frappe.db.rollback()
			self.record_error(_("Central could not open this paid site. It retries tomorrow."))

	def open_extended_site(self) -> None:
		"""Open the site of an extended trial. The daily job tries again after a failure."""
		if self.state != "Active":
			return

		try:
			self.open_site()
		# This worker boundary records every failure, and the daily job opens the site again.
		except Exception:
			frappe.db.rollback()
			self.record_error(_("Central could not open this extended trial's site. It retries tomorrow."))
			return

		self.site.db_set("trial_error", None)

	def queue_backup(self) -> None:
		"""Take a backup of the ended trial's site in the background, for its team to download."""
		if self.state != "Ended":
			frappe.throw(_("Only an ended trial's data can be downloaded here."))

		frappe.cache.delete_value(self.backup_task_key)
		self.enqueue_job(take_backup, "trial-backup")

	@property
	def backup_task_key(self) -> str:
		"""The cache key of the Pilot task of the backup asked for last, or of its failure."""
		return f"trial-backup-task:{self.site.name}"

	def take_backup(self) -> None:
		"""Ask Pilot for a backup of the site with its files, and keep its task for the console. A
		sleeping server wakes for it, and a stopped server is started first. With a kept backup, Pilot
		also uses the bucket, and a bucket key that no longer works fails the backup, so it is replaced."""
		from central.infrastructure.doctype.virtual_machine.backup_key import BackupKey
		from central.integrations.pilot import queue_site_backup
		from central.integrations.servers import start_server

		if self.is_server_held_stopped():
			start_server(self.site.server)
		if TrialBackup(self).is_kept:
			BackupKey(frappe.get_doc("Virtual Machine", self.site.server)).repair()
		task_id = queue_site_backup(self.site.server, self.site.get_pilot_site_names())
		frappe.cache.set_value(self.backup_task_key, task_id, expires_in_sec=BACKUP_TASK_SECONDS)

	def get_backup_status(self) -> dict:
		"""The newest backup of the ended trial's site, and whether the backup asked for last failed,
		at Central or in Pilot. A server that is still waking up has no answer yet, so its backup
		reads as None."""
		from central.integrations.pilot import get_task, is_pilot_starting

		task_id = frappe.cache.get_value(self.backup_task_key)
		if task_id == BACKUP_FAILED:
			return {"failed": True, "backup": None}

		try:
			if task_id and get_task(self.site.server, task_id)["status"] in FAILED_TASK_STATES:
				return {"failed": True, "backup": None}
			backup = self.get_latest_backup()
		except (requests.ConnectionError, requests.Timeout):
			backup = None
		except requests.HTTPError as error:
			if not is_pilot_starting(error.response):
				raise
			backup = None

		return {"failed": False, "backup": backup}

	def get_latest_backup(self) -> dict | None:
		"""The newest backup of the ended trial's site: when it was taken, and its files."""
		from central.integrations.pilot import get_latest_site_backup

		if self.state != "Ended":
			return None

		backup = get_latest_site_backup(self.site.server, self.site.get_pilot_site_names())
		if not backup:
			return None

		return {
			"timestamp": backup["timestamp"],
			"created_at": backup["created_at"],
			"files": [
				{
					"file_id": file["filename"],
					"kind": file["kind"],
					# Central sends only the keys of the site config, so its size is not the file's.
					"size_bytes": None if file["kind"] == "site_config" else file["size_bytes"],
					# Pilot gives a path only for a file on the server's disk.
					"is_offsite": not file["path"],
				}
				for file in backup["files"]
				if file["kind"] in DOWNLOADABLE_BACKUP_KINDS
			],
		}

	def get_backup_file(self, timestamp: str, file_id: str) -> dict:
		"""One file of the newest backup of the ended trial's site, or a not-found error."""
		backup = self.get_latest_backup()
		if not backup or backup["timestamp"] != timestamp:
			frappe.throw(_("This backup is not available. Take a new backup."), frappe.DoesNotExistError)

		for file in backup["files"]:
			if file["file_id"] == file_id:
				return file
		frappe.throw(_("This file is not part of the backup."), frappe.DoesNotExistError)

	def open_backup_file(
		self, timestamp: str, file_id: str, resume: dict[str, str] | None = None
	) -> tuple[dict, requests.Response]:
		"""One file of the newest backup of the ended trial's site, and its content as a stream, from
		the server's disk or its backup bucket. With the `resume` headers of a resumed download, only
		the part the browser still needs. The caller closes the response. For the site config file,
		it sends only `get_encryption_keys` of it, so the whole file is read here, not streamed."""
		from central.integrations.pilot import open_site_backup_file

		file = self.get_backup_file(timestamp, file_id)
		is_config = file["kind"] == "site_config"
		if is_config:
			resume = None
		if file["is_offsite"]:
			maximum_bytes = 1024 * 1024 if is_config else None
			return file, TrialBackup(self).open_file(timestamp, file_id, resume, maximum_bytes)

		return file, open_site_backup_file(
			self.site.server,
			self.site.get_pilot_site_names(),
			timestamp,
			file_id,
			resume,
			stream=not is_config,
		)

	def is_server_held_stopped(self) -> bool:
		"""Whether the server is stopped, not asleep. Traffic does not wake it."""
		server = frappe.get_doc("Virtual Machine", self.site.server)
		return server.status == "Stopped" and not server.is_sleeping

	def delete(self) -> None:
		"""Close the trial once its server is terminated. Until then, ask for a terminate each day,
		so a refused terminate is not lost. A protected server is kept: only an operator can
		protect a trial server, and Atlas refuses to terminate it."""
		if not self.is_server_terminated():
			if frappe.db.get_value("Virtual Machine", self.site.server, "is_termination_protected"):
				self.record_error(
					_(
						"Termination protection is on, so this trial's server is kept. Turn it off to delete it."
					)
				)
				return
			if frappe.db.exists(
				"Resource Action",
				{
					"resource_id": self.site.server,
					"action": "terminate",
					"status": ["in", ("Failed", "Timed Out")],
				},
			):
				self.record_error(
					_("Atlas did not terminate this trial's server. Central asks again tomorrow.")
				)
			self.queue_server_action("terminate")
			return

		# A trial that the customer terminated early costs only the days it ran.
		until = min(get_datetime(self.site.trial_ends_on), now_datetime())
		values = {"trial_error": None, **self.get_cost(until)}
		backup = TrialBackup(self)
		if backup.is_kept:
			# A customer who deleted the site chose to lose its data, so the next daily run deletes it.
			# A bucket that Pilot uploaded nothing to holds no data either.
			on_schedule = self.is_deleted_on_schedule()
			keeps_data = on_schedule and backup.has_backup()
			if on_schedule and not keeps_data:
				frappe.log_error(
					title="Trial backup missing",
					message=_(
						"Pilot uploaded no backup to the server's bucket, so the trial's data is deleted."
					),
					reference_doctype="Site",
					reference_name=self.site.name,
				)
			days = self.settings.backup_retention_days if keeps_data else 0
			values["trial_backup_deletes_on"] = add_days(nowdate(), days)
		self.move_to("Deleted", **values)
		capture_trial_event("trial_deleted", self.site.team, self.site.product, site=self.site.name)
		self.notify("trial_deleted", "deleted")

	def is_deleted_on_schedule(self) -> bool:
		"""Whether Central deletes the ended trial on its deletion date, rather than the customer."""
		deletes_on = self.site.trial_deletes_on
		return self.state == "Ended" and bool(deletes_on) and getdate(deletes_on) <= getdate(nowdate())

	def is_server_terminated(self) -> bool:
		return frappe.db.get_value("Virtual Machine", self.site.server, "status") == "Terminated"

	def get_status(self) -> dict:
		"""The open trial, for the console and the in-app billing panel."""
		has_payment_method = has_active_payment_method(self.site.team)
		return {
			"state": self.state,
			"can_keep": self.state == "Ended"
			and has_payment_method
			and can(frappe.session.user, self.site.team, "billing:manage"),
			"held": self.is_waiting_for_payment and has_payment_method,
			"ends_on": self.site.trial_ends_on,
			"days_left": max(date_diff(self.site.trial_ends_on, nowdate()), 0),
			"deletes_on": self.site.trial_deletes_on,
			"plan": self.get_plan(),
			# The site exists to try this app, so the in-app panel keeps it installed.
			"app": frappe.db.get_value("Product", self.site.product, "signup_app")
			if self.site.product
			else None,
		}

	def get_plan(self) -> dict | None:
		"""The plan the site converts to, at the rate its subscription will charge. The rate
		reserved at creation can be older than the catalog. None when the server has no plan."""
		return self.get_rated_plan(self.get_conversion_plan())

	def get_conversion_plan(self) -> str | None:
		"""A trial plan is never billed, so the site moves to the paid plan the customer chose,
		or else the cheapest one it may choose. A site on any other plan converts on it. None
		when the chosen plan is no longer a choice, so the trial holds until the customer chooses again."""
		plan = self.get_server_plan()
		if not is_trial_plan(plan):
			return plan
		if self.state == "Converted":
			return self.site.conversion_plan

		choices = [choice["name"] for choice in self.get_plan_choices()]
		if self.site.conversion_plan:
			return self.site.conversion_plan if self.site.conversion_plan in choices else None
		return choices[0] if choices else None

	def get_server_plan(self) -> str | None:
		return frappe.db.get_value("Virtual Machine", self.site.server, "plan")

	def get_plan_choices(self) -> list[dict]:
		"""The paid plans the site may move to, cheapest first. None is smaller than its trial plan,
		and none has a smaller disk than its server, because a disk cannot shrink."""
		from central.billing.catalog.composition import COMPUTE, DISK, MEMORY, composition_quantities
		from central.billing.catalog.server_plans import get_server_plans

		server = frappe.db.get_value(
			"Virtual Machine", self.site.server, ["region", "disk_gigabytes"], as_dict=True
		)
		catalog = get_server_plans(
			self.site.team,
			cluster=server.region,
			for_resize=1,
			server=self.site.server,
			include_console_only_plans=False,
		)
		rows = sorted(
			(row for rows in catalog["plans"].values() for row in rows), key=lambda row: row["rate"]
		)

		choices = []
		for row in rows:
			quantities = composition_quantities(row["includes"])
			specs = (quantities.get(COMPUTE, 0), quantities.get(MEMORY, 0), quantities.get(DISK, 0))
			if specs[2] < flt(server.disk_gigabytes):
				continue
			choices.append(
				{
					"name": row["plan"],
					"title": row["title"],
					"specs": "{0:g} vCPU · {1:g} GB RAM · {2:g} GB SSD".format(*specs),
					"monthly_rate": row["rate"],
					"currency": catalog["currency"],
				}
			)
		return choices

	def get_rated_plan(self, name: str | None) -> dict | None:
		"""A plan with its catalog rate in the team's currency and the server's region."""
		if not name:
			return None

		plan = frappe.get_doc("Plan", name)
		currency = frappe.db.get_value("Billing Profile", self.site.team, "currency")
		region = frappe.db.get_value("Virtual Machine", self.site.server, "region")
		return {
			"name": plan.name,
			"title": plan.title or plan.name,
			"monthly_rate": plan.get_rate(currency, region) if currency else None,
			"currency": currency,
		}

	def queue_plan_move(self) -> None:
		"""Resize the converted trial's server onto its paid plan. The resize also turns idle sleep
		off and starts the server. Its subscription opens once the server runs the paid plan."""
		from central.billing.catalog.subscriptions import get_plan_shape, get_server_shape
		from central.server_models import ResizeConfiguration

		plan = self.get_conversion_plan()
		if not plan:
			frappe.throw(_("No paid plan fits the team's spending limit."))

		server = frappe.get_doc("Virtual Machine", self.site.server)
		configuration = ResizeConfiguration.model_validate(
			{
				"plan": plan,
				"shape": get_plan_shape(plan),
				"from_plan": server.plan,
				"from_shape": get_server_shape(server),
			}
		)
		server.queue_action(
			"resize", requested_by="Administrator", request_payload=configuration.model_dump()
		)

	def get_summary(self) -> dict:
		"""What a new signup shows when this trial is still open."""
		return {
			"site": self.site.name,
			"server": self.site.server,
			"address": self.address,
			"url": self.site.primary_url,
			"product": self.site.product,
			**get_product_branding(self.site.product),
			"state": self.state,
			"ends_on": self.site.trial_ends_on,
			"deletes_on": self.site.trial_deletes_on,
		}

	def get_monthly_rate(self) -> float:
		"""What the converted subscription charges. A trial accepted no quote, so the rate reserved
		at creation is not its price."""
		plan = self.get_plan()
		return flt(plan["monthly_rate"]) if plan else 0.0

	def get_cost(self, until=None) -> dict:
		"""The trial plan's monthly rate for the days the trial ran. The trial starts when Central records the site."""
		plan = self.get_rated_plan(self.get_server_plan())
		if not plan:
			return {}

		days = (
			get_datetime(until or now_datetime()) - get_datetime(self.site.creation)
		).total_seconds() / 86400
		return {
			"trial_cost": flt(plan["monthly_rate"]) * max(days, 0) / 30,
			"trial_currency": plan["currency"],
		}

	def notify(self, event_type: str, notice: str) -> None:
		"""Send each email once. Trial Last Notice records the last one."""
		if self.site.trial_last_notice == notice:
			return

		event = {
			"team": self.site.team,
			"event_type": event_type,
			"context": self.get_notice_context(),
			"reference_doctype": "Site",
			"reference_name": self.site.name,
		}
		if self.notices is None:
			queue_event(**event)
		else:
			self.notices.append(event)
		self.site.db_set("trial_last_notice", notice)

	def get_notice_context(self) -> dict:
		deletes_on = self.site.trial_deletes_on
		backup_deletes_on = self.site.trial_backup_deletes_on
		return {
			"address": self.address,
			"product": get_product_branding(self.site.product)["product_title"],
			"ends_on": formatdate(self.site.trial_ends_on, NOTICE_DATE_FORMAT),
			"deletes_on": formatdate(deletes_on, NOTICE_DATE_FORMAT) if deletes_on else "",
			"days_left": date_diff(self.site.trial_ends_on, nowdate()),
			"product_key": self.site.product,
			"backup_deletes_on": formatdate(backup_deletes_on, NOTICE_DATE_FORMAT)
			if backup_deletes_on and getdate(backup_deletes_on) > getdate(nowdate())
			else "",
		}

	def queue_server_action(self, action: str) -> None:
		"""Run a start or terminate on the trial's server through the normal action, as the system."""
		server = frappe.get_doc("Virtual Machine", self.site.server)
		server.queue_action(action, requested_by="Administrator")

	def is_backup_due(self) -> bool:
		"""The daily job keeps the backup of a closed trial that has none, unless an operator paused backups."""
		if self.settings.backups_paused or TrialBackup(self).is_kept:
			return False

		# A trial that ended before Central kept backups gets none, so their servers do not all wake at once.
		return getdate(self.site.trial_ends_on) >= getdate("2026-12-13")

	def enqueue_job(self, job, prefix: str, queue: str = "long", timeout: int | None = None) -> None:
		frappe.enqueue(
			job,
			site=self.site.name,
			queue=queue,
			timeout=timeout,
			enqueue_after_commit=True,
			job_id=f"{prefix}:{self.site.name}",
			deduplicate=True,
		)

	def queue_conversion(self) -> None:
		self.enqueue_job(
			finish_conversion, "trial-convert", queue="short", timeout=CONVERSION_JOB_TIMEOUT_SECONDS
		)

	def record_error(
		self, reason: str, title: str = "Trial step failed", keep_existing: bool = False
	) -> None:
		"""Leave the reason on the Site, where the operator looks, and the traceback in an Error Log.
		With `keep_existing`, a reason already on the Site stays."""
		frappe.log_error(title=title, reference_doctype="Site", reference_name=self.site.name)
		if keep_existing and self.site.trial_error:
			return
		frappe.db.set_value("Site", self.site.name, "trial_error", reason)


def finish_conversion(site: str) -> None:
	"""Background job: see `Trial.finish_conversion`."""
	Trial.load(site).finish_conversion()


def get_encryption_keys(site_config: dict) -> dict:
	"""The keys of a site config that a restore needs to read the site's encrypted passwords and
	to open an encrypted backup. The database credentials stay out."""
	return {key: site_config[key] for key in ENCRYPTION_CONFIG_KEYS if site_config.get(key)}


def close_site(site: str) -> None:
	"""Background job: see `Trial.close_site`."""
	Trial.load(site).close_site()


def open_extended_site(site: str) -> None:
	"""Background job: see `Trial.open_extended_site`."""
	Trial.load(site).open_extended_site()


def take_backup(site: str) -> None:
	"""Background job: see `Trial.take_backup`. A failure is logged on the Site, and the console
	tells the customer."""
	trial = Trial.load(site)
	try:
		trial.take_backup()
	# This worker boundary keeps the reason where the operator looks, and tells the console.
	except Exception:
		trial.site.log_error(title="Trial backup failed")
		frappe.cache.set_value(trial.backup_task_key, BACKUP_FAILED, expires_in_sec=BACKUP_TASK_SECONDS)


def run_trials() -> None:
	"""Daily job: run each open trial's step, and finish a conversion that failed, whose site is
	still closed, or whose server still runs its trial plan."""
	today = getdate(nowdate())
	open_trials = frappe.get_all(
		"Site", filters={"trial_state": ["in", OPEN_STATES]}, pluck="name", order_by="creation asc"
	)
	failed_conversions = frappe.get_all(
		"Site",
		filters={"trial_state": "Converted"},
		or_filters={"trial_error": ["is", "set"], "trial_site_closed": 1},
		pluck="name",
	)
	run_for_each_trial(
		dict.fromkeys(open_trials + failed_conversions + get_unmoved_conversions()),
		lambda trial: trial.advance(today),
		_("The daily trial job failed. It retries tomorrow."),
	)


def send_trial_emails() -> None:
	"""Daily job at 14:00, and again at 15:00 for a failure: send each open trial the email due today."""
	today = getdate(nowdate())
	open_trials = frappe.get_all(
		"Site", filters={"trial_state": ["in", OPEN_STATES]}, pluck="name", order_by="creation asc"
	)
	run_for_each_trial(
		open_trials,
		lambda trial: trial.send_due_email(today),
		_("The trial email job failed. It retries at 15:00, then at 14:00 the next day."),
		# A failed email must not hide the reason the midnight step left on the Site.
		keep_existing_error=True,
	)


def run_for_each_trial(
	names: Iterable[str], step: Callable[[Trial], None], failure: str, keep_existing_error: bool = False
) -> None:
	"""Run `step` on each trial under its lock, and send the emails it records in batches. A failure
	leaves `failure` on that Site and the rest go on."""
	notices = []
	for name in names:
		site_notices = []
		try:
			step(Trial.load(name, for_update=True, notices=site_notices))
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep each site's step if a later one fails
			notices.extend(site_notices)
		except Exception:
			frappe.db.rollback()
			Trial.load(name).record_error(failure, keep_existing=keep_existing_error)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- leave the reason where the operator looks

		# Queue each full batch now, so a job that stops early loses no email it recorded as sent.
		if len(notices) >= NOTICE_BATCH_SIZE:
			frappe.enqueue(send_notices, notices=notices)
			notices = []

	if notices:
		frappe.enqueue(send_notices, notices=notices)


def send_notices(notices: list[dict]) -> None:
	"""Background job: send a batch of the daily job's trial emails. A failed email does not stop the rest."""
	for event in notices:
		try:
			dispatch(**event, send_now=True)
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep each sent email if a later one fails
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title="Trial email failed", reference_doctype="Site", reference_name=event["reference_name"]
			)


def convert_team(team: str) -> None:
	"""Turn the team's trials that wait for payment into paid sites, oldest first. An ended trial
	converts only when the customer chose a plan for it after it ended."""
	for name in frappe.get_all(
		"Site",
		filters={"team": team, "trial_state": ["in", OPEN_STATES]},
		pluck="name",
		order_by="creation asc",
	):
		Trial.load(name, for_update=True).convert_if_paid()


def get_unmoved_conversions() -> list[str]:
	"""Converted sites whose live server still runs a trial plan, because its move to the paid plan failed."""
	from central.billing.catalog.trials import trial_plan_names

	trial_plans = trial_plan_names()
	if not trial_plans:
		return []

	site = frappe.qb.DocType("Site")
	machine = frappe.qb.DocType("Virtual Machine")
	return (
		frappe.qb.from_(site)
		.join(machine)
		.on(machine.name == site.server)
		.select(site.name)
		.where(
			(site.trial_state == "Converted")
			& machine.plan.isin(list(trial_plans))
			& (machine.status != "Terminated")
		)
	).run(pluck=True)


def get_trial_status(server: str, site: str | None = None) -> dict | None:
	"""The open trial of the site on `server`, for the in-app billing panel, or None. A server
	with several sites must name one."""
	filters = {"server": server, "name": site} if site else {"server": server}
	sites = frappe.get_all("Site", filters=filters, pluck="name")
	if len(sites) > 1:
		frappe.throw(_("This server has several sites. Name the site whose trial to show."))
	if not sites:
		return None

	trial = Trial.load(sites[0])
	return trial.get_status() if trial.is_open else None


def get_trial_plan_floor(server: str) -> dict[str, float] | None:
	"""The composition of the plan a trial server started on. Its plan menus offer nothing
	smaller, because the product site needs at least that much. None for other servers."""
	from central.billing.catalog.composition import composition_quantities

	if not frappe.db.exists("Site", {"server": server, "trial_state": ["is", "set"]}):
		return None

	payload = frappe.db.get_value(
		"Resource Action", {"server": server, "action": "create"}, "request_payload"
	)
	plan = (frappe.parse_json(payload or "{}") or {}).get("plan")
	if not plan:
		return None

	includes = frappe.get_all(
		"Plan Includes", filters={"parenttype": "Plan", "parent": plan}, fields=["resource_type", "quantity"]
	)
	return composition_quantities(includes)


def get_product_branding(product: str | None) -> dict:
	"""The Product's title and logo as the customer sees them. A plain trial is Frappe Cloud's."""
	branding = frappe.db.get_value("Product", product, ["title", "logo"], as_dict=True) if product else None
	branding = branding or frappe._dict()
	return {"product_title": branding.title or "Frappe Cloud", "product_logo": branding.logo}


def get_server_trial_state(server: str) -> str | None:
	"""The trial state of the server's site. Before Central records the site, a free trial's
	creation request makes it Pending. None for a server with no trial."""
	state = frappe.db.get_value("Site", {"server": server, "trial_state": ["is", "set"]}, "trial_state")
	if state:
		return state

	is_free_trial = frappe.db.get_value(
		"Resource Action", {"server": server, "action": "create"}, "is_free_trial"
	)
	return "Pending" if is_free_trial else None


def is_billing_deferred(server: str) -> bool:
	"""Whether the server has no subscription yet: it runs a free trial site, or a converted
	trial that still runs its trial plan, which is never billed."""
	state = get_server_trial_state(server)
	if state == "Converted":
		return is_trial_plan(frappe.db.get_value("Virtual Machine", server, "plan"))
	return state in (*OPEN_STATES, "Deleted", "Pending")


def is_conversion_starting(server: str) -> bool:
	"""Whether the server's trial converted but its server has no subscription yet, because the
	conversion job is still starting it."""
	team = frappe.db.get_value("Site", {"server": server, "trial_state": "Converted"}, "team")
	return bool(team) and not frappe.db.exists("Subscription", {"server_id": server, "team": team})


def get_starting_rate(team: str) -> float:
	"""The monthly rate of the team's converted trials whose live servers have no subscription yet."""
	site = frappe.qb.DocType("Site")
	machine = frappe.qb.DocType("Virtual Machine")
	subscription = frappe.qb.DocType("Subscription")
	names = (
		frappe.qb.from_(site)
		.join(machine)
		.on(machine.name == site.server)
		.left_join(subscription)
		.on((subscription.server_id == site.server) & (subscription.team == site.team))
		.select(site.name)
		.where(
			(site.team == team)
			& (site.trial_state == "Converted")
			& (machine.status != "Terminated")
			& subscription.name.isnull()
		)
	).run(pluck=True)
	# The trial limit keeps this to one site or two, so pricing each one reads little.
	return sum(Trial.load(name).get_monthly_rate() for name in names)
