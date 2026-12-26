from __future__ import annotations

import json
from datetime import datetime
from typing import TYPE_CHECKING, Literal
from urllib.parse import quote, urlsplit

import frappe
import requests
from frappe import _
from frappe.monitor import get_trace_id

from central.errors import AtlasConnectionError, AtlasRejected, AtlasRequestUncertain, AtlasResourceGone
from central.iam import can, user_has_operator_bypass
from central.identity.doctype.team.tenant import validate_tenant_id
from central.sso import central_url, mint_atlas_token

if TYPE_CHECKING:
	from central.infrastructure.doctype.region.region import Region


# The tag that ties a region's Machine image to the Central snapshot it holds.
SNAPSHOT_TAG = "central_snapshot"
# Atlas and the region's host (Metal) refuse guest metadata beyond these limits.
# Atlas measures the whole map as compact JSON.
MAXIMUM_METADATA_ENTRIES = 16
MAXIMUM_METADATA_KEY_BYTES = 128
MAXIMUM_METADATA_BYTES = 48 * 1024
# The largest page that the Atlas list routes return.
HOST_PAGE_SIZE = 100
OFFLOAD_OFF_SETTINGS = {"deep_sleep_after_idle_seconds": 0, "coma_after_idle_seconds": 0}
SLEEP_OFF_SETTINGS = {"sleep_after_idle_seconds": 0, **OFFLOAD_OFF_SETTINGS}

ConsoleMode = Literal["ssh", "tty"]


