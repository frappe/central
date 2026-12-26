from __future__ import annotations

import base64
import hashlib
import hmac
from typing import NoReturn

import frappe
from frappe import _
from frappe.utils.password import get_decrypted_password

from central.services.doctype.service_detail.service_detail import ServiceDetail

# Webhooks are ordered by the region's own `observed_at` (stored as `last_reported_at`):
# a delivery that is not newer is a reorder or a replay and is dropped. A lost delivery
# is corrected by the scheduled reconcile, which reads regional truth directly.

# What a region calls a state, and what Central records for it. A report carrying
# anything else is ignored: Central never invents a status it was not told.
STATUS_FROM_REPORT = {"running": "Running", "stopped": "Stopped", "paused": "Paused"}

# A sleeping server reports `stopped`. Anything else, including an empty value, means it is awake.
SLEEP_STATE_FROM_REPORT = {"sleeping": "Sleeping", "deep-sleeping": "Deep Sleeping", "coma": "Coma"}

STATE_REPORTED = "vm.state"
STATE_DELETED = "vm.state.deleted"

# What a region may report about itself. Central records these two words and no others.
SERVICES = ("telemetry", "storage")
AVAILABILITY = ("Available", "Not Available")


def accept_atlas_report(raw_body: bytes, region: str | None, signature: str | None) -> dict:
	"""Authenticate one Atlas delivery, then queue it when it holds something new.
	Only an authentication failure raises, because only that is worth a retry."""
	verified_region = _verified_atlas_region(region, signature, raw_body)

	report = _parsed(raw_body)
	if report is None:
		return _ignored("unreadable body")

	server = _atlas_server_for(verified_region, report.get("virtual_machine"))
	if not server:
		return _ignored("unknown server")

	decision = _decide(report, server)
	if decision:
		return decision

	frappe.enqueue(
		"central.integrations.state_delivery.apply_atlas_report",
		queue="short",
		region=verified_region,
		report=report,
	)

	return {"queued": True, "resource_id": server.name}


def accept_cargo_report(raw_body: bytes, region: str | None, signature: str | None) -> dict:
	"""Record what one region now serves, from a delivery its own secret signed. A repeat
	still refreshes `last_updated_on`, which reads as "heard from", not as churn."""
	cargo = _verified_cargo_region(region, signature, raw_body)

	report = _parsed(raw_body)
	if report is None:
		return _ignored("unreadable body")

	service = report.get("service")
	if service not in SERVICES:
		return _ignored(f"unsupported service '{service}'")

	status = report.get("status")
	if status not in AVAILABILITY:
		return _ignored(f"unsupported status '{status}'")

	endpoint = report.get("service_endpoint")
	if endpoint and not frappe.get_cached_doc("Region", cargo).is_service_address(service, endpoint):
		_log_refusal(
			f"service-address:{cargo}",
			"Refused service address",
			f"Region '{cargo}' reported {service} at an address outside its zone: {endpoint}",
		)
		return _ignored("service_endpoint is not an address of this region")

	detail = ServiceDetail.record_report(cargo, service, status, endpoint)
	return {"recorded": True, "service_detail": detail}


def apply_atlas_report(region: str, report: dict) -> None:
	"""Record one authenticated report. The handler already found it worth applying;
	this repeats the checks under a row lock, because another worker may have applied a
	newer report in between."""
	server = _atlas_server_for(region, report.get("virtual_machine"))
	if not server:
		return

	if report.get("event") == STATE_DELETED:
		_confirm_deletion(server.name)
	else:
		_apply_state(server.name, report)


def _confirm_deletion(name: str) -> None:
	"""Read the server from its region, which ends it only when Atlas has no such server.
	Termination is final, so a failed read raises and leaves the server to the scheduled reconcile."""
	from central.integrations.servers import refresh_server

	refresh_server(name)


def _apply_state(name: str, report: dict) -> None:
	status = STATUS_FROM_REPORT.get(report.get("status"))
	if not status or not _reported_at(report):
		return
	try:
		server = frappe.get_doc("Virtual Machine", name)
	except frappe.DoesNotExistError:
		return

	observed_at = frappe.utils.now_datetime()
	if not server.record_observed_state(
		_observed(report, status), observed_at, reported_at=report.get("observed_at")
	):
		return

	server.settle_pending_action(status)
	if status == "Running":
		frappe.enqueue(
			"central.integrations.servers.refresh_server",
			name=name,
			enqueue_after_commit=True,
			job_id=f"server-refresh:{name}",
			deduplicate=True,
		)


def _observed(report: dict, status: str) -> dict:
	"""The state a report sets. A report without a host keeps the one Central knows."""
	observed = {"status": status, "sleep_state": _reported_sleep_state(report)}
	if _reported_host(report):
		observed["atlas_host_id"] = _reported_host(report)
	return observed


def _reported_sleep_state(report: dict) -> str:
	return SLEEP_STATE_FROM_REPORT.get(report.get("sleep_state"), "")


def _has_moved_host(report: dict, server: frappe._dict) -> bool:
	host = _reported_host(report)
	return bool(host) and host != server.atlas_host_id


def _reported_host(report: dict) -> str | None:
	host = report.get("server")
	return host if isinstance(host, str) and host else None


