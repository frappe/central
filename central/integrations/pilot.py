from __future__ import annotations

import json
import time
from collections.abc import Callable
from contextlib import suppress
from urllib.parse import quote, urlparse

import dns.resolver
import frappe
import requests
from dns.exception import DNSException
from frappe import _
from frappe.utils.caching import redis_cache

from central.api.jwks import jwks_document
from central.api.pilot import get_telemetry_base_url
from central.billing.catalog.trials import is_trial_plan
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.infrastructure.doctype.user_mail_account.user_mail_account import UserMailAccount
from central.integrations.limited_request import send_limited_request
from central.integrations.object_storage import ObjectStorageClient, ObjectStorageNotFound
from central.services.doctype.ai_trial_key.ai_trial_key import AITrialKey
from central.services.doctype.team_service.team_service import (
	get_server_bucket_name,
	get_storage_endpoint_url,
)
from central.sso import central_url, jwks_url, mint_bench_api_token, mint_site_login

PILOT_TASK_TIMEOUT_SECONDS = 35
# Pilot can take most of the task timeout to start its reply. The rest is for the reply itself.
PILOT_TOTAL_SECONDS = 60
# The largest replies are a page of 5000 log lines and 5000 query rows, 1 to 2 MiB with normal
# lines. Settings, tasks, apps and backups stay below 200 KiB.
PILOT_REPLY_BYTES = 5 * 1024 * 1024
# Metal caps each guest metadata value at 1 KiB. Not checked before a creation: unconfirmed
# against Metal, and a value this size would already have failed the mail settings. The test on
# the trial metadata holds pilot-common-site-config under it.
METADATA_VALUE_BYTES = 1024
# Minting a session can start a cold Frappe process on the machine. Central waits long
# enough for that process rather than discarding a session the machine creates later.
SITE_LOGIN_TIMEOUT_SECONDS = 120
# A ping to a booting machine hangs until it times out, and the signup poll waits on it. A short
# timeout lets the next poll retry instead.
SITE_PING_TIMEOUT_SECONDS = (0.5, 1.5)
SITE_PING_TOTAL_SECONDS = 3
# A ping answers in about 20 bytes. A larger page is not a ping.
SITE_PING_REPLY_BYTES = 4 * 1024
# A server that a resize just started needs some minutes before its pilot answers.
PILOT_WAKE_DELAYS_SECONDS = (5, 10, 20, 40, 60, 60, 60)
# The regional proxy answers 502 or 503 for a server until its Pilot starts.
PILOT_STARTING_STATUS_CODES = (502, 503)
USAGE_ALERT_LIMIT_FIELDS = ("cpu_usage_limit", "memory_usage_limit", "disk_space_limit")
# An alert above this fires with no room left to act.
USAGE_ALERT_LIMIT_MAXIMUM = 95


