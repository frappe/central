import functools
import inspect
from collections.abc import Callable
from typing import TYPE_CHECKING, Self

import frappe
from frappe import _
from frappe.utils import cint, get_user_display_id
from pydantic import ValidationError
from redis.exceptions import LockError
from requests import RequestException

from central.deploy.doctype.deploy_app.deploy_app import DeployApp
from central.errors import AtlasConnectionError, PilotStarting
from central.iam import can, is_active_team_member, user_has_operator_bypass
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.infrastructure.doctype.region.region import Region
from central.infrastructure.doctype.resource_action.resource_action import PENDING_STATES, ResourceAction
from central.infrastructure.doctype.user_mail_account.user_mail_account import UserMailAccount
from central.infrastructure.doctype.virtual_machine.backup_key import BackupKey
from central.infrastructure.system_record import SystemRecord
from central.integrations.images import APP_PURPOSE
from central.integrations.object_storage import BucketInteractions
from central.services.doctype.ai_trial_key.ai_trial_key import AITrialKey
from central.services.doctype.team_service.team_service import (
	get_server_bucket_name,
	get_storage_endpoint_url,
)
from central.sso import mint_bench_login
from central.utils.units import gigabytes_to_mebibytes, mebibytes_to_gigabytes, millicores_to_vcpus

if TYPE_CHECKING:
	from central.server_models import FirewallChange


def requires_server_access(method: Callable) -> Callable:
	"""Refuse a server method on an open free trial. A `user` argument names who asks;
	without one, the session user does. Operators keep access."""
	signature = inspect.signature(method)

	@functools.wraps(method)
	def wrapper(self: "VirtualMachine", *args, **kwargs):
		self.require_server_access(signature.bind(self, *args, **kwargs).arguments.get("user"))
		return method(self, *args, **kwargs)

	return wrapper


def requires_live(method: Callable) -> Callable:
	"""Refuse a server method once the server is terminated."""

	@functools.wraps(method)
	def wrapper(self: "VirtualMachine", *args, **kwargs):
		self.require_live()
		return method(self, *args, **kwargs)

	return wrapper