class AtlasClient:
	"""Use the regional tenant API with explicit identity and mutation outcomes."""

	def __init__(self, instance: Region, tenant_id: int):
		if type(tenant_id) is not int:
			frappe.throw(_("The tenant ID must be a whole number."), AtlasConnectionError)

		if tenant_id == 0:
			if not user_has_operator_bypass():
				frappe.throw(_("Only an operator can use the system tenant."), frappe.PermissionError)
		else:
			validate_tenant_id(tenant_id)

		self.instance = instance
		self.tenant_id = tenant_id

	@classmethod
	def for_operator(cls, instance: Region) -> AtlasClient:
		"""1. Require the operator bypass before using the system tenant."""
		if not user_has_operator_bypass():
			frappe.throw(_("Only an operator can check regional configuration."), frappe.PermissionError)

		return cls(instance, 0)

	@classmethod
	def for_team(cls, instance: Region, team: str, capability: str = "server:view") -> AtlasClient:
		"""Resolve the regional tenant.

		1. Require server view access.
		2. Read the tenant ID from the authorized Team.
		"""
		if not can(frappe.session.user, team, capability):
			frappe.throw(_("You cannot view servers for this Team."), frappe.PermissionError)

		tenant_id = frappe.db.get_value("Team", team, "tenant_id")
		validate_tenant_id(tenant_id)

		return cls(instance, tenant_id)

	def _get(self, path: str, params: dict | None = None) -> dict:
		return self._request("GET", path, params=params)

	def create_vm(self, payload: dict) -> dict:
		"""Submit once. A lost reply must never trigger an automatic create retry."""
		self._validate_metadata(payload.get("metadata") or {})
		return self._request("POST", "virtual-machines", payload=payload)

	@staticmethod
	def _validate_metadata(metadata: dict[str, str]) -> None:
		"""Metal refuses a long key only after Atlas saved a draft machine."""
		if len(metadata) > MAXIMUM_METADATA_ENTRIES:
			frappe.throw(_("Guest metadata has more than {0} entries.").format(MAXIMUM_METADATA_ENTRIES))

		for key in metadata:
			if len(key.encode()) > MAXIMUM_METADATA_KEY_BYTES:
				frappe.throw(
					_("Guest metadata key {0} is longer than {1} bytes.").format(
						key, MAXIMUM_METADATA_KEY_BYTES
					)
				)
		if (
			len(json.dumps(metadata, ensure_ascii=False, separators=(",", ":")).encode())
			> MAXIMUM_METADATA_BYTES
		):
			frappe.throw(_("Guest metadata is larger than {0} bytes.").format(MAXIMUM_METADATA_BYTES))

	def get_vm(self, name: str) -> dict:
		return self._get(f"virtual-machines/{quote(name, safe='')}")

	def get_vm_metrics(self, name: str, start: datetime, end: datetime | None = None) -> dict:
		"""The host's samples of a VM from `start` to `end` or now, one every `sample_interval_seconds`.
		Atlas widens the interval as the window grows."""
		params = {"start": start.isoformat()}
		if end:
			params["end"] = end.isoformat()

		return self._get(f"virtual-machines/{quote(name, safe='')}/metrics", params)

	def list_vms(self, limit: int = 100, offset: int = 0, tags: dict[str, str] | None = None) -> list[dict]:
		"""One page of this tenant's servers, newest first. With `tags`, only servers that carry every pair."""
		params = {"offset": offset, "limit": limit}
		if tags:
			params["tag"] = ",".join(f"{key}:{value}" for key, value in tags.items())
		page = self._get("virtual-machines", params=params)
		items = page.get("items")
		if not isinstance(items, list):
			frappe.throw(_("Atlas returned an invalid server page."), AtlasConnectionError)

		return items

	def list_hosts(self) -> list[dict]:
		"""Every Metal host of the region, in title order."""
		hosts: list[dict] = []
		while True:
			page = self._get("hosts", params={"offset": len(hosts), "limit": HOST_PAGE_SIZE})
			items = page.get("items")
			if not isinstance(items, list):
				frappe.throw(_("Atlas returned an invalid host page."), AtlasConnectionError)
			hosts += items
			if not page.get("has_more"):
				return hosts

	def get_host_id(self, title: str) -> str:
		"""The ID of the region's Metal host named `title`."""
		hosts = self.list_hosts()
		for host in hosts:
			if host.get("title") == title:
				return host["id"]

		titles = ", ".join(host.get("title") or host.get("id") for host in hosts)
		frappe.throw(_("Atlas has no host named {0}. Its hosts are: {1}.").format(frappe.bold(title), titles))

	def grant_host_access(self, host_id: str, email: str, expires_at: datetime) -> dict:
		"""Open one host, or every host for `all`, to one person. A repeated grant moves the end time."""
		path = f"hosts/{quote(host_id, safe='')}/access/grant"
		return self._request("POST", path, payload={"email": email, "expires_at": expires_at.isoformat()})

	def revoke_host_access(self, host_id: str, email: str) -> None:
		"""Close one host, or every host for `all`, to one person. Revoking twice is safe."""
		self._request("POST", f"hosts/{quote(host_id, safe='')}/access/revoke", payload={"email": email})

	def close_sessions(self, email: str) -> None:
		"""End every live Warpgate session of one person in this region. Closing twice is safe."""
		self._request("POST", "warpgate/sessions/close", payload={"email": email})

	def vm_action(self, name: str, action: str) -> dict:
		path = f"virtual-machines/{quote(name, safe='')}"
		if action == "terminate":
			return self._request("DELETE", path)
		if action not in ("start", "stop", "restart"):
			frappe.throw(_("This server action is not supported."))

		return self._request("POST", f"{path}/actions/{action}")

	def set_rescue_mode(self, name: str, enabled: bool) -> dict:
		"""Select the image for the next cold boot without restarting the VM."""
		action = "enable-rescue-mode" if enabled else "disable-rescue-mode"
		return self._request("POST", f"virtual-machines/{quote(name, safe='')}/actions/{action}")

	def list_kernels(self, architecture: str) -> list[dict]:
		"""Every kernel of the region that a VM of `architecture` can boot, in title order."""
		kernels: list[dict] = []
		while True:
			params = {"architecture": architecture, "offset": len(kernels), "limit": HOST_PAGE_SIZE}
			page = self._get("kernels", params=params)
			items = page.get("items")
			if not isinstance(items, list):
				frappe.throw(_("Atlas returned an invalid kernel page."), AtlasConnectionError)
			kernels += items
			if not page.get("has_more"):
				return kernels

	def change_kernel(self, name: str, kernel_id: str) -> dict:
		"""Boot another kernel. Atlas restarts a running VM at once and refuses a stopped one."""
		return self._request(
			"POST",
			f"virtual-machines/{quote(name, safe='')}/actions/change-kernel",
			payload={"kernel_id": kernel_id},
		)

	def resize(self, name: str, cpu_millicores: int, memory_mib: int, disk_mib: int) -> dict:
		"""Set CPU, memory and disk in one call. Atlas takes a resource change only on a stopped
		VM, resizes it in place or moves it to a host that fits (reporting a `migrating` state
		meanwhile), never shrinks the disk, and keeps the sleep and CPU burst settings."""
		payload = {"cpu_millicores": cpu_millicores, "memory_mib": memory_mib, "disk_mib": disk_mib}
		return self._request(
			"POST", f"virtual-machines/{quote(name, safe='')}/actions/resize", payload=payload
		)

	def set_compute_settings(self, name: str, settings: dict[str, int | bool]) -> dict:
		"""Change sleep and CPU burst without resources. Atlas keeps every omitted resize field,
		so this works in any VM state."""
		return self._request(
			"POST", f"virtual-machines/{quote(name, safe='')}/actions/resize", payload=settings
		)

	def update_disk(self, name: str, disk_mib: int) -> dict:
		"""Grow the disk online, without stopping the VM. Atlas refuses a smaller size."""
		return self._request(
			"PATCH", f"virtual-machines/{quote(name, safe='')}/disk", payload={"disk_mib": disk_mib}
		)

	def replace_vm_ssh_keys(self, name: str, public_keys: list[str]) -> dict:
		"""Replace the full authorized key list on one regional VM."""
		return self._request(
			"PUT",
			f"virtual-machines/{quote(name, safe='')}/ssh-keys",
			payload={"ssh_keys": public_keys},
		)

	def replace_vm_metadata(self, name: str, metadata: dict[str, str]) -> dict:
		"""Replace the whole guest metadata map. Atlas removes each key that is not sent, and
		refuses a server that migrates or is in rescue mode."""
		self._validate_metadata(metadata)
		return self._request(
			"PUT", f"virtual-machines/{quote(name, safe='')}/metadata", payload={"metadata": metadata}
		)

	def update_network(self, name: str, payload: dict) -> dict:
		"""Change network settings. Atlas replaces each firewall field it gets and keeps the rest."""
		return self._request("PATCH", f"virtual-machines/{quote(name, safe='')}/network", payload=payload)

	def attach_public_ip(self, name: str, version: int) -> dict:
		"""Attach a public address from the region's pool. Atlas attaches it after the reply."""
		return self._request(
			"PUT",
			f"virtual-machines/{quote(name, safe='')}/public-ipv{version}",
			payload={"public_ip": "auto"},
		)

	def detach_public_ip(self, name: str, version: int) -> dict:
		"""Detach the public address. An address from the pool goes back to it."""
		return self._request("DELETE", f"virtual-machines/{quote(name, safe='')}/public-ipv{version}")

	def set_termination_protection(self, name: str, enabled: bool) -> dict:
		"""Turn termination protection on or off. Atlas refuses to delete a protected VM."""
		return self._request(
			"PATCH",
			f"virtual-machines/{quote(name, safe='')}/termination-protection",
			payload={"enabled": enabled},
		)

	def get_console_url(self, name: str, mode: ConsoleMode) -> str:
		"""Return the Atlas console page for a single-use token. The token expires in 30 seconds.

		The token goes in the URL fragment, so the browser never sends it to a server."""
		response = self._request(
			"POST",
			f"virtual-machines/{quote(name, safe='')}/actions/console-token",
			payload={"mode": mode},
		)
		token = response.get("token")
		if not isinstance(token, str) or not token:
			frappe.throw(_("Atlas returned an invalid console token."), AtlasConnectionError)

		base_url, _region_id = self._configuration()

		return f"{base_url}/vm_console#token={quote(token, safe='')}"

	def create_investigation(self, problem: str, context: dict | None, requested_by: str | None) -> dict:
		"""Hand a problem to the region's read-only investigator. Atlas works on it in the background."""
		payload = {"problem": problem, "context": context, "requested_by": requested_by}
		return self._request("POST", "investigations", payload=payload)

	def get_investigation(self, investigation_id: str) -> dict:
		"""The status, report, and scrubbed tool log of one investigation."""
		return self._get(f"investigations/{quote(investigation_id, safe='')}")

	def check_connection(self) -> None:
		response = self._get("images", params={"limit": 1})
		if not isinstance(response.get("items"), list) or type(response.get("has_more")) is not bool:
			frappe.throw(_("Atlas returned an invalid image list."), AtlasConnectionError)

	def configure_webhooks(self, webhook_secret: str) -> None:
		"""Point this region's virtual-machine-state webhook deliveries at Central's
		receiver. Separate from `check_connection`: this mutates Atlas's configuration,
		it does not just read from it."""
		central_id = frappe.get_single_value("Central Settings", "central_id")
		payload = {
			"request_url": f"{central_url()}/api/method/central.api.state_delivery.receive",
			"webhook_secret": webhook_secret,
			"enabled": True,
			"central_id": central_id or 1,
		}
		self._request("PUT", "webhooks", payload=payload)

	def get_image(self, image_id: str) -> dict:
		if not image_id:
			frappe.throw(_("An Atlas image ID is required."), AtlasConnectionError)

		image = self._get(f"images/{quote(image_id, safe='')}")
		if image.get("id") != image_id:
			frappe.throw(_("Atlas returned a different image."), AtlasConnectionError)

		return image

	def create_snapshot(self, vm_id: str, title: str, snapshot: str) -> dict:
		"""Image the VM disk into a tenant Machine image, tagged with Central's snapshot name.
		The image stays pending until the region finishes it, and the region sends no
		event, so the caller reads it back."""
		return self._request(
			"POST",
			f"virtual-machines/{quote(vm_id, safe='')}/actions/snapshot",
			payload={"title": title, "image_type": "machine", "tags": {SNAPSHOT_TAG: snapshot}},
		)

	def find_snapshot_image(self, snapshot: str) -> dict | None:
		"""The Machine image tagged with Central's snapshot name, or None when the region has none."""
		page = self._get("images", params={"image_type": "machine", "tag": f"{SNAPSHOT_TAG}:{snapshot}"})
		items = page.get("items")
		if not isinstance(items, list):
			frappe.throw(_("Atlas returned an invalid image page."), AtlasConnectionError)

		return items[0] if items else None

	def get_machine_image(self, image_id: str) -> dict:
		"""One of this tenant's Machine images. A shared System image is refused."""
		image = self.get_image(image_id)
		if image.get("image_type") != "machine" or image.get("tenant_id") != self.tenant_id:
			frappe.throw(_("Atlas returned an image of another kind or tenant."), AtlasConnectionError)

		return image

	def delete_image(self, image_id: str) -> None:
		"""Retire a Machine image. The region removes its stored data later."""
		self._request("DELETE", f"images/{quote(image_id, safe='')}")

	def list_system_images(self, tags: dict[str, str], offset: int = 0) -> dict:
		"""Return one regional page, preserving pagination after availability filtering."""
		if type(offset) is not int or offset < 0:
			frappe.throw(_("Image offset must be a nonnegative whole number."))

		params = {
			"image_type": "system",
			"tag": ",".join(f"{key}:{value}" for key, value in tags.items()),
			"offset": offset,
			"limit": 100,
		}
		page = self._get("images", params=params)
		self._validate_image_page(page, offset)
		images = [self.read_system_image(image, tags) for image in page["items"]]

		return {
			"items": [image for image in images if image["enabled"] and image["status"] == "available"],
			"next_offset": offset + page["limit"] if page["has_more"] else None,
		}

	def _validate_image_page(self, page: dict, offset: int) -> None:
		valid = (
			isinstance(page.get("items"), list)
			and type(page.get("has_more")) is bool
			and type(page.get("offset")) is int
			and page["offset"] == offset
			and type(page.get("limit")) is int
			and 1 <= page["limit"] <= 100
		)
		if not valid or len(page["items"]) > page["limit"] or (page["has_more"] and not page["items"]):
			frappe.throw(_("Atlas returned an invalid image page."), AtlasConnectionError)

	def read_system_image(self, image: dict, required_tags: dict[str, str]) -> dict:
		if not isinstance(image, dict):
			frappe.throw(_("Atlas returned invalid image metadata."), AtlasConnectionError)

		tags = image.get("tags")
		valid = (
			image.get("image_type") == "system"
			and isinstance(tags, dict)
			and all(isinstance(key, str) and isinstance(value, str) for key, value in tags.items())
			and all(tags.get(key) == value for key, value in required_tags.items())
		)
		if not valid:
			frappe.throw(_("Atlas returned an image outside the requested offering."), AtlasConnectionError)

		for field in ("id", "title", "architecture", "status"):
			if not isinstance(image.get(field), str) or not image[field]:
				frappe.throw(_("Atlas returned incomplete image metadata."), AtlasConnectionError)

		if (
			type(image.get("enabled")) is not bool
			or type(image.get("rootfs_size_mib")) is not int
			or image["rootfs_size_mib"] < 0
			or (image["status"] == "available" and image["rootfs_size_mib"] == 0)
			# Build time is what separates two builds of the same Frappe version.
			or type(image.get("created_at")) is not int
			or image["created_at"] <= 0
		):
			frappe.throw(
				_("Atlas returned invalid image availability, disk size, or build time."),
				AtlasConnectionError,
			)

		return {
			field: image.get(field)
			for field in (
				"id",
				"title",
				"architecture",
				"status",
				"enabled",
				"rootfs_size_mib",
				"created_at",
				"tags",
			)
		}

	def _request(
		self, method: str, path: str, params: dict | None = None, payload: dict | None = None
	) -> dict:
		base_url, region_id = self._configuration()
		try:
			token = mint_atlas_token(region_id)
		except frappe.ValidationError as error:
			frappe.throw(str(error), AtlasConnectionError)

		headers = {
			"Authorization": f"Bearer {token}",
			"X-Tenant-ID": str(self.tenant_id),
			# Atlas logs under the same trace ID as Central's Error Log. Requests drops it when None.
			"X-Frappe-Request-Id": get_trace_id(),
			"Accept": "application/json",
		}

		try:
			response = requests.request(
				method,
				f"{base_url}/api/atlas/{path}",
				headers=headers,
				params=params,
				json=payload,
				timeout=(5, 20),
				allow_redirects=False,
			)
		except requests.RequestException:
			if method != "GET":
				raise AtlasRequestUncertain(
					_("Atlas may have accepted the request. Do not repeat it until its result is confirmed.")
				)
			frappe.throw(
				_("Atlas could not be reached. Check the regional URL and network."), AtlasConnectionError
			)

		return self._read_response(response, method)

	def _configuration(self) -> tuple[str, int]:
		if self.instance.status == "Disabled":
			frappe.throw(_("This Atlas region is disabled."), AtlasConnectionError)

		region_id = self.instance.get_atlas_region_id()
		base_url = (self.instance.base_url or "").rstrip("/")
		self._validate_url(base_url)

		return base_url, region_id

	def _validate_url(self, base_url: str) -> None:
		try:
			parsed = urlsplit(base_url)
		except ValueError:
			frappe.throw(_("Enter a valid Atlas base URL."), AtlasConnectionError)

		if not parsed.hostname or any((parsed.username, parsed.password, parsed.query, parsed.fragment)):
			frappe.throw(
				_("Enter an Atlas base URL without credentials, a query, or a fragment."),
				AtlasConnectionError,
			)

		local_host = parsed.hostname in ("localhost", "127.0.0.1", "::1") or parsed.hostname.endswith(
			".localhost"
		)
		local_http = frappe.conf.developer_mode and local_host and parsed.scheme == "http"
		if parsed.scheme != "https" and not local_http:
			frappe.throw(_("Atlas requires HTTPS except for local development hosts."), AtlasConnectionError)

	def _error_message(self, response: requests.Response) -> str | None:
		"""The `error.message` an Atlas error body carries, escaped and bounded, or None."""
		message = self._error_field(response, "message")
		return frappe.utils.escape_html(message[:1000]) if message else None

	def _error_field(self, response: requests.Response, field: str) -> str | None:
		try:
			error = response.json().get("error", {})
		except (ValueError, AttributeError):
			return None

		value = error.get(field) if isinstance(error, dict) else None

		return value if isinstance(value, str) else None

	def _read_response(self, response: requests.Response, method: str = "GET") -> dict:
		if response.status_code in (401, 403):
			frappe.throw(
				_("Atlas rejected Central authentication. Check the region ID and trusted key."),
				AtlasConnectionError,
			)

		# A proxy or a wrong address also answers 404. Only Atlas's own error says the resource is gone.
		if response.status_code == 404 and self._error_field(response, "code") == "not_found":
			raise AtlasResourceGone(_("The regional resource was not found."))

		# A 503 that names why is a definite refusal, not an uncertain outcome. The reason is
		# retained for Desk diagnostics and translated at the customer API boundary.
		if response.status_code == 503:
			reason = self._error_message(response)
			if reason:
				raise AtlasRejected(reason, self._error_field(response, "code"))

		if method != "GET" and response.status_code >= 500:
			raise AtlasRequestUncertain(_("Atlas could not confirm the operation result."))

		if response.status_code not in (200, 201, 202, 204):
			error_type = (
				AtlasRejected
				if method != "GET" and 400 <= response.status_code < 500
				else AtlasConnectionError
			)
			if method != "GET" and response.status_code < 400:
				error_type = AtlasRequestUncertain

			message = self._error_message(response) or _(
				"Atlas returned HTTP {0} for the regional request."
			).format(response.status_code)
			if error_type is AtlasRejected:
				raise AtlasRejected(message, self._error_field(response, "code"))
			raise error_type(message)

		if response.status_code == 204:
			return {}

		try:
			data = response.json()
		except requests.exceptions.JSONDecodeError:
			raise (AtlasRequestUncertain if method != "GET" else AtlasConnectionError)(
				_("Atlas returned an invalid JSON response.")
			)

		if not isinstance(data, dict):
			raise (AtlasRequestUncertain if method != "GET" else AtlasConnectionError)(
				_("Atlas returned an invalid response document.")
			)

		return data
