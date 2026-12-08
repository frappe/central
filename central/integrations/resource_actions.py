from __future__ import annotations

from collections.abc import Iterator
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import cint
from redis.exceptions import LockError, LockNotOwnedError

from central.errors import (
	AtlasConnectionError,
	AtlasRejected,
	AtlasRequestUncertain,
	AtlasResourceGone,
	build_envelope,
	to_error_response,
)
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.infrastructure.doctype.resource_action.resource_action import PENDING_STATES, TERMINAL_STATES
from central.infrastructure.doctype.user_mail_account.user_mail_account import UserMailAccount
from central.infrastructure.doctype.virtual_machine import firewall
from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine
from central.integrations import servers
from central.integrations.atlas import AtlasClient
from central.integrations.pilot import get_bootstrap_metadata
from central.services.doctype.ai_trial_key.ai_trial_key import AITrialKey

# A region stamps its own clock on a machine, so allow for a little drift when deciding
# which machines are new enough to have come from this request.
CLOCK_SKEW_SECONDS = 120
SERVER_PAGE_SIZE = 100
# How long one dispatch job may run. Its lock lasts as long, so a second worker never
# starts while the first still works. A job waits for at most one power change, such as
# the stop before a final snapshot. A resize waits for a stop and a start.
JOB_TIMEOUT_SECONDS = servers.POWER_WAIT_SECONDS + 5 * 60
RESIZE_JOB_TIMEOUT_SECONDS = 2 * servers.POWER_WAIT_SECONDS + 5 * 60


def get_job_timeout_seconds(action: str | None) -> int:
	return RESIZE_JOB_TIMEOUT_SECONDS if action == "resize" else JOB_TIMEOUT_SECONDS


def process_request(name: str) -> None:
	"""Dispatch once, then recover accepted creates using reads only."""
	timeout = get_job_timeout_seconds(frappe.db.get_value("Resource Action", name, "action"))
	try:
		with frappe.cache.lock(f"server-provisioning:{name}", timeout=timeout, blocking_timeout=0):
			try:
				_process_locked(name)
			except Exception:
				# A worker crash must leave an actionable record without repeating a mutation.
				diagnostic = frappe.get_traceback()
				frappe.db.rollback()
				action = frappe.get_doc("Resource Action", name, for_update=True)
				if action.status in TERMINAL_STATES:
					return
				if action.status == "Queued":
					action.set_status("Failed", envelope=build_envelope("UNEXPECTED"), diagnostic=diagnostic)
				elif action.action == "resize" and action.status == "Dispatching":
					action.set_status(
						"Uncertain", envelope=build_envelope("OUTCOME_UNKNOWN"), diagnostic=diagnostic
					)
				elif action.remote_vm_id:
					action.set_status(
						"Sent", envelope=build_envelope("FINALIZATION_FAILED"), diagnostic=diagnostic
					)
				else:
					action.set_status(
						"Uncertain", envelope=build_envelope("OUTCOME_UNKNOWN"), diagnostic=diagnostic
					)
	except LockNotOwnedError:
		# Ours expired while the region was still answering. The work ran unguarded and may
		# be half finished, which is not the same as another worker holding the lock, so it
		# is recorded rather than passed over in silence.
		diagnostic = frappe.get_traceback()
		frappe.db.rollback()
		if frappe.db.exists("Resource Action", name):
			frappe.get_doc("Resource Action", name).record_diagnostic(
				diagnostic, "Resource action lock expired"
			)
		else:
			frappe.log_error(title=f"Resource action lock expired: {name}", message=diagnostic)
	except LockError:
		# Another worker holds it. Theirs to finish.
		return