def get_bootstrap_metadata(action) -> dict[str, str]:
	"""Mint the credential for a Pilot creation and return its guest metadata values."""
	# A Pilot seeded with an empty key set could never verify a Central login.
	initial_jwks = jwks_document()
	if not initial_jwks["keys"]:
		frappe.throw(_("Initialize the Pilot signing key in Central SSO Settings before creating a server."))

	credential = f"pilot-{action.name}"
	token = PilotCredential.mint(action.team, credential, audience_id=credential)
	action.db_set("credential", credential)
	bootstrap = {
		"central_endpoint": central_url(),
		"central_auth_token": token,
		"jwks_url": jwks_url(),
		"jwks_audience_id": credential,
		# The keys travel with the credential, so the first token needs no fetch and a boot
		# before Central is reachable still verifies.
		"initial_jwks_cache": initial_jwks,
	}

	# Each value stays under METADATA_VALUE_BYTES. Pilot merges pilot-common-config into
	# common_config.toml and pilot-common-site-config into common_site_config.json at bootstrap.
	metadata = {"pilot-central": json.dumps(bootstrap)}
	# The server uses these addresses while its own DNS does not work yet.
	with suppress(DNSException):
		host = urlparse(central_url()).hostname
		metadata["pilot-central-address"] = json.dumps({"host": host, "ipv4": get_ipv4_addresses(host)})
	# Frappe's Pulse telemetry files a site's events under `fc_team`, so the events of a
	# product on this server join the team's signup funnel in Central.
	common_site_config = frappe.get_cached_doc("Central Settings").get_common_site_config() | {
		"fc_team": action.team
	}
	if mailbox := UserMailAccount.assign(action):
		common_site_config |= mailbox.get_site_config()
	# A free trial boots with a Grove key, from the pool or minted now: AI works before the team holds any key.
	if trial_key := AITrialKey.assign(action):
		common_site_config |= trial_key.get_site_config()
	metadata["pilot-common-site-config"] = json.dumps(common_site_config)

	common_config = {}
	if action.requested_by:
		if email := frappe.db.get_value("User", action.requested_by, "email"):
			common_config["letsencrypt"] = {"email": email}
	try:
		common_config["telemetry"] = get_telemetry_configuration(action)
	except Exception:
		action.record_diagnostic(frappe.get_traceback(), "Pilot telemetry configuration failed")
	if common_config:
		metadata["pilot-common-config"] = json.dumps(common_config)

	# Pilot merges pilot-config into bench.toml, whose [s3] section holds its backup bucket.
	if bucket := get_bundled_bucket(action):
		metadata["pilot-config"] = json.dumps({"s3": bucket})

	return metadata


@redis_cache(ttl=60 * 60)
def get_ipv4_addresses(host: str) -> list[str]:
	"""Every IPv4 address of the host in DNS. A failed lookup raises, so the cache never holds one."""
	return sorted(record.address for record in dns.resolver.resolve(host, "A", lifetime=2))


def get_bundled_bucket(action) -> dict | None:
	"""The [s3] settings when the selected paid plan bundles remote storage."""
	plan = action.get_configuration().plan
	if is_trial_plan(plan) or not plan_includes_storage(plan):
		return None

	return create_bundled_bucket(action.team, action.region, action.server_id)


def plan_includes_storage(plan: str | None) -> bool:
	"""Whether a preset plan bundles a positive remote-storage allowance."""
	if not plan:
		return False

	return bool(
		frappe.db.exists(
			"Plan Includes",
			{
				"parenttype": "Plan",
				"parent": plan,
				"resource_type": "Storage",
				"quantity": [">", 0],
			},
		)
	)


def create_bundled_bucket(team: str, region: str, server: str) -> dict | None:
	"""Create the server's uncapped backup bucket; what it holds above the plan's storage is billed."""
	endpoint_url = get_storage_endpoint_url(region)
	client = ObjectStorageClient.from_region(region)
	name = get_server_bucket_name(team, region, server)
	# Cargo returns credentials only on creation, so a bucket left by an earlier attempt is replaced.
	# Garage refuses to delete a bucket that holds objects, so a bucket with backups stays.
	try:
		client.delete_bucket(name)
	except ObjectStorageNotFound:
		pass
	receipt = client.create_bucket(name, tags={"team": team, "server": server, "bundled": "1"})
	credentials = receipt["credentials"]

	return {
		"access_key": credentials["access_key"],
		"secret_key": credentials["secret_access_key"],
		"bucket": name,
		# Pilot signs path-style requests for any provider but AWS, which Garage needs.
		"provider": "garage",
		"region": region,
		"endpoint_url": endpoint_url,
	}


def attach_bundled_bucket(server: str) -> None:
	"""Give a server that moved off its trial plan its backup bucket, through Pilot's settings."""
	document = frappe.get_doc("Virtual Machine", server)
	try:
		bucket = create_bundled_bucket(document.team, document.region, document.name)
		if bucket:
			write_pilot_when_awake(server, "PATCH", "/api/v1/settings", {"s3": bucket})
	# This job is the worker boundary, so the failure stays on the server for the operator.
	except Exception:
		document.log_error(title=f"Backup bucket attach failed: {server}")
		document.add_comment("Info", _("Central could not attach the backup bucket to this server."))


