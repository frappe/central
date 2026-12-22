from __future__ import annotations

from typing import TYPE_CHECKING

import frappe
import requests
from frappe import _
from frappe.utils import strip_html

from central.errors import MailroomError, MailroomUnavailable

if TYPE_CHECKING:
	from central.infrastructure.doctype.frappemail_service.frappemail_service import FrappeMailService
	from central.services.doctype.team_mail_tenant.team_mail_tenant import TeamMailTenant

API_PATH = "/api/v2/method/mailroom.api."
TIMEOUT_SECONDS = (5, 60)
NOT_FOUND = "DoesNotExistError"
CLIENT_TYPE = "Frappe Cloud"  # what Mailroom records as the client of a tenant
# Mailroom names a method's verb by its first word. Every other method is a POST.
VERBS = {
	"list": "GET",
	"get": "GET",
	"check": "GET",
	"ping": "GET",
	"update": "PATCH",
	"set": "PUT",
	"delete": "DELETE",
	"remove": "DELETE",
}
# Mailroom answers these when it is busy or broken, not when it refuses the request.
UNAVAILABLE_STATUSES = (408, 429)
# An app password signs in a mail client; an API key is a Bearer token for JMAP.
CREDENTIAL_KINDS = ("app_password", "api_key")


class MailroomAPI:
	"""One caller of Mailroom's REST API, under the Authorization header it is given."""

	def __init__(self, base_url: str, authorization: str):
		self.base_url = base_url.rstrip("/")
		self.authorization = authorization

	def call(self, method: str, **parameters) -> dict | list | None:
		"""Call `method` with the parameters that are not None, so a change names only what it changes."""
		verb = VERBS.get(method.rsplit(".", 1)[-1].split("_", 1)[0], "POST")
		parameters = {key: value for key, value in parameters.items() if value is not None}
		# No redirects, so the secret never reaches another host. A redirect then counts as a failure.
		try:
			response = requests.request(
				verb,
				f"{self.base_url}{API_PATH}{method}",
				headers={"Authorization": self.authorization, "Accept": "application/json"},
				timeout=TIMEOUT_SECONDS,
				allow_redirects=False,
				**{"params" if verb == "GET" else "json": parameters},
			)
		except requests.RequestException:
			frappe.throw(_("Mailroom could not be reached for {0}.").format(method), MailroomUnavailable)

		if not 200 <= response.status_code < 300:
			throw_error(method, response)

		return response.json()["data"] if response.content else None


class MailroomControlClient(MailroomAPI):
	"""Calls Mailroom's client API (`mailroom.api.client`) as Central, with the API key Mail
	Settings holds. It creates and closes Mail Tenants. It cannot reach what a tenant holds."""

	def __init__(self, base_url: str, api_key: str, api_secret: str):
		super().__init__(base_url, f"token {api_key}:{api_secret}")

	@classmethod
	def from_settings(cls) -> MailroomControlClient:
		settings = frappe.get_cached_doc("Mail Settings")
		if not settings.is_configured:
			frappe.throw(
				_("Mail is not set up: enter the Mailroom URL and API key in Mail Settings."),
				MailroomUnavailable,
			)

		return cls(settings.mailroom_url, settings.api_key, settings.get_password("api_secret"))

	def ping(self) -> dict:
		"""The user Mailroom knows Central as: `client`."""
		return self.call("client.ping")

	def list_mail_regions(self) -> list[dict]:
		"""The mail regions with an active cluster: `code` and `title`."""
		return self.call("client.list_mail_regions") or []

	def create_tenant(self, reference: str, title: str, contact_email: str, mail_region: str) -> dict:
		"""Create the Mail Tenant of `reference` in `mail_region`: its profile with its `secret`.
		The same reference again answers the same tenant with a new secret, so a lost answer is
		recovered by repeating the call. Mailroom gives the tenant the limits of a new tenant and
		raises them as the tenant ages."""
		return self.call(
			"client.tenants.create_tenant",
			reference=reference,
			title=title,
			contact_email=contact_email,
			mail_region=mail_region,
			client_type=CLIENT_TYPE,
		)

	def get_tenant_id(self, reference: str) -> str | None:
		"""The tenant Mailroom holds for `reference`, or None. It tells whether a create whose
		answer was lost made a tenant."""
		try:
			return self.call("client.tenants.get_tenant", reference=reference)["tenant"]
		except MailroomError as error:
			if error.type != NOT_FOUND:
				raise
			frappe.clear_last_message()
			return None

	def rotate_secret(self, tenant: str) -> str:
		"""A new secret for the tenant. The old one stops at once."""
		return self.call("client.tenants.rotate_secret", tenant=tenant)["secret"]

	def suspend_tenant(self, tenant: str) -> None:
		self.call("client.tenants.suspend_tenant", tenant=tenant)

	def resume_tenant(self, tenant: str) -> None:
		self.call("client.tenants.resume_tenant", tenant=tenant)

	def archive_tenant(self, tenant: str, delete_data: bool = False) -> None:
		"""Close the tenant for good. With `delete_data`, Mailroom also deletes its mail."""
		self.call("client.tenants.archive_tenant", tenant=tenant, delete_data=delete_data)


