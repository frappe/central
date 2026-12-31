import hmac
from hashlib import sha256
from typing import TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

import frappe
import requests
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, get_user_display_id

from central.infrastructure.doctype.blocked_domain.blocked_domain import BlockedDomain, normalize_domain
from central.signups.funnel import capture_trial_event

if TYPE_CHECKING:
	from central.infrastructure.doctype.resource_action.resource_action import ResourceAction

IMAGE_SITE_NAME = "site.local"
# Central sends a refused or failed rename again for this long after the claim, then hands it to an operator.
RENAME_RETRY_MINUTES = 60
FAILED_RENAME_STATUSES = ("failed", "killed")
# A scheduled job leaves a rename alone for this long after its last try.
RENAME_RETRY_DELAY_SECONDS = 30
# 401: Pilot does not trust Central yet. 409: another task, such as the hourly backup, holds the site.
# 422: Pilot's domain provider could not reach Central yet. Every 5xx is retried too.
RETRYABLE_RENAME_STATUS_CODES = (401, 409, 422)
PILOT_REPLY_LIMIT = 2000


class Site(Document):
	"""The one site that a Pilot image carries, on the machine that runs it.
	Its address is its name and its state is the machine's, so neither is copied here."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		claimed_at: DF.Datetime | None
		conversion_plan: DF.Link | None
		crm_diagnostic: DF.Code | None
		crm_lead: DF.Data | None
		crm_paid_update: DF.Data | None
		product: DF.Link | None
		ready_at: DF.Datetime | None
		rename_completed_at: DF.Datetime | None
		rename_diagnostic: DF.Code | None
		rename_error: DF.SmallText | None
		rename_status: DF.Literal["", "queued", "refused", "running", "success", "failed", "killed"]
		rename_task: DF.Data | None
		renamed_at: DF.Datetime | None
		server: DF.Link
		site_name: DF.Data
		subdomain: DF.Data | None
		team: DF.Link
		trial_backup_deletes_on: DF.Date | None
		trial_backup_taken_on: DF.Datetime | None
		trial_cost: DF.Currency
		trial_currency: DF.Link | None
		trial_deletes_on: DF.Date | None
		trial_ends_on: DF.Date | None
		trial_error: DF.SmallText | None
		trial_last_notice: DF.Data | None
		trial_site_closed: DF.Check
		trial_state: DF.Literal["", "Active", "Ended", "Converted", "Deleted"]
	# end: auto-generated types

	@property
	def rename_target(self) -> str:
		"""The hostname the customer chose, which the bench is renamed onto. Nothing is sent to it
		before the rename lands."""
		_, zone = self.name.split(".", 1)
		return f"{self.subdomain}.{zone}"

	@property
	def url(self) -> str:
		"""The automatic address used for readiness probes and the initial signup handoff."""
		return f"https://{self.name}"

	@property
	def primary_url(self) -> str:
		"""The address the console shows: the customer's subdomain once the rename has landed."""
		return Site.get_primary_url(self.name, self.subdomain, self.renamed_at)

	@property
	def routed_url(self) -> str:
		"""The customer's chosen name once its Site Domain is active, else the primary address. The
		image serves every name in its zone, so the chosen name answers before the rename lands."""
		if self.subdomain and frappe.db.get_value("Site Domain", self.rename_target, "status") == "Active":
			return f"https://{self.rename_target}"
		return self.primary_url

	@staticmethod
	def get_primary_url(name: str, subdomain: str | None, renamed_at: str | None) -> str:
		if not subdomain or not renamed_at:
			return f"https://{name}"
		_, zone = name.split(".", 1)
		return f"https://{subdomain}.{zone}"

	@property
	def status(self) -> str | None:
		"""A site has no lifecycle of its own, so its machine's state is its state."""
		return frappe.db.get_value("Virtual Machine", self.server, "status")

	def require_live(self) -> None:
		if self.status == "Terminated":
			frappe.throw(_("This site is terminated."))

	@classmethod
	def create_once_addressable(cls, server: str) -> None:
		"""Record the site of a machine that has a routable address. It runs on every report and
		writes once; a machine with a site, without Pilot, without an address, or whose image has no
		site is left alone."""
		if frappe.db.exists("Site", {"server": server}):
			return

		machine = frappe.db.get_value(
			"Virtual Machine", server, ["team", "region", "ipv6_address", "has_site"], as_dict=True
		)
		if not machine or not machine.has_site or not machine.ipv6_address:
			return
		if not frappe.db.exists("Pilot Credential", {"server": server, "status": "Active"}):
			return

		host = frappe.get_cached_doc("Region", machine.region).get_vm_site_host(machine.ipv6_address)
		if not host:
			return

		# An imported machine has no create request, so no name or product either.
		action_name = frappe.db.get_value("Resource Action", {"server": server, "action": "create"})
		action = frappe.get_doc("Resource Action", action_name) if action_name else None
		intent = action.get_site_creation() if action else None
		product = intent.product if intent else None
		# The verified region authorizes this record, the same way it authorizes the machine's.
		site = frappe.get_doc(
			{
				"doctype": "Site",
				"site_name": host,
				"subdomain": action.subdomain if action else None,
				"team": machine.team,
				# A product deleted since the request must not stop the site's record.
				"product": product if product and frappe.db.exists("Product", product) else None,
				"server": server,
			}
		)
		# The verified regional server report owns creation of this system mirror.
		site.insert(ignore_permissions=True)

	def before_insert(self) -> None:
		from central.signups.trial import Trial

		Trial(self).start()

	def validate(self) -> None:
		if self.has_value_changed("site_name"):
			BlockedDomain.validate_assignment(self.site_name)
		if self.subdomain and (self.has_value_changed("subdomain") or self.has_value_changed("site_name")):
			self.subdomain = normalize_domain(self.subdomain)
			BlockedDomain.validate_assignment(self.rename_target)

	def before_rename(self, old_name: str, new_name: str, merge: bool = False) -> None:
		BlockedDomain.validate_assignment(new_name)

	def after_insert(self) -> None:
		from central.signups.trial import Trial

		Trial(self).convert_if_paid()
		if self.subdomain:
			frappe.enqueue_doc(
				self.doctype, self.name, "route_subdomain", queue="short", enqueue_after_commit=True
			)

	def route_subdomain(self) -> None:
		"""Route the chosen name to the server now, so the first sign-in can use it before the
		rename lands. A job keeps a refused route from stopping the Site record."""
		if frappe.db.exists("Site Domain", self.rename_target):
			return

		route = frappe.get_doc(
			{
				"doctype": "Site Domain",
				"domain": self.rename_target,
				"team": self.team,
				"server": self.server,
				"site": self.name,
				"region": frappe.db.get_value("Virtual Machine", self.server, "region"),
			}
		)
		# The system routes the name the customer chose at signup; no user acts here.
		route.insert(ignore_permissions=True)

	def mark_claimed(self) -> None:
		"""Record the first successful login handoff and schedule the optional rename."""
		if not self.claimed_at:
			self.db_set("claimed_at", frappe.utils.now_datetime())
			# db_set writes no Version, and the activity feed reads Versions.
			self.save_version()
			capture_trial_event(
				"trial_claimed", self.team, self.product, user=frappe.session.user, site=self.name
			)

		self.enqueue_subdomain_rename()

	def record_ready(self) -> None:
		"""Record and announce the first successful probe of the site's public address. The locking
		read keeps the scheduled probe and a console request from both announcing it."""
		if frappe.db.get_value("Site", self.name, "ready_at", for_update=True):
			return

		self.db_set("ready_at", frappe.utils.now_datetime())
		self.capture_ready()
		from central.notification.engine import queue_event

		product = frappe.db.get_value("Product", self.product, "title") if self.product else None
		queue_event(
			self.team,
			"site_ready",
			context={"product": product} if product else None,
			reference_doctype=self.doctype,
			reference_name=self.name,
		)

	def capture_ready(self) -> None:
		"""Send the ready trial to the signup funnel, with how long the customer waited."""
		requested_at = frappe.db.get_value(
			"Resource Action", {"server": self.server, "action": "create"}, "creation"
		)
		capture_trial_event(
			"trial_ready",
			self.team,
			self.product,
			site=self.name,
			seconds_to_ready=(self.ready_at - requested_at).total_seconds() if requested_at else None,
		)

	def enqueue_subdomain_rename(self) -> None:
		"""Schedule the rename without keeping the login response waiting on Pilot."""
		if not self.subdomain or self.rename_task:
			return

		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"apply_subdomain",
			queue="short",
			enqueue_after_commit=True,
			job_id=f"site-rename:{self.name}",
			deduplicate=True,
		)

	def apply_subdomain(self) -> None:
		"""Submit the site rename without waiting for Pilot to finish it."""
		if not self.subdomain or self.rename_task:
			return
		if frappe.db.get_value("Virtual Machine", self.server, "status") == "Terminated":
			return

		try:
			BlockedDomain.validate_assignment(self.rename_target)
		except frappe.ValidationError as exception:
			self.record_rename_failure(str(exception), frappe.get_traceback(with_context=False))
			return

		try:
			task = self.submit_rename()
		# This worker boundary records every failure so an operator can retry it safely.
		except Exception as exception:
			self.record_rename_exception(exception)
			return

		task_id = task.get("task_id") if isinstance(task, dict) else None
		if not task_id:
			self.record_rename_failure(
				_("Pilot did not return a task for the site rename. Retry it from this Site."),
				frappe.as_json(task),
			)
			return

		self.db_set(
			{
				"rename_task": task_id,
				"rename_status": "queued",
				"rename_completed_at": None,
				"rename_error": None,
				"rename_diagnostic": None,
			}
		)

	def submit_rename(self) -> dict:
		"""Pilot's task for the rename. Pilot can accept a rename and still fail to answer, so a retry
		looks for that task first."""
		from central.integrations.pilot import find_rename_task, rename_site

		if self.rename_status == "refused":
			if task := find_rename_task(self.server, self.rename_target):
				return task
		return rename_site(self.server, IMAGE_SITE_NAME, self.rename_target, make_primary=True)

	def record_rename_status(self) -> None:
		"""Record Pilot's rename outcome without waiting in the signup request."""
		from central.integrations.pilot import get_task

		if not self.rename_task or self.rename_status not in {"queued", "running"}:
			return
		task_id = self.rename_task
		task = get_task(self.server, task_id)

		updates = {"rename_status": task["status"]}
		if task["status"] == "success":
			updates.update(
				rename_completed_at=frappe.utils.now_datetime(), rename_error=None, rename_diagnostic=None
			)
		elif task["status"] in {"failed", "killed"}:
			updates.update(self.get_task_failure_values(frappe.as_json(task.get("failure"))))
		frappe.db.set_value(
			"Site",
			{"name": self.name, "rename_task": task_id, "rename_status": ["in", ["queued", "running"]]},
			updates,
		)

	def get_task_failure_values(self, diagnostic: str) -> dict:
		"""The Site values for a failed or killed Pilot task. Inside the retry window the rename goes
		back to `refused` without its task, because Pilot resumes the same rename when it is sent
		again. After the window it goes to an operator."""
		if self.is_rename_retry_window_open:
			return {"rename_task": None, **self.get_rename_refusal_values(diagnostic)}

		self.log_error(title="Pilot site rename failed", message=diagnostic)
		return {
			"rename_error": _("Pilot did not complete the site rename. Inspect the task in Pilot."),
			"rename_diagnostic": diagnostic,
		}

	def record_rename_exception(self, exception: Exception) -> None:
		"""Keep a retryable error for the next retry, and hand any other error to an operator."""
		diagnostic = get_pilot_failure_diagnostic(exception)
		if is_rename_retryable(exception):
			self.record_rename_refusal(diagnostic)
			return
		self.record_rename_failure(
			_("Pilot did not accept the site rename. Retry it from this Site."), diagnostic
		)

	def record_rename_failure(self, reason: str, diagnostic: str) -> None:
		"""Keep a safe reason and the operator diagnostic on the Site, and end the retries."""
		self.log_error(title="Pilot site rename failed", message=diagnostic)
		self.db_set(
			{
				"rename_status": "",
				"rename_error": reason,
				"rename_diagnostic": f"Pilot site rename failed\n\n{diagnostic}",
			}
		)

	def record_rename_refusal(self, diagnostic: str) -> None:
		"""Keep a retryable refusal for `retry_refused_renames`. It writes no Error Log, because a
		retry usually succeeds once Pilot has finished starting."""
		self.db_set(self.get_rename_refusal_values(diagnostic))

	def get_rename_refusal_values(self, diagnostic: str) -> dict:
		return {
			"rename_status": "refused",
			"rename_error": _("Pilot is not ready to rename the site yet. Central retries it."),
			"rename_diagnostic": f"Pilot refused the site rename\n\n{diagnostic}",
		}

	@property
	def is_rename_retry_window_open(self) -> bool:
		"""True while the site was claimed less than `RENAME_RETRY_MINUTES` ago."""
		retry_until = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-RENAME_RETRY_MINUTES)
		return bool(self.claimed_at) and frappe.utils.get_datetime(self.claimed_at) > retry_until

	def stop_rename_retries(self) -> None:
		"""Hand a rename that Pilot kept refusing to an operator."""
		self.log_error(title="Pilot site rename failed", message=self.rename_diagnostic)
		self.db_set(
			{
				"rename_status": "",
				"rename_error": _("Pilot did not accept the site rename. Retry it from this Site."),
			}
		)

	@frappe.whitelist(methods=["POST"])
	def retry_subdomain_rename(self) -> None:
		"""Operator action: send a rename again that Pilot did not accept or did not complete. Pilot
		resumes a rename that stopped part way."""
		self.check_permission("write")
		if self.rename_task and self.rename_status not in FAILED_RENAME_STATUSES:
			frappe.throw(_("Pilot already accepted this site rename."))
		if not self.rename_error:
			frappe.throw(_("This site rename has no recorded failure."))

		self.db_set(
			{"rename_task": None, "rename_status": "", "rename_error": None, "rename_diagnostic": None}
		)
		self.enqueue_subdomain_rename()

	@frappe.whitelist(methods=["POST"])
	def extend_trial(self, days: int) -> None:
		"""Operator action: give the trial more days, and start an ended trial again."""
		from central.signups.trial import Trial

		frappe.only_for("System Manager")
		Trial(self).extend(days)
		self.add_comment("Info", _("{0} extended the trial by {1} days.").format(get_user_display_id(), days))

	@frappe.whitelist(methods=["POST"])
	def end_trial_now(self) -> None:
		"""Operator action: end an active trial today. Its server stops."""
		from central.signups.trial import Trial

		frappe.only_for("System Manager")
		Trial(self).end(frappe.utils.getdate())
		self.add_comment("Info", _("{0} ended the trial.").format(get_user_display_id()))

	@frappe.whitelist(methods=["POST"])
	def convert_trial(self) -> None:
		"""Operator action: convert an open trial without a payment method. The plan must still
		fit the team's spending limit."""
		from central.signups.trial import Trial

		frappe.only_for("System Manager")
		trial = Trial(self)
		if not trial.is_open:
			frappe.throw(_("This site has no open trial."))
		if not trial.convert_within_limit():
			frappe.throw(self.trial_error)
		self.add_comment("Info", _("{0} converted the trial.").format(get_user_display_id()))

	@frappe.whitelist(methods=["POST"])
	def retry_trial_step(self) -> None:
		"""Operator action: run today's trial step and, after 14:00, today's trial email again."""
		from central.signups.trial import Trial

		frappe.only_for("System Manager")
		self.db_set("trial_error", None)
		Trial(self).retry_step()

	@frappe.whitelist(methods=["POST"])
	def keep_trial_backup(self) -> None:
		"""Operator action: queue the job that keeps the trial's backup now. The job waits for a sleeping
		server to wake, which takes longer than a request may."""
		from central.signups.backup import keep_backup
		from central.signups.trial import Trial

		frappe.only_for("System Manager")
		trial = Trial(self)
		if trial.state != "Ended" or not self.trial_site_closed:
			frappe.throw(_("Only a closed trial's backup can be kept."))
		trial.enqueue_job(keep_backup, "trial-keep-backup")
		self.add_comment("Info", _("{0} asked to keep the trial backup.").format(get_user_display_id()))

	@frappe.whitelist(methods=["POST"])
	def keep_trial_backup_longer(self, days: int) -> None:
		"""Operator action: keep a deleted trial's backup and address more days."""
		from central.signups.backup import TrialBackup
		from central.signups.trial import Trial

		frappe.only_for("System Manager")
		TrialBackup(Trial(self)).keep_longer(cint(days))
		self.add_comment(
			"Info", _("{0} kept the trial backup {1} more days.").format(get_user_display_id(), days)
		)

	@frappe.whitelist(methods=["POST"])
	def delete_trial_backup(self) -> None:
		"""Operator action: delete a deleted trial's backup now and free its address."""
		from central.signups.backup import TrialBackup
		from central.signups.trial import Trial

		frappe.only_for("System Manager")
		TrialBackup(Trial(self)).delete_now()
		self.add_comment("Info", _("{0} deleted the trial backup.").format(get_user_display_id()))

	@frappe.whitelist(methods=["POST"])
	def open_as_administrator(self) -> str | None:
		"""Operator action: a one-click login to this site, recorded on the site and its server."""
		from central.integrations.pilot import PilotLoginPending

		frappe.only_for("System Manager")
		try:
			url = self.get_login_url(frappe.session.user)
		except PilotLoginPending:
			frappe.throw(_("Pilot could not create a login yet. Try again in a minute."))
		note = _("{0} opened site {1} as Administrator.").format(get_user_display_id(), self.name)
		self.add_comment("Info", note)
		frappe.get_doc("Virtual Machine", self.server).add_comment("Info", note)
		return url

	@frappe.whitelist(methods=["POST"])
	def check_readiness(self) -> bool:
		"""Operator action: probe the site's address now, and record readiness when it answers."""
		from central.integrations.pilot import is_site_reachable

		self.check_permission("write")
		is_ready = is_site_reachable(self.url)
		if is_ready:
			self.record_ready()

		return is_ready

	def get_login_url(
		self,
		user: str | None = None,
		product: str | None = None,
		return_to: str | None = None,
		support_access: str | None = None,
	) -> str | None:
		"""A one-click session for `user`, or for Administrator, on the site's public address.
		An Administrator session is recorded in the team's activity, with the `support_access` that allows it.
		Use the customer hostname once it answers, and the automatic address until then.
		It lands on the page of `product`, or of the site's own product. With `return_to`, it
		lands on the product's connector route, which sends the user back to `return_to`."""
		from central.api.email_oauth import add_query_params
		from central.integrations.pilot import fetch_site_login_url, is_site_reachable

		login_user, full_name = self.get_login_user(user)
		path = self.get_connector_route(product, return_to) if return_to else self.get_landing_route(product)
		# The image serves every name in its zone, so the chosen name answers once its route does.
		is_chosen_name_ready = bool(self.subdomain) and is_site_reachable(f"https://{self.rename_target}")
		if is_chosen_name_ready and not self.renamed_at:
			self.db_set("renamed_at", frappe.utils.now_datetime())
		host = self.rename_target if is_chosen_name_ready else self.name
		return_to = sign_connector_return(return_to, host) if return_to else None
		if return_to and not login_user:
			# A connector acts as the user who signs in, so it never gets an Administrator session.
			return return_to

		gateway, audience = self.get_pilot_access()
		if not gateway or not audience:
			return None

		for pilot_name in self.get_pilot_site_names():
			if minted := fetch_site_login_url(gateway, audience, pilot_name, login_user, full_name):
				if not login_user:
					self.record_administrator_sign_in(support_access)
				url = on_host(minted, host, path)
				return add_query_params(url, return_to=return_to) if return_to else url

		return None

	def record_administrator_sign_in(self, support_access: str | None) -> None:
		from central.central.doctype.activity_event.activity_event import ActivityEvent
		from central.central.doctype.activity_event.tracked import SITE_SIGN_IN
		from central.iam import is_active_team_member

		is_support = support_access or not is_active_team_member(frappe.session.user, self.team)
		ActivityEvent.record_sign_in(
			self,
			"site.support_signed_in" if is_support else "site.signed_in",
			SITE_SIGN_IN,
			reference=("Support Access", support_access) if support_access else None,
		)

	def get_landing_route(self, product: str | None = None) -> str | None:
		"""The product's page, where the app runs its own setup, instead of Desk."""
		product = product or self.product
		return frappe.db.get_value("Product", product, "landing_route") if product else None

	def get_connector_route(self, product: str | None, return_to: str) -> str:
		"""The product's page that sends a connector sign in back to `return_to`. A host the
		product does not list is refused, so the login cannot carry a session elsewhere."""
		product = product or self.product
		signup_product = frappe.get_cached_doc("Product", product) if product else None
		if not signup_product or not signup_product.is_connector_return(return_to):
			frappe.throw(_("This app cannot sign in to your site."), frappe.ValidationError)

		return signup_product.connector_route

	def get_pilot_site_names(self) -> list[str]:
		"""The names to try in order. After a completed rename the new name comes first, because Pilot
		refuses a login token for the old one."""
		if not self.subdomain or not self.rename_task:
			return [IMAGE_SITE_NAME]
		if self.rename_status == "success":
			return [self.rename_target, IMAGE_SITE_NAME]
		return [IMAGE_SITE_NAME, self.rename_target]

	def get_login_user(self, user: str | None) -> tuple[str | None, str | None]:
		"""Who `user` signs in as: themselves on a trial site of their team, otherwise
		Administrator, shown as (None, None).

		1. Only a trial site is for its owner. Others, such as a bought server's, keep Administrator.
		2. An operator outside the team never gets a user on a customer's site."""
		from central.iam import get_user_team_names

		if not user or not self.is_trial() or self.team not in get_user_team_names(user):
			return None, None

		return get_user_display_id(user), frappe.db.get_value("User", user, "full_name")

	def is_trial(self) -> bool:
		request = self.get_creation_request()
		return bool(request and request.get_site_creation())

	def get_creation_request(self) -> ResourceAction | None:
		name = frappe.db.get_value("Resource Action", {"server": self.server, "action": "create"})
		return frappe.get_doc("Resource Action", name) if name else None

	def get_pilot_access(self) -> tuple[str | None, str | None]:
		"""The machine's gateway and the audience its Pilot verifies tokens against.

		Nothing here waits for the machine's mirrored status: the site probe that gates
		every caller of this method already proved the machine answers."""
		gateway = frappe.db.get_value(
			"Virtual Machine", {"name": self.server, "team": self.team}, "gateway_url"
		)
		audience = frappe.db.get_value(
			"Pilot Credential", {"server": self.server, "team": self.team, "status": "Active"}, "audience_id"
		)

		return (gateway.rstrip("/") if gateway else None), audience