def _decide(report: dict, server: frappe._dict) -> dict | None:
	"""Return the reply for a report Central will not queue, or None to queue it."""
	event = report.get("event")
	if event == STATE_DELETED:
		return _ignored("no change") if server.status == "Terminated" else None
	if event != STATE_REPORTED:
		return _ignored(f"unsupported event '{event}'")

	status = STATUS_FROM_REPORT.get(report.get("status"))
	if not status:
		return _ignored(f"unsupported status '{report.get('status')}'")
	reported_at = _reported_at(report)
	if not reported_at:
		return _ignored("invalid observed_at")
	is_same_sleep_state = _reported_sleep_state(report) == (server.sleep_state or "")
	if server.status == status and is_same_sleep_state and not _has_moved_host(report, server):
		# A same-state report still advances the regional watermark. This prevents an
		# older state change arriving later from regressing the server.
		if not server.last_reported_at or reported_at > frappe.utils.get_datetime(server.last_reported_at):
			frappe.get_doc("Virtual Machine", server.name).record_observed_state(
				{"status": status}, frappe.utils.now_datetime(), reported_at=reported_at
			)
		return _ignored("no change")
	if server.last_reported_at and reported_at <= frappe.utils.get_datetime(server.last_reported_at):
		return _ignored("stale report")

	return None


def _parsed(raw_body: bytes) -> dict | None:
	"""The report as an object, or None when the body is not one."""
	try:
		report = frappe.parse_json(raw_body.decode() or "{}")
	except UnicodeDecodeError:
		return None

	return report if isinstance(report, dict) else None


def _reported_at(report: dict):
	"""Return the source timestamp, or None when Atlas did not send a valid value. A time more than
	5 minutes ahead of Central is not valid: every later report would look older than it."""
	value = report.get("observed_at")
	if not isinstance(value, str) or not value.strip():
		return None
	try:
		reported_at = frappe.utils.get_datetime(value)
		is_ahead = reported_at > frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=5)
	except (TypeError, ValueError):
		return None

	return None if is_ahead else reported_at


def _atlas_server_for(region: str, virtual_machine: str | None) -> frappe._dict | None:
	"""The server record this report is about. Ownership comes from Central's own row,
	never from the report, and the region that signed the delivery scopes the lookup."""
	if not virtual_machine or not isinstance(virtual_machine, str):
		return None

	return frappe.db.get_value(
		"Virtual Machine",
		{"region": region, "atlas_vm_id": virtual_machine},
		["name", "status", "sleep_state", "last_reported_at", "atlas_host_id"],
		as_dict=True,
	)


def _verified_atlas_region(region: str | None, signature: str | None, raw_body: bytes) -> str:
	"""The region whose Atlas secret signed this delivery. `X-FC-Region` only selects which
	secret to check; it proves nothing on its own."""
	if not region or not signature:
		_reject("missing region or signature header")
	if frappe.db.get_value("Region", region, "status") in (None, "Disabled"):
		_reject(f"unknown or disabled region '{region}'")

	secrets = frappe.get_cached_doc("Region", region).get_accepted_webhook_secrets()
	if not secrets:
		_reject(f"no webhook secret for region '{region}'")
	if not any(_signature_matches(secret, raw_body, signature) for secret in secrets):
		_reject(f"signature mismatch for region '{region}'")

	return region


def _verified_cargo_region(region: str | None, signature: str | None, raw_body: bytes) -> str:
	"""The region whose Cargo secret signed this delivery. `X-FC-Region` only selects the
	secret; it proves nothing."""
	if not region or not signature:
		_reject("missing region or signature header")

	if frappe.db.get_value("Region", region, "cargo_status") != "Registered":
		_reject(f"unknown or unregistered Cargo region '{region}'")

	secret = get_decrypted_password("Region", region, "cargo_webhook_secret", raise_exception=False)
	if not secret:
		_reject(f"no webhook secret for Cargo region '{region}'")
	if not _signature_matches(secret, raw_body, signature):
		_reject(f"signature mismatch for Cargo region '{region}'")

	return region


def _signature_matches(secret: str, raw_body: bytes, signature: str) -> bool:
	"""Frappe's Webhook signs the exact bytes it sends: base64 of an HMAC-SHA256."""
	expected = base64.b64encode(hmac.new(secret.encode(), raw_body, hashlib.sha256).digest())
	# Bytes, not str: compare_digest raises TypeError on a non-ASCII string.
	return hmac.compare_digest(expected, signature.encode())


def _reject(reason: str) -> NoReturn:
	"""Log which check failed, at most once per caller per window, and answer every caller
	with the same sentence so none of them can probe for the reason."""
	_log_refusal(f"rejected:{frappe.local.request_ip}", "Rejected regional state report", reason)
	frappe.throw(_("Invalid signature."), frappe.PermissionError)


def _log_refusal(key: str, title: str, reason: str) -> None:
	"""Write one Error Log for `key` in 10 minutes."""
	logged_key = f"state-delivery:{key}"
	if frappe.cache.get_value(logged_key):
		return

	frappe.log_error(title=title, message=reason[:200])
	frappe.cache.set_value(logged_key, 1, expires_in_sec=10 * 60)


def _ignored(reason: str) -> dict:
	return {"queued": False, "ignored": reason}