def _process_locked(name: str) -> None:
	request = frappe.get_doc("Resource Action", name, for_update=True)
	if request.status in TERMINAL_STATES:
		return

	if request.action == "resize":
		process_resize(request)
		return

	if request.action != "create":
		process_command(request)
		return

	if request.remote_vm_id:
		_finalize(request)
		return

	if request.status != "Queued":
		recover_unanswered(request)
		return

	try:
		if not request.is_allowed():
			frappe.throw(
				_("The requester no longer has permission to create this server."), frappe.PermissionError
			)

		if frappe.db.get_value("Region", request.region, "status") != "Active":
			frappe.throw(_("This region is not accepting server creation."))
		client = _client(request)
		payload = _create_payload(request)
		request.set_status("Dispatching")
		# Persist the dispatch marker and credential before a remote mutation can succeed.
		try:
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			raise
		response = client.create_vm(payload)
		remote_id = response.get("id")
		if not isinstance(remote_id, str) or not remote_id or response.get("tenant_id") != client.tenant_id:
			raise AtlasRequestUncertain(
				_("Atlas returned an invalid creation receipt. An operator must check the result.")
			)

		request.set_status("Sent", remote_vm_id=remote_id)
		# Retain the remote identity even if local billing or mirror finalization fails.
		frappe.db.commit()
	except AtlasRequestUncertain:
		request.record_diagnostic(frappe.get_traceback(), "Atlas create result was uncertain")
		recover_unanswered(request)
		return
	except (AtlasConnectionError, frappe.ValidationError, frappe.PermissionError) as error:
		request.fail(error, "Atlas create failed")
		return

	_finalize(request)


def recover_unanswered(request) -> None:
	"""Settle a creation the region never answered by asking what it built.
	A machine with this action's marker is bound. Only a completed search can say no; an
	unreachable region proves nothing, so the request stays open for the next sweep."""
	try:
		remote_vm_id = find_created_vm(request)
	except AtlasConnectionError:
		request.set_status(
			"Uncertain",
			envelope=build_envelope("OUTCOME_UNKNOWN"),
			diagnostic=frappe.get_traceback(),
			diagnostic_title="Atlas create recovery failed",
		)
		return

	if not remote_vm_id:
		request.set_status("Failed", envelope=build_envelope("CREATE_NOT_ACCEPTED", action=request.action))
		return

	request.set_status("Sent", remote_vm_id=remote_vm_id)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep the accepted VM id before finalizing
	_finalize(request)


def find_created_vm(request) -> str | None:
	"""The machine this creation built, or None. A candidate counts only when its tenant,
	image and action marker all match, so another request's machine is never adopted."""
	client = _client(request)
	configuration = request.get_configuration()
	# Central stores naive times in its system time zone, and `timestamp()` would read them in
	# the process time zone. The region stamps real Unix seconds.
	dispatched = frappe.utils.get_datetime(request.dispatched_at or request.creation)
	started = dispatched.replace(tzinfo=ZoneInfo(frappe.utils.get_system_timezone())).timestamp()

	for row in _servers_newest_first(client):
		created_at = row.get("created_at")
		if not isinstance(created_at, int) or created_at < started - CLOCK_SKEW_SECONDS:
			break
		remote = client.get_vm(row["id"])
		# Atlas sends null for a guest it has not booted yet.
		metadata = (remote.get("guest") or {}).get("metadata") or {}
		if (
			remote.get("tenant_id") == client.tenant_id
			and remote.get("image_id") == configuration.image_id
			and metadata.get("central_action_id") == request.name
		):
			return row["id"]

	return None


def _servers_newest_first(client: AtlasClient) -> Iterator[dict]:
	"""Every server of the tenant, one page at a time. A search that stopped at the first
	page would call a machine missing when it sits on a later one, and a retry builds another."""
	offset = 0
	while True:
		page = client.list_vms(limit=SERVER_PAGE_SIZE, offset=offset)
		yield from page
		if len(page) < SERVER_PAGE_SIZE:
			return
		offset += len(page)


def _client(request) -> AtlasClient:
	instance = frappe.get_doc("Region", request.region)
	tenant_id = frappe.db.get_value("Team", request.team, "tenant_id")

	return AtlasClient(instance, tenant_id)