def record_ready_sites() -> None:
	"""Scheduled job: probe each running trial site that has not answered yet, so readiness and
	its email do not wait for the customer to come back. A sleeping server is not Running, so the
	probe does not wake it. Other sites record readiness when someone opens them."""
	from central.integrations.pilot import is_site_reachable

	for name in frappe.get_all(
		"Site",
		filters={"trial_state": "Active", "ready_at": ["is", "not set"], "server.status": "Running"},
		pluck="name",
	):
		site = frappe.get_doc("Site", name)
		if is_site_reachable(site.url):
			site.record_ready()
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep each site's readiness if a later probe fails


def poll_site_renames() -> None:
	"""Record pending rename outcomes without one failed check stopping the rest. A Pilot that is
	not ready writes no Error Log while the retry window is open, because the next check is a minute away."""
	for name in frappe.get_all(
		"Site",
		filters={"rename_status": ["in", ["queued", "running"]], "server.status": "Running"},
		pluck="name",
	):
		site = frappe.get_doc("Site", name)
		try:
			site.record_rename_status()
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- preserve each observed outcome
		except Exception as exception:
			frappe.db.rollback()
			if is_rename_retryable(exception) and site.is_rename_retry_window_open:
				continue
			frappe.log_error(
				title="Could not read Pilot rename task", reference_doctype="Site", reference_name=name
			)