def delete_bundled_bucket(action: str) -> None:
	"""Delete the bucket of a Pilot creation that failed before it got a server."""
	# The dispatch holds this lock, so a retry cannot create the bucket while it is deleted.
	with frappe.cache.lock(f"server-provisioning:{action}", timeout=60, blocking_timeout=60):
		request = frappe.get_doc("Resource Action", action)
		if request.server or request.status not in ("Failed", "Timed Out"):
			return
		if not plan_includes_storage(request.get_configuration().plan):
			return

		name = get_server_bucket_name(request.team, request.region, request.server_id)
		try:
			ObjectStorageClient.from_region(request.region).delete_bucket(name)
		except ObjectStorageNotFound:
			pass


def get_usage_alert_limits(server: str) -> dict[str, int]:
	"""Read the usage alert percentages that a server's Pilot holds."""
	settings = read_pilot(server, "/api/v1/settings")

	return {key: settings["resource_limits"][key] for key in USAGE_ALERT_LIMIT_FIELDS}


def set_usage_alert_limits(server: str, limits: dict[str, int]) -> None:
	"""Set the usage alert percentages that a server's Pilot holds."""
	write_pilot(server, "PATCH", "/api/v1/settings", {"resource_limits": limits})


def get_telemetry_configuration(action) -> dict:
	"""The region's Datum. The token names the Atlas VM, which does not exist yet, so Pilot
	fetches it from `datum_token` once Atlas binds the VM."""
	endpoint = get_telemetry_base_url(action.region)
	if not endpoint:
		frappe.throw(frappe._("Region {0} has no telemetry host yet.").format(action.region))

	return {"endpoint": endpoint}


class PilotLoginPending(Exception):
	"""Pilot has not accepted Central authentication for a site login yet."""


def fetch_site_login_url(
	gateway_url: str,
	audience_id: str,
	site: str,
	user: str | None = None,
	full_name: str | None = None,
) -> str | None:
	"""Relay a Central-signed site assertion to the bench's login endpoint and return the desk
	URL it mints (a fresh local session) for `user`, or Administrator. A 401 while Pilot finishes
	starting, a rate limit, and a busy or unreachable machine are retryable. A 404 means the bench
	has no site by that name. Other failures return None and are logged so a consistently-failing
	bench or Central is diagnosable."""
	try:
		token = mint_site_login(audience_id, site, user, full_name)
		response = send_limited_request(
			"POST",
			f"{_gateway_url(gateway_url)}/api/v1/sites/{site}/login",
			headers={"Authorization": f"Bearer {token}"},
			timeout=SITE_LOGIN_TIMEOUT_SECONDS,
			total_seconds=SITE_LOGIN_TIMEOUT_SECONDS,
			maximum_bytes=PILOT_REPLY_BYTES,
		)
		# A small machine can time out the login it mints while it is busy. Minting again only
		# starts another session, so these are safe to retry.
		if response.status_code in (401, 429) or response.status_code >= 500:
			raise PilotLoginPending
		if response.status_code == 404:
			return None
		response.raise_for_status()
		payload = response.json()
		url = payload.get("url") if isinstance(payload, dict) else None
	except PilotLoginPending:
		raise
	except (requests.ConnectionError, requests.Timeout):
		raise PilotLoginPending from None
	except Exception:  # minting (signing key / DB / encode) must also fall back, not 500
		frappe.log_error(
			title=f"Site login relay failed: {site}",
			message=f"{gateway_url}: {frappe.get_traceback(with_context=True)}",
		)
		return None
	if not isinstance(url, str) or not url:
		frappe.log_error(
			title=f"Site login relay returned no URL: {site}",
			message=f"{gateway_url}: {response.text[:2000]}",
		)
		return None

	return url