class MailroomTenantClient(MailroomAPI):
	"""Calls Mailroom's tenant API as one Mail Tenant. The tenant reaches only its own domains
	and accounts."""

	def __init__(self, base_url: str, tenant_id: str, tenant_secret: str):
		super().__init__(base_url, f"Tenant {tenant_id}:{tenant_secret}")

	@classmethod
	def from_service(cls, service: FrappeMailService) -> MailroomTenantClient:
		"""The tenant an operator entered on a FrappeMail Service."""
		secret = service.get_password("tenant_secret", raise_exception=False)
		if not (service.mailroom_url and service.tenant_id and secret):
			frappe.throw(
				_("Enter the Mailroom URL, Tenant ID and Tenant Secret of FrappeMail Service {0}.").format(
					service.service_name
				),
				MailroomError,
			)

		return cls(service.mailroom_url, service.tenant_id, secret)

	@classmethod
	def from_tenant(cls, tenant: TeamMailTenant) -> MailroomTenantClient:
		"""The tenant Central created for a team, at the Mailroom that Mail Settings names."""
		base_url = frappe.get_cached_doc("Mail Settings").mailroom_url
		secret = tenant.get_password("tenant_secret", raise_exception=False)
		if not (base_url and tenant.tenant_id and secret):
			frappe.throw(
				_("Mail Tenant {0} has no credentials. Retry its setup first.").format(tenant.name),
				MailroomUnavailable,
			)

		return cls(base_url, tenant.tenant_id, secret)

	def get_profile(self) -> dict:
		"""The tenant as Mailroom holds it: `status`, `mail_hostname`, `jmap_url`, `limits`, `usage`."""
		return self.call("tenant.ping")

	def update_profile(self, **changes) -> dict:
		"""Change what is passed, such as `default_daily_send_limit`: the profile as `get_profile`."""
		return self.call("tenant.update_tenant_profile", **changes)

	def get_mail_hostname(self) -> str | None:
		"""The host of the tenant's mail server. None until an operator gives the tenant a cluster."""
		return self.get_profile()["mail_hostname"]

	def get_mail_activity(self, days: int = 30) -> dict:
		"""What the tenant's accounts and groups sent, failed to send and received per UTC day,
		newest first."""
		return self.call("tenant.get_mail_activity", days=days)

	def list_domains(self) -> list[dict]:
		return self.call("mail.domains.list_domains") or []

	def check_domain(self, domain: str) -> dict:
		"""The TXT record that proves the tenant owns `domain`. Stores nothing."""
		return self.call("mail.domains.check_domain", domain=domain)

	def create_domain(self, domain: str) -> dict:
		"""Add the domain once its ownership record resolves: the domain with its DNS records."""
		return self.call("mail.domains.create_domain", domain=domain)

	def get_domain(self, domain: str) -> dict:
		return self.call("mail.domains.get_domain", domain=domain)

	def update_domain(self, domain: str, **changes) -> dict:
		return self.call("mail.domains.update_domain", domain=domain, **changes)

	def verify_domain(self, domain: str) -> dict:
		"""Check the domain's DNS records on public resolvers now: the record set."""
		return self.call("mail.domains.verify_dns_records", domain=domain)

	def delete_domain(self, domain: str) -> None:
		"""Delete an empty domain. Mailroom refuses one that still holds an address."""
		self.call("mail.domains.delete_domain", domain=domain)

	def list_accounts(
		self, domain: str | None = None, search: str | None = None, start: int = 0, limit: int = 50
	) -> dict:
		"""One page of accounts, by address: `items` and `total`."""
		return self.call(
			"mail.accounts.list_accounts", domain=domain, search=search, start=start, limit=limit
		)

	def get_account(self, email: str) -> dict:
		return self.call("mail.accounts.get_account", email=email)

	def create_account(self, email: str, **options) -> dict:
		"""Without a `password` in `options`, the account has none: it signs in with app passwords."""
		return self.call("mail.accounts.create_account", email=email, **options)

	def create_send_only_account(self, email: str) -> None:
		self.create_account(email, display_name=email.split("@", 1)[0], disable_receiving=True)

	def update_account(self, email: str, **changes) -> dict:
		return self.call("mail.accounts.update_account", email=email, **changes)

	def set_account_enabled(self, email: str, enabled: bool) -> dict:
		return self.call("mail.accounts.set_account_enabled", email=email, enabled=enabled)

	def add_alias(self, email: str, alias: str) -> dict:
		"""Add one more address that delivers to the account: the account. An alias that the
		account already has changes nothing."""
		return self.call("mail.accounts.add_alias", email=email, alias=alias)

	def remove_alias(self, email: str, alias: str) -> dict:
		"""Remove one alias: the account. An alias that is already gone changes nothing."""
		return self.call("mail.accounts.remove_alias", email=email, alias=alias)

	def delete_account(self, email: str) -> None:
		"""Delete the account. An account that is already gone counts as deleted."""
		try:
			self.call("mail.accounts.delete_account", email=email)
		except MailroomError as error:
			if error.type != NOT_FOUND:
				raise
			# Another tenant's account is also "not found". An account always belongs to the tenant
			# of its domain, so this fails when the account can still exist.
			self.get_domain(email.split("@", 1)[1])

	def list_credentials(self, email: str, kind: str) -> list[dict]:
		"""The account's credentials of one of CREDENTIAL_KINDS, without their secrets."""
		return self.call(f"mail.accounts.list_{kind}s", email=email)["items"]

	def create_credential(
		self,
		email: str,
		kind: str,
		description: str,
		expires_at: str | None = None,
		allowed_ips: list[str] | None = None,
	) -> dict:
		"""Mint a credential: the object with its `secret`, which is never sent again."""
		return self.call(
			f"mail.accounts.create_{kind}",
			email=email,
			description=description,
			expires_at=expires_at,
			allowed_ips=allowed_ips,
		)

	def delete_credential(self, email: str, kind: str, credential_id: str) -> None:
		self.call(f"mail.accounts.delete_{kind}", email=email, id=credential_id)


def throw_error(method: str, response: requests.Response) -> None:
	"""Raise with the type and message Mailroom names. A proxy's error page has neither, and
	says nothing about the call."""
	try:
		error = response.json()["errors"][0]
		error_type, detail = error["type"], strip_html(str(error["message"]))
	except (ValueError, KeyError, IndexError, TypeError):
		error_type, detail = None, None

	is_unavailable = (
		not error_type or response.status_code >= 500 or response.status_code in UNAVAILABLE_STATUSES
	)
	exception = MailroomUnavailable if is_unavailable else MailroomError
	message = _("Mailroom answered {0} to {1}: {2}").format(
		response.status_code, method, detail or _("no reason was given")
	)
	frappe.throw(message, exception(message, type=error_type, detail=detail))
