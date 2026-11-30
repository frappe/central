from __future__ import annotations

from typing import TYPE_CHECKING

import frappe
import requests
from frappe import _

from central.errors import SuiteCloudError

if TYPE_CHECKING:
	from central.infrastructure.doctype.frappemail_service.frappemail_service import FrappeMailService

API_PATH = "/api/v2/method/suite_cloud.api."
TIMEOUT_SECONDS = (5, 60)
NOT_FOUND = "DoesNotExistError"


class SuiteCloudClient:
	"""Calls Suite Cloud's tenant API as the Suite Tenant of one FrappeMail Service. The tenant
	reaches only its own domains and accounts."""

	def __init__(self, service: FrappeMailService):
		self.base_url = (service.suite_cloud_url or "").rstrip("/")
		self.tenant_id = service.tenant_id
		self.tenant_secret = service.get_password("tenant_secret", raise_exception=False)
		if not (self.base_url and self.tenant_id and self.tenant_secret):
			frappe.throw(
				_("Enter the Suite Cloud URL, Tenant ID and Tenant Secret of FrappeMail Service {0}.").format(
					service.service_name
				),
				SuiteCloudError,
			)

	def get_mail_hostname(self) -> str | None:
		"""The host of the tenant's mail server. None until an operator gives the tenant a cluster."""
		return self.call("GET", "tenant.ping")["mail_hostname"]

	def get_domain(self, domain: str) -> dict:
		return self.call("GET", "mail.domains.get_domain", {"domain": domain})

	def create_send_only_account(self, email: str, password: str) -> None:
		self.call(
			"POST",
			"mail.accounts.create_account",
			{
				"email": email,
				"password": password,
				"display_name": email.split("@", 1)[0],
				"disable_receiving": True,
			},
		)

	def delete_account(self, email: str) -> None:
		"""Delete the account. An account that is already gone counts as deleted."""
		try:
			self.call("DELETE", "mail.accounts.delete_account", {"email": email})
		except SuiteCloudError as error:
			if error.type != NOT_FOUND:
				raise
			# Another tenant's account is also "not found". An account always belongs to the tenant
			# of its domain, so this fails when the account can still exist.
			self.get_domain(email.split("@", 1)[1])

	def call(self, verb: str, method: str, parameters: dict | None = None) -> dict | None:
		# No redirects, so the secret never reaches another host. A redirect then counts as a failure.
		try:
			response = requests.request(
				verb,
				f"{self.base_url}{API_PATH}{method}",
				headers={
					"Authorization": f"Tenant {self.tenant_id}:{self.tenant_secret}",
					"Accept": "application/json",
				},
				timeout=TIMEOUT_SECONDS,
				allow_redirects=False,
				**{"params" if verb == "GET" else "json": parameters},
			)
		except requests.RequestException:
			frappe.throw(_("Suite Cloud could not be reached for {0}.").format(method), SuiteCloudError)

		if not 200 <= response.status_code < 300:
			throw_error(method, response)

		return response.json()["data"] if response.content else None


def throw_error(method: str, response: requests.Response) -> None:
	"""Raise with the type and message Suite Cloud names. A proxy's error page has neither."""
	try:
		error = response.json()["errors"][0]
		error_type, message = error["type"], error["message"]
	except (ValueError, KeyError, IndexError, TypeError):
		error_type, message = None, _("no reason was given")

	frappe.throw(
		_("Suite Cloud answered {0} to {1}: {2}").format(response.status_code, method, message),
		SuiteCloudError(type=error_type),
	)