def _create_payload(request) -> dict:
	configuration = request.get_configuration()
	if configuration.ssh_key_ids:
		from central.resource_actions import resolve_team_ssh_keys

		configuration.ssh_keys = resolve_team_ssh_keys(request.team, configuration.ssh_key_ids)
	settings = frappe.get_cached_doc("Central Settings")
	payload = {
		"image_id": configuration.image_id,
		"cpu_millicores": configuration.cpu_millicores,
		"memory_mib": configuration.memory_mib,
		"disk_mib": configuration.disk_mib,
		"disk_iops": settings.disk_iops,
		"disk_throughput_mibps": settings.disk_throughput_mibps,
		"private_network_throughput_mibps": settings.private_network_throughput_mibps,
		"public_network_throughput_mibps": settings.public_network_throughput_mibps,
		"hostname": configuration.hostname or "",
		"ssh_keys": configuration.ssh_keys,
		"user_data": configuration.user_data,
		"firewall": firewall.get_new_server_firewall(configuration.is_firewall_enabled),
		"sleep_after_idle_seconds": idle_shutdown_seconds(request),
		**offload_seconds(request, configuration.memory_mib, configuration.disk_mib),
		"metadata": {"central_action_id": request.name},
	}
	if configuration.has_public_ipv4:
		payload["public_ipv4"] = "auto"
	if configuration.has_public_ipv6:
		payload["public_ipv6"] = "auto"
	if request.is_free_trial:
		payload.update(settings.get_trial_cpu_burst(configuration.cpu_millicores))
	elif configuration.plan and frappe.get_cached_value("Plan", configuration.plan, "burst_vcpus"):
		plan = frappe.get_cached_doc("Plan", configuration.plan)
		payload.update(cpu_millicores=plan.server_cpu_millicores, **plan.get_cpu_burst())
	if configuration.image_tags.get("purpose") == "pilot":
		payload["metadata"].update(get_bootstrap_metadata(request))

	return payload


def idle_shutdown_seconds(request) -> int:
	"""How long a free trial or staging machine may sit idle before its region puts it to sleep. A paid server sleeps only when its owner turns sleep on."""
	if not request.is_free_trial and not frappe.db.get_value("Team", request.team, "is_staging_trial"):
		return 0

	minutes = frappe.get_cached_value("Central Settings", "Central Settings", "trial_idle_shutdown_minutes")

	return max(0, cint(minutes)) * 60


def offload_seconds(request, memory_mib: int, disk_mib: int) -> dict[str, int]:
	"""How long a sleeping trial or staging machine may sit idle before its region moves its saved memory (deep sleep) and then its disk (coma) to object storage. Both stay off when the machine does not sleep, or is too large, because Atlas refuses a delay on a machine over its offload limit."""
	off = {"deep_sleep_after_idle_seconds": 0, "coma_after_idle_seconds": 0}
	if not idle_shutdown_seconds(request) or not servers.is_offload_allowed(memory_mib, disk_mib):
		return off

	settings = frappe.get_cached_doc("Central Settings")
	deep_sleep = max(0, cint(settings.trial_deep_sleep_minutes)) * 60
	coma = max(0, cint(settings.trial_coma_minutes)) * 60
	if not deep_sleep:
		return off

	# Atlas refuses a coma that is not longer than deep sleep.
	return {
		"deep_sleep_after_idle_seconds": deep_sleep,
		"coma_after_idle_seconds": coma if coma > deep_sleep else 0,
	}