def is_site_reachable(url: str) -> bool:
	"""Whether a site answers on its public address.

	The image ships the site already built, so nothing is being provisioned: the question
	is only whether the machine is awake and its route is live."""
	try:
		response = send_limited_request(
			"GET",
			f"{url}/api/method/ping",
			timeout=SITE_PING_TIMEOUT_SECONDS,
			total_seconds=SITE_PING_TOTAL_SECONDS,
			maximum_bytes=SITE_PING_REPLY_BYTES,
		)
	except requests.RequestException:
		return False

	return response.ok and "pong" in response.text


def is_pilot_reachable(gateway_url: str) -> bool:
	"""Whether a server's Pilot answers its health check. A server reports Running when it boots,
	some time before Pilot starts, and the proxy returns 502 until then."""
	try:
		response = send_limited_request(
			"GET",
			f"{gateway_url}/api/v1/health",
			timeout=SITE_PING_TIMEOUT_SECONDS,
			total_seconds=SITE_PING_TOTAL_SECONDS,
			maximum_bytes=0,
		)
	except requests.RequestException:
		return False

	return response.ok


def is_pilot_starting_error(exception: Exception) -> bool:
	"""Whether the regional proxy refused a request because the server's Pilot has not started yet."""
	response = exception.response if isinstance(exception, requests.HTTPError) else None
	return response is not None and response.status_code in PILOT_STARTING_STATUS_CODES


def rename_admin_domain(server: str, base_url: str | None = None, tls: bool = True) -> dict:
	"""Ask a server's pilot to serve its admin UI at the proxy hostname Central expects.

	`base_url` reaches the pilot when its current admin hostname differs from the expected one.
	Pilot queues the change as a task and returns it."""
	expected = _expected_gateway_url(frappe.get_doc("Virtual Machine", server))
	payload = {"domain": urlparse(expected).hostname, "tls": tls}

	return _request_pilot("POST", server, base_url or expected, "/api/v1/settings/admin-domain", payload)


def rename_site(
	server: str,
	site: str,
	new_name: str,
	keep_old_hostname: bool = True,
	make_primary: bool = False,
	base_url: str | None = None,
) -> dict:
	"""Ask a server's pilot to rename one of its sites. Pilot queues the rename as a task.
	`make_primary` makes the new name the site's `host_name`, so its links use it."""
	base_url = base_url or _expected_gateway_url(frappe.get_doc("Virtual Machine", server))
	payload = {"new_name": new_name, "keep_old_hostname": keep_old_hostname, "make_primary": make_primary}

	return _request_pilot(
		"POST", server, base_url, f"/api/v1/sites/{quote(site, safe='')}/actions/rename", payload
	)


def find_rename_task(server: str, new_name: str) -> dict | None:
	"""The latest Pilot task that renames a site to `new_name`, or None when there is none or it failed."""
	for task in read_pilot(server, "/api/v1/tasks"):
		if task["command"] == "rename-site" and task["args"].get("new_name") == new_name:
			return None if task["status"] in ("failed", "killed") else task

	return None


def get_site_apps(server: str, site_names: list[str]) -> tuple[str, list[str]]:
	"""The bench's name for the site, and the apps active on it."""
	base_url = _expected_gateway_url(frappe.get_doc("Virtual Machine", server))
	site, result = call_pilot_site(
		site_names, lambda site: _request_pilot("GET", server, base_url, f"/api/v1/sites/{site}/apps")
	)
	return site, [app["name"] for app in result.get("apps", [])]