class VirtualMachine(SystemRecord):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from central.infrastructure.doctype.server_firewall_ruleset.server_firewall_ruleset import (
			ServerFirewallRuleset,
		)
		from central.infrastructure.doctype.server_ssh_key.server_ssh_key import ServerSSHKey

		admin_domain_diagnostic: DF.Code | None
		admin_domain_error: DF.SmallText | None
		admin_domain_task: DF.Data | None
		allow_in_app_billing: DF.Check
		application: DF.Data | None
		are_mail_ports_allowed: DF.Check
		atlas_image_id: DF.Data | None
		atlas_host_id: DF.Data | None
		atlas_vm_id: DF.Data | None
		backup_key_error: DF.SmallText | None
		backup_key_state: DF.Literal["", "Replacing", "Replaced"]
		crm_diagnostic: DF.Code | None
		crm_lead: DF.Data | None
		crm_paid_update: DF.Data | None
		disk_gigabytes: DF.Float
		documentation_url: DF.Data | None
		firewall_rules: DF.JSON | None
		firewall_rulesets: DF.Table[ServerFirewallRuleset]
		frappe_version: DF.Data | None
		gateway_url: DF.Data | None
		has_ipv4_internet: DF.Check
		has_wireguard_access: DF.Check
		has_public_ipv6: DF.Check
		has_site: DF.Check
		image_offering: DF.Link | None
		ipv6_address: DF.Data | None
		is_firewall_enabled: DF.Check
		is_termination_protected: DF.Check
		last_reported_at: DF.Datetime | None
		memory_megabytes: DF.Int
		plan: DF.Link | None
		public_ipv4: DF.Data | None
		public_ipv6: DF.Data | None
		region: DF.Link
		resource_id: DF.Data
		skip_automatic_snapshot: DF.Check
		sleep_state: DF.Literal["", "Sleeping", "Deep Sleeping", "Coma"]
		ssh_keys: DF.Table[ServerSSHKey]
		state_observed_at: DF.Datetime | None
		status: DF.Literal[
			"Pending",
			"Provisioning",
			"Deploying",
			"Running",
			"Paused",
			"Stopped",
			"Failed",
			"Terminating",
			"Terminated",
		]
		team: DF.Link
		title: DF.Data | None
		vcpus: DF.Float
	# end: auto-generated types

	@classmethod
	def create_from_action(cls, action, resource_id: str) -> Self:
		"""Create Central's server record from one accepted creation action."""
		if frappe.db.exists("Virtual Machine", resource_id):
			return frappe.get_doc("Virtual Machine", resource_id)

		configuration = action.get_configuration()
		server = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": resource_id,
				"title": action.title,
				"team": action.team,
				"region": action.region,
				"status": "Provisioning",
				"atlas_vm_id": action.remote_vm_id,
				"atlas_image_id": configuration.image_id,
				"image_offering": configuration.offering,
				"plan": configuration.plan,
				"vcpus": millicores_to_vcpus(configuration.cpu_millicores),
				"memory_megabytes": configuration.memory_mib,
				"disk_gigabytes": mebibytes_to_gigabytes(configuration.disk_mib),
				"frappe_version": configuration.image_tags.get("frappe_version"),
				"has_site": configuration.image_tags.get("has_site") == "1",
				"application": configuration.image_tags.get("application")
				if configuration.image_tags.get("purpose") == APP_PURPOSE
				else None,
				"documentation_url": configuration.documentation_url,
				"ssh_keys": [{"team_ssh_key": key} for key in configuration.ssh_key_ids],
				"has_public_ipv6": configuration.has_public_ipv6,
				"is_firewall_enabled": configuration.is_firewall_enabled,
			}
		)

		# The authorized Resource Action permits this system-owned mirror write.
		return server.insert(ignore_permissions=True)

	def get_pending_action(self, action: str | None = None) -> ResourceAction | None:
		"""The oldest unfinished action on this server. With `action`, refuse when a different
		action is the one pending, because two actions must not change the server at once."""
		name = frappe.db.get_value(
			"Resource Action",
			{"resource_id": self.name, "status": ["in", PENDING_STATES]},
			order_by="creation asc",
		)
		if not name:
			return None

		pending = frappe.get_doc("Resource Action", name)
		if action and pending.action != action:
			frappe.throw(_("Another action is still pending for this server."))

		return pending

	def queue_action(self, action: str, *, requested_by: str | None = None, **fields) -> ResourceAction:
		"""The pending `action` on this server, or a new queued one. The caller has authorized it."""
		if pending := self.get_pending_action(action):
			return pending

		document = frappe.get_doc(
			{
				"doctype": "Resource Action",
				"resource_type": "Server",
				"action": action,
				"team": self.team,
				"region": self.region,
				"title": self.title or self.name,
				"server": self.name,
				"remote_vm_id": self.atlas_vm_id,
				"requested_by": requested_by,
				**fields,
			}
		)
		# Customers have read-only access, so the authorized caller inserts for them.
		return document.insert(ignore_permissions=True)

	def settle_pending_action(self, observed_status: str) -> None:
		"""Complete the action waiting on this server when the region reports its goal state. A
		resize stops and starts the server, so any report runs it again to take its next step."""
		pending = self.get_pending_action()
		if not pending:
			return

		if pending.action == "resize":
			pending.enqueue()
			return

		pending.record_observed_status(observed_status)

	def before_validate(self) -> None:
		self.title = (self.title or "").strip() or None

	def validate(self):
		# A discovered server may have no title, but a rename must name it.
		if not self.is_new() and self.has_value_changed("title") and not self.title:
			frappe.throw(_("Enter a server name."))

	def onload(self) -> None:
		self.set_onload("is_access_locked", self.is_access_locked())
		self.set_onload("has_wireguard_gateway", self.has_wireguard_gateway)

	def on_update(self):
		# Every save is a real change, so open consoles reload this team's servers. On insert, the
		# console lists a server the region just accepted, before its first state report.
		self.publish_state_change()
		self.sync_billing()

		previous = self.get_doc_before_save()
		if self.ipv6_address and not (previous and previous.ipv6_address):
			self.route_app_subdomain_once_addressable()

		if not self.has_value_changed("status"):
			return

		if self.status == "Failed":
			self.queue_status_notification("server_failed")
		elif self.status == "Terminated":
			self.release_resources()

	def release_resources(self) -> None:
		"""A terminated server ends its trial, loses its routes and Pilot access, and releases what
		it held: its mailbox, its AI trial key, its backup key, and the push-to-deploy apps it ran."""
		self.close_trial()
		self.enqueue_route_removal()
		self.revoke_pilot_credentials()
		UserMailAccount.queue_removal(server=self.name)
		AITrialKey.queue_revoke(server=self.name)
		BackupKey.queue_replacement(name=self.name)
		DeployApp.disable_for_server(self.name)
		self.queue_status_notification("server_terminated")

	def sync_billing(self) -> None:
		"""Keep the server's subscriptions in step with what it runs and what it holds."""
		if self.has_value_changed("status") or self.has_value_changed("plan"):
			self.sync_subscription_on_status_change()

		if self.has_value_changed("status") or self.has_value_changed("public_ipv4"):
			self.sync_public_ipv4_billing()

	def close_trial(self) -> None:
		"""A terminated server ends its open trial now, so its owner can start a new trial at once."""
		from central.signups.trial import Trial

		if trial := Trial.find_open(self.name):
			trial.delete()

	@property
	def is_sleeping(self) -> bool:
		"""A sleeping server reports Stopped, and the next request through its gateway wakes it."""
		return self.status == "Stopped" and bool(self.sleep_state)

	def is_access_locked(self) -> bool:
		"""Whether the server runs an open free trial. Its owner then gets the site, not the server."""
		from central.signups.access import is_server_locked

		return is_server_locked(self.name)

	def require_server_access(self, user: str | None = None) -> None:
		"""Refuse SSH, the console, Pilot and snapshots on an open free trial. Operators keep access."""
		from central.signups.access import SERVER_ACCESS_LOCKED

		if self.is_access_locked() and not user_has_operator_bypass(user):
			frappe.throw(str(SERVER_ACCESS_LOCKED), frappe.PermissionError)

	def revoke_pilot_credentials(self) -> None:
		"""A terminated server's Pilot must not reach Central again."""
		for name in frappe.get_all(
			"Pilot Credential", filters={"team": self.team, "server": self.name}, pluck="name"
		):
			PilotCredential.revoke_by_id(name)

	@frappe.whitelist(methods=["POST"])
	def open_bench_as_administrator(self, reason: str, notify_team: bool | int = 1) -> str:
		"""Operator action: a one-click Administrator login to this bench, recorded on the server."""
		frappe.only_for("System Manager")
		return self.open_bench_for_support(reason, bool(cint(notify_team)))

	def open_bench(self, reason: str | None = None, notify_team: bool = True) -> str:
		"""A bench login URL for the session user. Anyone outside the team opens it for support."""
		if is_active_team_member(frappe.session.user, self.team):
			return self.get_bench_login_url(frappe.session.user)

		return self.open_bench_for_support(reason, notify_team)

	def open_bench_for_support(self, reason: str | None, notify_team: bool) -> str:
		"""A bench login URL for support, with the reason on the server for staff. The team gets an
		email. Only a System Manager can skip it, for example during an abuse review. The team reads
		its activity and the audit log of Pilot, so only the comment names the person of that login."""
		notify_team = notify_team or not user_has_operator_bypass()
		url = self.get_bench_login_url(frappe.session.user, is_named=notify_team)
		reason = (reason or "").strip()
		if not reason:
			frappe.throw(_("Enter why you are opening this server."))

		if notify_team:
			self.tell_team_support_opened_bench()
			comment = _("{0} opened the bench as Administrator and emailed the team. Reason: {1}")
		else:
			comment = _("{0} opened the bench as Administrator from {2}. Reason: {1}")
		ip_address = getattr(frappe.local, "request_ip", None)
		self.add_comment("Info", comment.format(get_user_display_id(), reason, ip_address))

		return url

	def tell_team_support_opened_bench(self) -> None:
		from central.notification.engine import queue_event

		queue_event(
			self.team,
			"support_opened_server",
			reference_doctype=self.doctype,
			reference_name=self.name,
		)

	@frappe.whitelist(methods=["POST"])
	def retry_admin_domain(self) -> None:
		"""Operator action: ask Pilot for the admin hostname again after it failed."""
		self.check_permission("write")
		if not self.admin_domain_error:
			frappe.throw(_("The admin hostname has no failure to retry."))

		self.claim_admin_hostname()

	@frappe.whitelist(methods=["POST"])
	def revoke_pilot_access(self) -> None:
		"""Operator action: stop this server's Pilot from reaching Central, recorded on the server."""
		frappe.only_for("System Manager")
		self.revoke_pilot_credentials()
		self.add_comment(
			"Info", _("{0} revoked the Pilot credentials of this server.").format(get_user_display_id())
		)

	@frappe.whitelist(methods=["POST"])
	def set_mail_ports(self, is_allowed: bool) -> None:
		"""Operator action: allow or block the mail ports of this server, recorded on the server."""
		from central.integrations.servers import set_mail_ports

		frappe.only_for("System Manager")
		self.require_live()
		is_allowed = frappe.utils.sbool(is_allowed)
		set_mail_ports(self, is_allowed)
		message = _("{0} allowed the mail ports.") if is_allowed else _("{0} blocked the mail ports.")
		self.add_comment("Info", message.format(get_user_display_id()))

	@frappe.whitelist()
	def get_compute_settings(self) -> dict:
		"""Operator action: read the sleep and CPU burst settings from the region, and whether
		the server is small enough for deep sleep and coma."""
		from central.integrations.servers import get_compute_settings, is_offload_allowed

		frappe.only_for("System Manager")
		self.require_live()
		return {
			**get_compute_settings(self).model_dump(),
			"is_offload_allowed": is_offload_allowed(
				self.memory_megabytes, gigabytes_to_mebibytes(self.disk_gigabytes)
			),
		}

	@frappe.whitelist(methods=["POST"])
	def set_compute_settings(self, settings: dict) -> None:
		"""Operator action: change sleep and CPU burst on the region, recorded on the server."""
		from central.integrations.servers import set_compute_settings
		from central.server_models import ComputeSettings

		frappe.only_for("System Manager")
		self.require_live()
		try:
			validated = ComputeSettings.model_validate(settings)
		except ValidationError:
			frappe.throw(_("Enter zero or a positive whole number for each compute setting."))

		if changes := set_compute_settings(self, validated):
			summary = ", ".join("{0} = {1}".format(field, value) for field, value in changes.items())
			self.add_comment(
				"Info", _("{0} changed compute settings: {1}").format(get_user_display_id(), summary)
			)

	@frappe.whitelist(methods=["POST"])
	def apply_plan_cpu_burst(self) -> None:
		"""Operator action: give a server its plan's CPU burst when the server is older than the
		burst. The CPU limit changes, so the region stops and starts the server once."""
		from central.integrations.resource_actions import RESIZE_JOB_TIMEOUT_SECONDS
		from central.integrations.servers import get_compute_settings

		frappe.only_for("System Manager")
		if self.status != "Running":
			frappe.throw(_("Only a running server can get its plan's CPU burst."))
		if not frappe.db.get_value("Plan", self.plan, "burst_vcpus"):
			frappe.throw(_("Plan {0} has no CPU burst.").format(self.plan))
		if get_compute_settings(self).is_burstable:
			frappe.throw(_("This server already bursts its CPU."))

		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"run_plan_cpu_burst",
			queue="long",
			timeout=RESIZE_JOB_TIMEOUT_SECONDS,
			enqueue_after_commit=True,
			job_id=f"plan-cpu-burst:{self.name}",
			deduplicate=True,
		)
		self.add_comment(
			"Info",
			_("{0} queued the plan's CPU burst. The server restarts once.").format(frappe.session.user),
		)

	def run_plan_cpu_burst(self) -> None:
		"""Background job: resize the server to its own shape and plan, which sends the burst."""
		from central.integrations.resource_actions import RESIZE_JOB_TIMEOUT_SECONDS
		from central.integrations.servers import resize_server

		shape = {
			"vcpus": self.vcpus,
			"memory_megabytes": self.memory_megabytes,
			"disk_gigabytes": self.disk_gigabytes,
		}
		# The same lock as a resize or restart, so the two never change one server at once.
		try:
			with frappe.cache.lock(
				f"server-provisioning:{self.name}", timeout=RESIZE_JOB_TIMEOUT_SECONDS, blocking_timeout=0
			):
				resize_server(self, shape, self.plan)
		except LockError:
			self.add_comment(
				"Info", _("The plan's CPU burst did not start: another change to this server is running.")
			)
			return
		except AtlasConnectionError as error:
			self.log_error(title="Plan CPU burst failed")
			self.add_comment("Info", _("The plan's CPU burst failed: {0}").format(str(error)))
			return

		self.add_comment("Info", _("The server now bursts its CPU as plan {0} sets.").format(self.plan))

	@staticmethod
	def is_idle_sleep_available(team: str) -> bool:
		"""Sleep when idle is for internal teams only, until a sleeping server costs customers less."""
		from central.billing.revenue.tax import is_internal_team

		return is_internal_team(team)

	def require_idle_sleep(self) -> None:
		if not self.is_idle_sleep_available(self.team):
			frappe.throw(_("Sleep when idle is not available for this team."), frappe.PermissionError)

	def get_idle_sleep_seconds(self) -> int:
		"""Read how long the server stays idle before it sleeps. Zero means it never sleeps."""
		from central.integrations.servers import get_compute_settings

		self.require_idle_sleep()
		self.require_live()
		return get_compute_settings(self).sleep_after_idle_seconds

	@requires_server_access
	def set_idle_sleep_seconds(self, seconds: int) -> None:
		"""Turn sleep when idle on or off. Off also turns deep sleep and coma off. Safe to repeat."""
		from central.integrations.atlas import SLEEP_OFF_SETTINGS
		from central.integrations.servers import get_compute_settings, set_compute_settings

		self.require_idle_sleep()
		self.require_live()

		is_in_range = seconds == 0 or 5 * 60 <= seconds <= 24 * 60 * 60
		if type(seconds) is not int or not is_in_range:
			frappe.throw(_("Choose an idle time from 5 minutes to 24 hours, or turn sleep off."))

		update = {"sleep_after_idle_seconds": seconds} if seconds else SLEEP_OFF_SETTINGS
		if not set_compute_settings(self, get_compute_settings(self).model_copy(update=update)):
			return

		if seconds:
			message = _("{0} set the server to sleep after {1} minutes idle.").format(
				get_user_display_id(), seconds // 60
			)
		else:
			message = _("{0} turned sleep when idle off.").format(get_user_display_id())
		self.add_comment("Info", message)

	def get_usage_alert_limits(self) -> dict[str, int]:
		"""Read the server's CPU, memory, and disk usage alert percentages from its Pilot."""
		from central.integrations.pilot import get_usage_alert_limits

		self.require_live()
		return get_usage_alert_limits(self.name)

	@requires_server_access
	def set_usage_alert_limits(self, limits: dict) -> None:
		"""Set the usage alert percentages. Pilot owns the values and sends the alert."""
		from central.integrations import pilot

		self.require_live()
		message = _("Set each usage alert to a percentage from 1 to {0}, or 0 to turn it off.").format(
			pilot.USAGE_ALERT_LIMIT_MAXIMUM
		)
		if not limits or not set(limits) <= set(pilot.USAGE_ALERT_LIMIT_FIELDS):
			frappe.throw(message)
		if any(
			type(value) is not int or not 0 <= value <= pilot.USAGE_ALERT_LIMIT_MAXIMUM
			for value in limits.values()
		):
			frappe.throw(message)

		pilot.set_usage_alert_limits(self.name, limits)

	def enqueue_route_removal(self) -> None:
		"""A terminated server serves nothing, so its site and custom-domain routes go too."""
		frappe.enqueue(
			"central.infrastructure.doctype.site_domain.site_domain.remove_server_routes",
			server=self.name,
			enqueue_after_commit=True,
			job_id=f"server-routes-removal:{self.name}",
			deduplicate=True,
		)

	def queue_status_notification(self, event_type: str) -> None:
		"""Queue a notification after the observed server state is committed."""
		from central.notification.engine import queue_event

		message = None
		if event_type == "server_failed":
			message = _("The region reported a failure for this server.")
		queue_event(
			self.team,
			event_type,
			message=message,
			reference_doctype="Virtual Machine",
			reference_name=self.name,
		)

	def sync_subscription_on_status_change(self):
		"""On Running, provision or enable the subscription, or stop the server when its billing is
		paused. On Terminated, disable the subscription."""
		from central.billing.catalog.subscriptions import stop_paused_server

		if self.status == "Running":
			self.ensure_subscription_enabled()
			stop_paused_server(self)
		elif self.status == "Terminated":
			self.disable_active_subscription()

	def ensure_subscription_enabled(self):
		"""Create the subscription if missing, else enable it if disabled. A free trial has none,
		and a paused one stays disabled until the customer resumes it."""
		from central.billing.catalog.subscriptions import is_billing_paused
		from central.signups.trial import is_billing_deferred

		if is_billing_deferred(self.name):
			return

		existing = frappe.db.get_value(
			"Subscription", {"team": self.team, "server_id": self.name}, "name", order_by="creation desc"
		)
		if existing:
			sub = frappe.get_doc("Subscription", existing)
			if not sub.enabled and not is_billing_paused(sub.name):
				sub.enable()
			if sub.plan != self.plan:
				sub.plan = self.plan
				# The observed server lifecycle owns its system-managed subscription.
				sub.save(ignore_permissions=True)
		else:
			subscription = frappe.get_doc(
				{
					"doctype": "Subscription",
					"team": self.team,
					"server_id": self.name,
					"plan": self.plan,
					"enabled": 1,
				}
			)
			# The observed server lifecycle owns its system-managed subscription.
			subscription.insert(ignore_permissions=True)

	def sync_public_ipv4_billing(self) -> None:
		"""Record the public IPv4 addresses this server holds, in the same transaction as the report."""
		from central.billing.revenue.public_ipv4 import record_public_ipv4

		record_public_ipv4(self)

	def disable_active_subscription(self):
		"""Cancel and disable this terminated server's subscription, running or paused.
		The Cancelled change closes the billing segment, so the estimate stops counting the server and
		its headroom is freed. It is safe to repeat."""
		from central.billing.catalog.subscriptions import end_subscription, uncancelled_subscriptions

		for name in uncancelled_subscriptions({"team": self.team, "server_id": self.name}):
			end_subscription(name)

	# Central owns this record. Provisioning opens it, and the fields below are the only
	# ones a region reports back. Identity, title, plan, image and billing links are
	# Central's, and no report may touch them.
	OBSERVED_FIELDS = (
		"status",
		"sleep_state",
		"vcpus",
		"memory_megabytes",
		"disk_gigabytes",
		"ipv6_address",
		"public_ipv4",
		"public_ipv6",
		"gateway_url",
		"is_firewall_enabled",
		"firewall_rules",
		"are_mail_ports_allowed",
		"has_ipv4_internet",
		"has_wireguard_access",
		"atlas_host_id",
	)

	def record_observed_state(self, state: dict, observed_at, *, reported_at=None) -> bool:
		"""Apply a region's report. `reported_at` is the region's own timestamp for a webhook;
		a report not newer than the last is dropped (a scoped read omits it and always applies).
		Returns False when the report is stale."""
		self.reload_for_update()
		if reported_at is not None and not self.is_newer_report(reported_at):
			return False

		observed = {field: state[field] for field in self.OBSERVED_FIELDS if field in state}
		clock = {"state_observed_at": observed_at}
		if reported_at is not None:
			clock["last_reported_at"] = reported_at

		if all(self.get(field) == value for field, value in observed.items()):
			# A report that changes nothing only moves the observation clock: no Version, no hooks.
			self.db_set(clock, update_modified=False)
			return True

		self.update({**observed, **clock})
		self.save_as_system()

		return True

	def record_terminated(self, observed_at=None) -> None:
		"""Record the server as gone, from a delete event or a read that found it absent.
		Termination is final, so no later report can outrank it."""
		self.reload_for_update()
		if self.status == "Terminated":
			return

		self.status = "Terminated"
		self.state_observed_at = observed_at or frappe.utils.now_datetime()
		self.save_as_system()

	def route_app_subdomain_once_addressable(self) -> None:
		"""Route the site name chosen for an app server once, when it first gets an address, the
		way a Pilot server's Site routes its own name. A job keeps a refused route from failing
		the state report."""
		if self.has_site:
			return

		subdomain = frappe.db.get_value(
			"Resource Action", {"server": self.name, "action": "create"}, "subdomain"
		)
		if not subdomain:
			return

		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"route_app_subdomain",
			queue="short",
			enqueue_after_commit=True,
			domain=f"{subdomain}.{Region.get_zone(self.region)}",
		)

	def route_app_subdomain(self, domain: str) -> None:
		if frappe.db.exists("Site Domain", domain):
			return

		route = frappe.get_doc(
			{
				"doctype": "Site Domain",
				"domain": domain,
				"team": self.team,
				"server": self.name,
				"region": self.region,
			}
		)
		# The system routes the name the customer chose at creation; no user acts here.
		route.insert(ignore_permissions=True)

	@frappe.whitelist(methods=["POST"])
	def remove_routes(self) -> None:
		"""Operator action: queue the route removal again, for a terminated server whose
		routes outlived a lost or failed job."""
		self.check_permission("write")
		if self.status != "Terminated":
			frappe.throw(frappe._("Only a terminated server's routes can be removed."))

		self.enqueue_route_removal()

	@frappe.whitelist(methods=["POST"])
	def sync_state(self) -> dict:
		"""Read this server's state from the region now. The operator's way to refresh a record
		that looks stale."""
		from central.integrations.servers import observe_server

		self.check_permission("write")

		return {"status": observe_server(self)}

	@requires_server_access
	def get_bench_login_url(self, user: str, is_named: bool = True) -> str:
		"""A login URL for a Running or sleeping server in an active region, gated on `server:console`.

		The SID is single-use and its audience is this bench's own, so it opens no other bench.
		It names `user` in the team's activity and in the audit log of Pilot, unless `is_named` is false.
		The Pilot health check below is traffic, so it wakes a sleeping server."""
		if not can(user, self.team, "server:console", server=self.name):
			frappe.throw(_("You can't open servers for this team."), frappe.PermissionError)

		if self.status != "Running" and not self.is_sleeping:
			frappe.throw(_("Server is {0}, not running.").format(self.status.lower()), frappe.ValidationError)
		if frappe.db.get_value("Region", self.region, "status") != "Active":
			frappe.throw(
				_("This region is not active. Contact support if you need access to this server."),
				frappe.ValidationError,
			)

		gateway = (self.gateway_url or "").rstrip("/")
		if not gateway:
			frappe.throw(
				_(
					"This server has no bench gateway yet. Wait for setup to finish before opening the server dashboard. Contact support if setup does not finish."
				),
				frappe.ValidationError,
			)

		# The bench verifies the SID against its own audience id, which its Pilot Credential holds.
		audience = frappe.db.get_value(
			"Pilot Credential", {"server": self.resource_id, "status": "Active"}, "audience_id"
		)
		if not audience:
			frappe.throw(
				_(
					"This server's Pilot has not enrolled yet. Wait for setup to finish before opening the server dashboard. Contact support if setup does not finish."
				),
				frappe.ValidationError,
			)

		from central.integrations.pilot import is_pilot_reachable

		if not is_pilot_reachable(gateway):
			frappe.throw(
				_(
					"Pilot isn't answering yet. It starts a few minutes after the server boots, so try again shortly."
				),
				PilotStarting,
			)

		url = f"{gateway}/?sid={mint_bench_login(audience, user if is_named else None)}"
		if is_named:
			self.record_bench_sign_in(user)

		return url

	def record_bench_sign_in(self, user: str) -> None:
		from central.central.doctype.activity_event.activity_event import ActivityEvent
		from central.central.doctype.activity_event.tracked import CONSOLE

		event = "bench_opened" if is_active_team_member(user, self.team) else "support_opened_bench"
		ActivityEvent.record_sign_in(self, f"server.{event}", CONSOLE, actor=user)

	@requires_server_access
	@requires_live
	def set_ssh_keys(self, key_names: list[str]) -> None:
		"""Replace the team keys that can sign in to this server."""
		from central.integrations.ssh_keys import replace_server_ssh_keys
		from central.resource_actions import resolve_team_ssh_keys

		current = {row.team_ssh_key for row in self.ssh_keys}
		changed = current.symmetric_difference(key_names)
		if changed:
			# get_all, so a key the caller cannot read still counts as another member's key.
			creators = frappe.get_all("Team SSH Key", filters={"name": ["in", list(changed)]}, pluck="owner")
			if any(creator != frappe.session.user for creator in creators) and not can(
				frappe.session.user, self.team, "team:manage_members"
			):
				frappe.throw(
					_("You can add or remove only your own SSH keys. Ask a team admin to change other keys."),
					frappe.PermissionError,
				)

		replace_server_ssh_keys(self, key_names, resolve_team_ssh_keys(self.team, key_names))

	@requires_server_access
	@requires_live
	def set_rescue_mode(self, enabled: bool) -> None:
		"""Select rescue for a caller with both boot control and console access."""
		from central.integrations.servers import set_rescue_mode

		self._require_boot_control(_("You need power and console access to change rescue mode."))
		if type(enabled) is not bool:
			frappe.throw(_("Select whether rescue mode should be enabled."))

		set_rescue_mode(self, enabled)

	@requires_server_access
	@requires_live
	def change_kernel(self, kernel_id: str) -> None:
		"""Boot another kernel for a caller with both boot control and console access."""
		from central.integrations.kernels import change_kernel

		self._require_boot_control(_("You need power and console access to change the kernel."))
		if not isinstance(kernel_id, str) or not kernel_id.strip():
			frappe.throw(_("Select a kernel."))

		change_kernel(self, kernel_id.strip())

	def _require_boot_control(self, message: str) -> None:
		"""Changing how the server boots can lock a user out, so it needs console access as well."""
		if not all(
			can(frappe.session.user, self.team, capability, server=self.name)
			for capability in ("server:power", "server:console")
		):
			frappe.throw(message, frappe.PermissionError)

	@requires_server_access
	@requires_live
	def set_termination_protection(self, enabled: bool) -> None:
		"""Turn termination protection on or off. The region refuses to terminate a protected server."""
		from central.integrations.servers import set_termination_protection

		self.is_termination_protected = set_termination_protection(self, enabled)
		self.save_as_system()

	def set_in_app_billing(self, enabled: bool) -> None:
		"""Turn in-app cloud billing on or off for this server's sites."""
		self.allow_in_app_billing = enabled
		self.save_as_system()

	@requires_live
	def set_public_ip(self, version: int, is_attached: bool) -> bool:
		"""Attach or detach a public address. Returns False while Atlas is still applying it."""
		from central.billing.catalog.public_ips import require_public_ipv4_rate
		from central.integrations.servers import set_public_ip
		from central.signups.trial import is_billing_deferred

		if version == 4 and is_attached:
			if is_billing_deferred(self.name):
				frappe.throw(
					_(
						"A public IPv4 address is not part of the free trial. Upgrade your server to attach one."
					)
				)
			require_public_ipv4_rate(self.team, self.region)

		return set_public_ip(self, version, is_attached)

	@requires_live
	def set_ipv4_internet(self, enabled: bool) -> None:
		from central.integrations.servers import set_ipv4_internet

		if not enabled and self.public_ipv4:
			frappe.throw(_("Detach the public IPv4 address before you turn off IPv4 internet access."))

		set_ipv4_internet(self, enabled)

	@requires_live
	def set_wireguard_access(self, enabled: bool) -> None:
		from central.integrations.servers import set_wireguard_access

		if enabled and not self.has_wireguard_gateway:
			frappe.throw(_("WireGuard VPN is not available in this region yet."))

		set_wireguard_access(self, enabled)

	@property
	def has_wireguard_gateway(self) -> bool:
		return bool(frappe.get_cached_value("Region", self.region, "has_wireguard_gateway"))

	@requires_live
	def update_firewall(self, change: FirewallChange) -> None:
		from central.integrations.servers import update_firewall

		if self.firewall_rulesets and (change.inbound is not None or change.outbound is not None):
			frappe.throw(
				_(
					"This server uses a firewall ruleset. Edit the ruleset, or detach it to change the rules here."
				)
			)

		update_firewall(self, change)

	@requires_live
	def set_firewall_rulesets(self, rulesets: list[str]) -> None:
		"""Use these team rulesets together and turn the firewall on. With none, keep the rules
		as the server's own."""
		from central.infrastructure.doctype.firewall_ruleset.firewall_ruleset import get_merged_firewall
		from central.integrations.servers import update_firewall

		rulesets = list(dict.fromkeys(rulesets))
		owned = frappe.get_all(
			"Firewall Ruleset", filters={"team": self.team, "name": ["in", rulesets]}, pluck="name"
		)
		if len(owned) != len(rulesets):
			frappe.throw(_("A ruleset does not belong to the team."), frappe.PermissionError)

		if rulesets:
			update_firewall(self, get_merged_firewall(rulesets).model_copy(update={"enabled": True}))

		self.set("firewall_rulesets", [{"firewall_ruleset": name} for name in rulesets])
		self.save_as_system()

	def sync_firewall_rulesets(self) -> None:
		"""Send the rules of this server's rulesets to the region again, after one of them changed."""
		from central.infrastructure.doctype.firewall_ruleset.firewall_ruleset import get_merged_firewall
		from central.integrations.servers import update_firewall

		update_firewall(self, get_merged_firewall([row.firewall_ruleset for row in self.firewall_rulesets]))

	def require_live(self) -> None:
		if self.status == "Terminated":
			frappe.throw(_("This server is terminated."))

	def get_backup_bucket(self) -> BucketInteractions:
		"""The bucket that keeps this server's offsite site backups after termination. A live
		server's backups belong to its bench, so they stay out of reach here."""
		if self.status != "Terminated":
			frappe.throw(_("A server's backups open here once the server is terminated."))

		bucket_name = get_server_bucket_name(self.team, self.region, self.name)
		return BucketInteractions(self.region, bucket_name, get_storage_endpoint_url(self.region))

	def publish_state_change(self) -> None:
		"""Tell this team's consoles that one of its servers changed. The payload is identity only,
		and the room is the server's Team, which Frappe checks read permission on before a join."""
		frappe.publish_realtime(
			"server_state_changed",
			{"resource_id": self.name},
			doctype="Team",
			docname=self.team,
			after_commit=True,
		)

	def claim_admin_hostname(self) -> None:
		"""Ask Pilot to serve its admin UI at this machine's routed hostname."""
		if self.admin_domain_task or self.status != "Running" or not self.gateway_url:
			return
		# A reserved pilot is Active before enrollment issues its audience; only a fully
		# enrolled pilot (audience set) has an identity to sign the admin-domain call.
		if not frappe.db.exists(
			"Pilot Credential",
			{"server": self.name, "team": self.team, "status": "Active", "audience_id": ["is", "set"]},
		):
			return

		from central.integrations.pilot import is_pilot_starting_error, rename_admin_domain

		try:
			task = rename_admin_domain(self.name, tls=False)
		except (RequestException, OSError, ValueError) as exception:
			# Not a failure: the next Running report asks again.
			if is_pilot_starting_error(exception):
				return
			self.record_admin_domain_failure(
				_("Pilot did not accept the admin hostname change. Central will retry it."),
				"Pilot admin domain rename failed",
				frappe.get_traceback(with_context=False),
			)
			return

		task_id = task.get("task_id") if isinstance(task, dict) else None
		if task_id:
			self.db_set(
				{
					"admin_domain_task": task_id,
					"admin_domain_error": None,
					"admin_domain_diagnostic": None,
				}
			)
		else:
			self.record_admin_domain_failure(
				_("Pilot did not return a task for the admin hostname change. Central will retry it."),
				"Pilot admin domain rename returned no task",
				frappe.as_json(task),
			)

	def record_admin_domain_failure(self, reason: str, title: str, diagnostic: str) -> None:
		"""Keep the admin-hostname failure beside the server a Desk operator opens."""
		self.log_error(title=title, message=diagnostic)
		self.db_set({"admin_domain_error": reason, "admin_domain_diagnostic": f"{title}\n\n{diagnostic}"})

	def is_newer_report(self, reported_at) -> bool:
		"""True when `reported_at` is newer than the last applied report. A missing
		timestamp, or a first report, is allowed through."""
		if not reported_at or not self.last_reported_at:
			return True

		return frappe.utils.get_datetime(reported_at) > frappe.utils.get_datetime(self.last_reported_at)


def get_team_server_name(team: str, resource_id: str | None) -> str:
	"""The server `resource_id` of `team`, or a not-found error."""
	name = frappe.db.get_value("Virtual Machine", {"team": team, "resource_id": resource_id}, "name")
	if not name:
		frappe.throw(
			_("Server '{0}' is not available on this team. Return to Servers and refresh the list.").format(
				resource_id
			),
			frappe.DoesNotExistError,
		)

	return name


def get_team_server(team: str, resource_id: str | None, for_update: bool = False) -> VirtualMachine:
	"""The server `resource_id` of `team` as a document, or a not-found error."""
	return frappe.get_doc("Virtual Machine", get_team_server_name(team, resource_id), for_update=for_update)


def on_doctype_update() -> None:
	frappe.db.add_unique("Virtual Machine", ["region", "atlas_vm_id"])
	frappe.db.add_index("Virtual Machine", ["team", "status"])