def _finalize(request) -> None:
	try:
		frappe.db.get_value("Team", request.team, "name", for_update=True)
		server_id = request.server_id
		if not request.server:
			from central.billing.catalog.subscriptions import create_server_subscription

			VirtualMachine.create_from_action(request, server_id)
			# A free trial has no subscription. Converting the trial opens it.
			if not request.is_free_trial:
				create_server_subscription(request, server_id)
			PilotCredential.link_server(request.credential, server_id)
			UserMailAccount.link_server(request.name, server_id)
			AITrialKey.link_server(request.name, server_id)
			request.bind_server(server_id)
		# Finalize local ownership and billing together, independently of the next remote read.
		frappe.db.commit()
	except Exception:
		diagnostic = frappe.get_traceback()
		frappe.db.rollback()
		request.reload()
		request.set_status(
			"Sent",
			envelope=build_envelope("FINALIZATION_FAILED"),
			diagnostic=diagnostic,
			diagnostic_title="Server finalization failed",
		)
		return

	try:
		status = servers.observe_server(frappe.get_doc("Virtual Machine", server_id))
	except AtlasConnectionError:
		request.set_status(
			"Sent",
			envelope=build_envelope("REFRESH_FAILED"),
			diagnostic=frappe.get_traceback(),
			diagnostic_title="Atlas server refresh failed",
		)
		return

	request.settle(status)


def get_allowed_server(action) -> VirtualMachine | None:
	"""The action's server under its row lock, or None once the action is failed. The server must
	still be the one the action was accepted for, and a first dispatch needs the requester's access."""
	server = frappe.get_doc("Virtual Machine", action.server, for_update=True)
	if (
		server.team != action.team
		or server.region != action.region
		or server.atlas_vm_id != action.remote_vm_id
	):
		action.set_status(
			"Failed", envelope=build_envelope("SERVER_NOT_FOUND", resource_id=action.resource_id)
		)
		return None

	if action.status == "Queued" and not action.is_allowed():
		action.set_status("Failed", envelope=build_envelope("PERMISSION_DENIED", action=action.action))
		return None

	return server


def process_resize(action) -> None:
	"""Apply one durable resize, then re-lock billing after the shape is confirmed."""
	server = get_allowed_server(action)
	if not server:
		return

	first_dispatch = action.status == "Queued"
	if first_dispatch:
		action.set_status("Dispatching")
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- record the dispatch before calling Atlas

	configuration = action.get_resize_configuration()
	target = configuration.shape.model_dump()
	try:
		if not first_dispatch:
			servers.observe_server(server)
		if _needs_resize(server, target, configuration):
			servers.resize_server(server, target, configuration.plan)
		if not _matches_shape(server, target):
			raise AtlasConnectionError(_("Atlas did not report the requested server size."))
	except AtlasRejected as error:
		action.fail(error, "Atlas resize was rejected")
		return
	except AtlasConnectionError:
		# A resize sets absolute values, so recovery can safely run it again.
		action.set_status(
			"Uncertain",
			envelope=build_envelope("OUTCOME_UNKNOWN"),
			diagnostic=frappe.get_traceback(),
			diagnostic_title="Atlas resize result was uncertain",
		)
		return

	action.set_status("Sent")
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep the accepted resize before billing it
	try:
		from central.billing.catalog.subscriptions import apply_resize_billing

		server.db_set("plan", configuration.plan, notify=False)
		apply_resize_billing(action)
	except Exception:
		diagnostic = frappe.get_traceback()
		frappe.db.rollback()
		action.reload()
		action.set_status(
			"Sent",
			envelope=build_envelope("FINALIZATION_FAILED"),
			diagnostic=diagnostic,
			diagnostic_title="Resize billing finalization failed",
		)
		return

	action.set_status("Succeeded")


def _needs_resize(server: VirtualMachine, shape: dict, configuration) -> bool:
	"""A converted trial's move has no subscription. Only the resize starts its server and turns
	idle sleep off, so it runs even when the shape already matches. With a matching shape it
	does not stop the server."""
	return not configuration.subscription or not _matches_shape(server, shape)


def _matches_shape(server: VirtualMachine, shape: dict) -> bool:
	return all(
		frappe.utils.flt(server.get(field)) == frappe.utils.flt(value) for field, value in shape.items()
	)