def retry_refused_renames() -> None:
	"""Scheduled job: send each refused rename again, `RENAME_RETRY_DELAY_SECONDS` after the last try. A
	site claimed more than `RENAME_RETRY_MINUTES` ago stops retrying and goes to an operator. A
	deleted or stopped server is left alone."""
	last_try_before = frappe.utils.add_to_date(
		frappe.utils.now_datetime(), seconds=-RENAME_RETRY_DELAY_SECONDS
	)

	for name in frappe.get_all(
		"Site",
		filters={
			"rename_status": "refused",
			"modified": ["<", last_try_before],
			"server.status": "Running",
		},
		pluck="name",
	):
		site = frappe.get_doc("Site", name)
		if site.is_rename_retry_window_open:
			site.enqueue_subdomain_rename()
		else:
			site.stop_rename_retries()


def is_rename_retryable(exception: Exception) -> bool:
	"""Whether the same request can succeed once Pilot is ready and free. No answer counts too: a
	retry first looks for the task that Pilot may have accepted."""
	if isinstance(exception, requests.ConnectionError | requests.Timeout):
		return True
	if not isinstance(exception, requests.HTTPError) or exception.response is None:
		return False

	# Another site or domain on the server has the name, so a retry cannot succeed.
	if "site_name_conflict" in exception.response.text:
		return False

	status_code = exception.response.status_code
	return status_code in RETRYABLE_RENAME_STATUS_CODES or status_code >= 500