def call_pilot_site[T](site_names: list[str], request: Callable[[str], T]) -> tuple[str, T]:
	"""Run `request` with the URL-quoted site name, and return the name that answered with the
	result. The bench may know the site by any of `site_names`, so each is tried in order."""
	for site in site_names:
		try:
			return site, request(quote(site, safe=""))
		except requests.HTTPError as error:
			# Before its rename lands, the bench knows the site only by its image name.
			if error.response is not None and error.response.status_code == 404 and site != site_names[-1]:
				continue
			raise

	frappe.throw(_("The site has no name that its server knows."))


def update_site_configuration(server: str, site_names: list[str], values: dict) -> None:
	"""Merge `values` into the site's config, as the bench. A None value removes the key. A sleeping
	server wakes."""
	call_pilot_site(
		site_names,
		lambda site: write_pilot_when_awake(server, "PATCH", f"/api/v1/sites/{site}/configuration", values),
	)


def update_common_site_configuration(server: str, values: dict) -> None:
	"""Merge `values` into the common site config of the server's bench, which every site on it
	reads. A None value removes the key. Waits out a pilot that is still starting."""
	write_pilot_when_awake(server, "PATCH", "/api/v1/settings/common-site-config", values)


def queue_site_backup(server: str, site_names: list[str]) -> str:
	"""Queue a backup of the site with its files, as the bench, which a free trial's lock does not
	refuse. Returns the Pilot task. A sleeping server wakes."""
	_site, task = call_pilot_site(
		site_names, lambda site: write_pilot_when_awake(server, "POST", f"/api/v1/sites/{site}/backups")
	)
	return task["task_id"]


def get_latest_site_backup(server: str, site_names: list[str]) -> dict | None:
	"""The site's newest backup with its files, or None."""
	_site, backups = call_pilot_site(
		site_names, lambda site: read_pilot(server, f"/api/v1/sites/{site}/backups", {"limit": 1})
	)
	return backups[0] if backups else None


def open_site_backup_file(
	server: str,
	site_names: list[str],
	timestamp: str,
	file_id: str,
	resume: dict[str, str] | None = None,
	stream: bool = True,
) -> requests.Response:
	"""One backup file of the site from the bench, as a stream of any size that the caller closes.
	`resume` holds the Range and If-Range headers of a resumed download, which Pilot answers with
	206. Without `stream`, the file is read here, within the limits of a normal reply."""
	base_url = _expected_gateway_url(frappe.get_doc("Virtual Machine", server))
	backup = f"{quote(timestamp, safe='')}/files/{quote(file_id, safe='')}"
	_site, response = call_pilot_site(
		site_names,
		lambda site: _send_pilot_request(
			"GET",
			server,
			base_url,
			f"/api/v1/sites/{site}/backups/{backup}/content",
			stream=stream,
			headers=resume,
		),
	)
	return response


def install_site_app(server: str, site: str, app: str) -> dict:
	"""Ask a server's pilot to install a marketplace app on one of its sites. Pilot queues a task."""
	base_url = _expected_gateway_url(frappe.get_doc("Virtual Machine", server))
	task = _request_pilot(
		"POST", server, base_url, f"/api/v1/sites/{quote(site, safe='')}/apps", {"app": app}
	)

	# An app that was installed and disabled is enabled at once, with no task.
	return {"site": site, "task_id": task.get("task_id"), "status": task.get("status") or "success"}


def get_site_task(server: str, site: str, task_id: str) -> dict:
	"""Read a task that a server's pilot runs for one of its sites."""
	base_url = _expected_gateway_url(frappe.get_doc("Virtual Machine", server))
	path = f"/api/v1/sites/{quote(site, safe='')}/tasks/{quote(task_id, safe='')}"
	return _request_pilot("GET", server, base_url, path)


def get_task(server: str, task_id: str) -> dict:
	"""Read a bench task even after its site's directory has moved."""
	base_url = _expected_gateway_url(frappe.get_doc("Virtual Machine", server))
	task = _request_pilot("GET", server, base_url, f"/api/v1/tasks/{quote(task_id, safe='')}")
	if not isinstance(task, dict) or task.get("task_id") != task_id:
		raise ValueError("Pilot returned a different task.")
	if task.get("status") not in {"queued", "running", "success", "failed", "killed"}:
		raise ValueError("Pilot returned an invalid task status.")
	return task