def process_command(action) -> None:
	server = get_allowed_server(action)
	if not server:
		return

	if action.status == "Queued":
		client = servers.get_client(server)
		if action.take_snapshot and not is_final_snapshot_ready(action, server, client):
			return

		action.set_status("Dispatching")
		# The remote command can outlive this worker; recovery must never redispatch it.
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist dispatch before Atlas mutates the VM
		try:
			client.vm_action(action.remote_vm_id, action.action)
		except AtlasResourceGone as error:
			# A terminate that finds the machine gone has reached its goal.
			if action.action != "terminate":
				action.fail(error, "Atlas command failed")
				return
			server.record_terminated()
			action.set_status("Succeeded")
			return
		except AtlasConnectionError as error:
			action.fail(error, "Atlas command failed")
			# An uncertain reply is settled by the read below, never by a second command.
			if action.status == "Failed":
				return
		else:
			action.set_status("Sent")

		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- persist Atlas acceptance before observation

	try:
		status = servers.observe_server(server)
	except AtlasConnectionError:
		action.set_status(
			action.status,
			envelope=build_envelope("REFRESH_FAILED"),
			diagnostic=frappe.get_traceback(),
			diagnostic_title="Atlas server refresh failed",
		)
		return

	action.settle(status)


def is_final_snapshot_ready(action, server: VirtualMachine, client: AtlasClient) -> bool:
	"""Stop the server, take its final snapshot, and return True once it is Available.

	The action stays Queued meanwhile, so the recovery loop runs it again until the snapshot
	settles. A failed snapshot fails the terminate and leaves the server stopped."""
	if action.vm_snapshot:
		status = frappe.db.get_value("VM Snapshot", action.vm_snapshot, "status")
		if status == "Available":
			return True
		if status == "Pending":
			action.db_set("last_checked_at", frappe.utils.now_datetime())
		else:
			action.set_status("Failed", envelope=build_envelope("SNAPSHOT_FAILED", action="terminate"))
		return False

	# One snapshot runs per server; a daily one already running is waited out first.
	if frappe.db.exists("VM Snapshot", {"server": server.name, "status": "Pending"}):
		action.db_set("last_checked_at", frappe.utils.now_datetime())
		return False

	try:
		servers.wait_for_power_state(client, server.atlas_vm_id, "stop", "stopped")
	except AtlasConnectionError as error:
		action.set_status(
			"Failed",
			envelope=to_error_response(error),
			diagnostic=frappe.get_traceback(),
			diagnostic_title="Atlas snapshot preparation failed",
		)
		return False

	snapshot = frappe.get_doc(
		{
			"doctype": "VM Snapshot",
			"title": _("Final snapshot of {0}").format(server.title or server.name),
			"team": server.team,
			"server": server.name,
			"snapshot_type": "Terminate",
			"requested_by": action.requested_by,
		}
	)
	# The terminate already checked server:snapshot for the requester.
	snapshot.insert(ignore_permissions=True)
	action.db_set({"vm_snapshot": snapshot.name, "last_checked_at": frappe.utils.now_datetime()})

	return False


REFRESH_RETRY_SECONDS = 15


def recover_requests() -> None:
	"""Recover lost queue deliveries, and settle creations the region never answered.

	Nothing here repeats a create: an accepted machine is read, and an unanswered request
	is looked up by its action marker."""
	now = frappe.utils.now_datetime()
	stalled = frappe.get_all(
		"Resource Action",
		filters={
			"modified": ("<", frappe.utils.add_to_date(now, minutes=-3)),
			"status": ("in", PENDING_STATES),
		},
		order_by="modified asc",
		limit=100,
		pluck="name",
	)
	# A failed read only observes the region, so it is retried soon instead of after the stall cutoff.
	refresh_due = frappe.get_all(
		"Resource Action",
		filters={
			"modified": ("<", frappe.utils.add_to_date(now, seconds=-REFRESH_RETRY_SECONDS)),
			"status": ("in", PENDING_STATES),
			"error_code": "REFRESH_FAILED",
		},
		order_by="modified asc",
		limit=100,
		pluck="name",
	)
	for name in dict.fromkeys(stalled + refresh_due):
		frappe.get_doc("Resource Action", name).enqueue()