def get_pilot_failure_diagnostic(exception: Exception) -> str:
	"""The traceback, and Pilot's reply when it sent one. The reply says why Pilot refused."""
	diagnostic = frappe.get_traceback(with_context=False)
	response = exception.response if isinstance(exception, requests.HTTPError) else None
	if response is not None and response.text:
		diagnostic += f"\nPilot replied:\n{response.text[:PILOT_REPLY_LIMIT]}"

	return diagnostic


def on_host(url: str, host: str, path: str | None = None) -> str:
	"""The same request on another host, and on `path` when given. The scheme is always
	https, because the public name exists only behind the regional proxy, which terminates
	TLS. Frappe reads the session from the query on any path."""
	minted = urlsplit(url)
	return urlunsplit(("https", host, path or minted.path, minted.query, minted.fragment))


def get_server_hostnames(team: str, server: str | None) -> list[str]:
	"""Every hostname the team's sites on `server` answer on: each site's own address and its
	routed domains. The console's `server_hostnames` also lists routes that are not active."""
	if not server:
		return []

	filters = {"team": team, "server": server}
	sites = frappe.get_all("Site", filters=filters, pluck="name")
	domains = frappe.get_all("Site Domain", filters={**filters, "status": "Active"}, pluck="name")

	return sorted({*sites, *domains})


def on_doctype_update():
	# The fleet reads a team's sites, then drops the machine each one already stands for.
	frappe.db.add_index("Site", ["team", "server"])
	frappe.db.add_index("Site", ["product"])
	frappe.db.add_index("Site", ["rename_status", "modified"])
	# The daily trial job reads trials by state and the day they end.
	frappe.db.add_index("Site", ["trial_state", "trial_ends_on"])


def sign_connector_return(return_to: str, host: str) -> str:
	"""`return_to` with the chosen site and, when `connector_secret` is in site config, an HMAC of
	both, so the connector can tell the site came from Frappe Cloud and was not edited on the way."""
	from central.api.email_oauth import add_query_params

	secret = frappe.conf.get("connector_secret")
	message = f"{return_to}\n{host}".encode()
	signature = hmac.new(secret.encode(), message, sha256).hexdigest() if secret else None
	return add_query_params(return_to, site=host, site_signature=signature)