def _expected_gateway_url(server) -> str:
	url = frappe.get_cached_doc("Region", server.region).get_vm_gateway_url(server.ipv6_address)
	if not url:
		frappe.throw(frappe._("Server {0} has no proxy hostname.").format(server.name))

	return url


def read_pilot(server: str, path: str, params: dict | None = None) -> dict | list | str:
	"""Read a path of a server's pilot Admin API. A plain text response, such as task output, stays text."""
	base_url = _expected_gateway_url(frappe.get_doc("Virtual Machine", server))
	return _request_pilot("GET", server, base_url, path, params=params)


def write_pilot(server: str, method: str, path: str, payload: dict | None = None) -> dict | list | str:
	"""Run a POST, PUT, or PATCH on a path of a server's pilot Admin API."""
	base_url = _expected_gateway_url(frappe.get_doc("Virtual Machine", server))
	return _request_pilot(method, server, base_url, path, payload=payload)


def write_pilot_when_awake(
	server: str, method: str, path: str, payload: dict | None = None
) -> dict | list | str:
	"""Run `write_pilot`, and wait out a pilot that is still starting. Use it only for a write that
	is safe to repeat."""
	return call_when_awake(lambda: write_pilot(server, method, path, payload))


def call_when_awake(call: Callable):
	"""Run `call`, which asks a server's pilot, and repeat it while that pilot is still starting."""
	for delay in PILOT_WAKE_DELAYS_SECONDS:
		try:
			return call()
		except (requests.ConnectionError, requests.Timeout):
			pass
		except requests.HTTPError as error:
			if not is_pilot_starting(error.response):
				raise
		time.sleep(delay)

	return call()


def is_pilot_starting(response: requests.Response | None) -> bool:
	"""Whether a refusal comes from a pilot that has not started: the proxy has no backend yet, or
	Pilot does not accept Central authentication yet."""
	return response is not None and (response.status_code == 401 or response.status_code >= 500)


def _request_pilot(
	method: str,
	server: str,
	base_url: str,
	path: str,
	payload: dict | None = None,
	params: dict | None = None,
) -> dict | list | str:
	"""Call a server's pilot as the bench, with a token for its own audience."""
	response = _send_pilot_request(method, server, base_url, path, payload, params)
	if response.headers.get("Content-Type", "").startswith("text/plain"):
		return response.text
	return response.json()


def _send_pilot_request(
	method: str,
	server: str,
	base_url: str,
	path: str,
	payload: dict | None = None,
	params: dict | None = None,
	stream: bool = False,
	headers: dict[str, str] | None = None,
) -> requests.Response:
	"""Send one request to a server's pilot as the bench. Raises on an error status, and on a reply
	that is too large or too slow. Only the body of a `stream` has no limit."""
	audience_id = frappe.db.get_value(
		"Pilot Credential", {"server": server, "status": "Active"}, "audience_id"
	)
	if not audience_id:
		frappe.throw(frappe._("Server {0} has no enrolled pilot.").format(server))

	response = send_limited_request(
		method,
		f"{_gateway_url(base_url)}{path}",
		headers={**(headers or {}), "Authorization": f"Bearer {mint_bench_api_token(audience_id)}"},
		json=payload,
		params=params,
		timeout=PILOT_TASK_TIMEOUT_SECONDS,
		total_seconds=PILOT_TOTAL_SECONDS,
		maximum_bytes=None if stream else PILOT_REPLY_BYTES,
	)
	response.raise_for_status()
	return response


def _gateway_url(value: str) -> str:
	parsed = urlparse(value)
	if parsed.scheme not in {"http", "https"} or not parsed.netloc:
		frappe.throw(_("The Pilot gateway URL is not valid."))

	return value.rstrip("/")
