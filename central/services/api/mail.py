import frappe
from frappe import _
from frappe.utils.translations import _lt

from central.errors import MailroomUnavailable
from central.iam import refuse_credential_for_oauth_request
from central.integrations.mailroom import CREDENTIAL_KINDS
from central.services import mail
from central.signups.access import require_service_access
from central.utils.guards import require_capability

VIEW_DENIED = _lt("You can't view this team's mail. Ask a team admin to review your access.")
MANAGE_DENIED = _lt("You can't manage this team's mail. Ask a team admin to review your access.")
PROFILE_FIELDS = ("mail_hostname", "jmap_url", "limits", "usage")

# Mailroom owns the domains, the accounts and their credentials. Central keeps none of them: each
# route reads or changes them at Mailroom as the team's own Mail Tenant, named by `tenant`.


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("mail:view", VIEW_DENIED)
def get_mail(team: str | None = None) -> dict:
	"""The team's Mail Tenants, one per mail region, without secrets, and the mail `regions`
	Mailroom serves now. `unavailable` while Mailroom cannot say which regions it serves."""
	tenants = mail.get_tenants(team)
	try:
		return {"tenants": tenants, "regions": mail.get_mail_regions()}
	except MailroomUnavailable:
		frappe.clear_last_message()
		return {"tenants": tenants, "regions": [], "unavailable": True}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def enable_mail(mail_region: str, team: str | None = None) -> dict:
	"""Turn mail on for the team in one of Mailroom's mail regions, named by its code. Safe to
	repeat: a setup that did not finish is tried again. Not on a free trial."""
	require_service_access(team)
	return {"name": mail.enable(team, mail_region)}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def disable_mail(tenant: str, team: str | None = None) -> dict:
	"""Turn mail off for the team in a mail region, for good. Refused while the tenant holds a domain."""
	mail.disable(team, tenant)
	return {"name": tenant}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("mail:view", VIEW_DENIED)
@mail.customer_errors()
def get_tenant(tenant: str, team: str | None = None) -> dict:
	"""One Mail Tenant as Mailroom holds it now: its mail hosts, its `limits` and its `usage`.
	`limits` also holds the daily send limits that the team can select, and the send limit and
	the storage limit that a new account gets. With a `max_disk_gb`, each account needs a storage
	limit, and `usage.allocated_disk_gb` is what the accounts have together."""
	return get_profile(tenant, mail.get_client(team, tenant).get_profile())


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def update_tenant(
	tenant: str,
	default_daily_send_limit: int | None = None,
	default_disk_quota_gb: float | None = None,
	team: str | None = None,
) -> dict:
	"""Set what a new account of the tenant starts with: its daily send limit, one of the
	`send_limits` of the tenant, and its storage limit, where 0 is none. The accounts that
	exist keep theirs. Returns as `get_tenant`."""
	profile = mail.get_client(team, tenant).update_profile(
		default_daily_send_limit=default_daily_send_limit, default_disk_quota_gb=default_disk_quota_gb
	)
	return get_profile(tenant, profile)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("mail:view", VIEW_DENIED)
@mail.customer_errors()
def get_activity(tenant: str, days: int = 30, team: str | None = None) -> dict:
	"""What the tenant's accounts and groups sent, failed to send and received per day, newest
	first. A day with no mail is left out."""
	return mail.get_client(team, tenant).get_mail_activity(days)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("mail:view", VIEW_DENIED)
@mail.customer_errors()
def list_domains(tenant: str, team: str | None = None) -> list[dict]:
	"""The tenant's domains, without their DNS records."""
	return mail.get_client(team, tenant).list_domains()


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def check_domain(tenant: str, domain: str, team: str | None = None) -> dict:
	"""The TXT record that proves the team owns `domain`, to publish before `create_domain`."""
	return mail.get_client(team, tenant).check_domain(domain)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def create_domain(tenant: str, domain: str, team: str | None = None) -> dict:
	"""Add a domain whose ownership record resolves: the domain with the DNS records to publish."""
	return mail.get_client(team, tenant).create_domain(domain)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("mail:view", VIEW_DENIED)
@mail.customer_errors()
def get_domain(tenant: str, domain: str, team: str | None = None) -> dict:
	"""One domain with its DNS records and the state of each."""
	return mail.get_client(team, tenant).get_domain(domain)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def verify_domain(tenant: str, domain: str, team: str | None = None) -> dict:
	"""Check the domain's DNS records on public resolvers now: the record set, as `get_domain` lists it."""
	return mail.get_client(team, tenant).verify_domain(domain)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def update_domain(
	tenant: str,
	domain: str,
	enabled: bool | None = None,
	catch_all_address: str | None = None,
	sub_addressing: bool | None = None,
	team: str | None = None,
) -> dict:
	"""Change what is passed. An empty `catch_all_address` clears it. Disabling a domain drops
	its verification."""
	return mail.get_client(team, tenant).update_domain(
		domain, enabled=enabled, catch_all_address=catch_all_address, sub_addressing=sub_addressing
	)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def delete_domain(tenant: str, domain: str, team: str | None = None) -> dict:
	"""Delete an empty domain. Mailroom refuses one that still holds an address."""
	mail.get_client(team, tenant).delete_domain(domain)
	return {"domain": domain}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("mail:view", VIEW_DENIED)
@mail.customer_errors()
def list_accounts(
	tenant: str,
	domain: str | None = None,
	search: str | None = None,
	start: int = 0,
	limit: int = 50,
	team: str | None = None,
) -> dict:
	"""One page of the tenant's accounts by address, `items` and `total`, each with its disk usage."""
	return mail.get_client(team, tenant).list_accounts(domain or None, search or None, start, limit)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("mail:view", VIEW_DENIED)
@mail.customer_errors()
def get_account(tenant: str, email: str, team: str | None = None) -> dict:
	return mail.get_client(team, tenant).get_account(email)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def create_account(
	tenant: str,
	email: str,
	display_name: str | None = None,
	team: str | None = None,
) -> dict:
	"""Create a mailbox on one of the tenant's active domains. It has no password to sign in
	with: a mail client uses an app password and an app uses an API key, from `create_credential`.
	It starts with the storage limit and the daily send limit of the tenant, and it receives
	mail. `update_account` changes them."""
	account = mail.get_client(team, tenant).create_account(email, display_name=display_name)
	account.pop("app_password", None)

	return account


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def update_account(
	tenant: str,
	email: str,
	display_name: str | None = None,
	disk_quota_gb: float | None = None,
	daily_send_limit: int | None = None,
	disable_receiving: bool | None = None,
	enabled: bool | None = None,
	team: str | None = None,
) -> dict:
	"""Change what is passed. A disabled account cannot sign in, and its mail stays. A new
	`daily_send_limit` applies at once. With `disable_receiving`, the account only sends: mail
	that is sent to it bounces, and the mail that it has stays."""
	client = mail.get_client(team, tenant)
	account = client.update_account(
		email,
		display_name=display_name,
		disk_quota_gb=disk_quota_gb,
		daily_send_limit=daily_send_limit,
		disable_receiving=disable_receiving,
	)
	if enabled is not None:
		account = client.set_account_enabled(email, enabled)

	return account


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def add_alias(tenant: str, email: str, alias: str, team: str | None = None) -> dict:
	"""Add an alias, one more address that delivers to the account, and return the account.
	Mailroom refuses an address that is taken or that is not on a domain of the tenant."""
	return mail.get_client(team, tenant).add_alias(email, alias)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def remove_alias(tenant: str, email: str, alias: str, team: str | None = None) -> dict:
	"""Remove an alias and return the account. Mail that is sent to the alias then bounces."""
	return mail.get_client(team, tenant).remove_alias(email, alias)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def delete_account(tenant: str, email: str, team: str | None = None) -> dict:
	"""Delete the account and its mail."""
	mail.get_client(team, tenant).delete_account(email)
	return {"email": email}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("mail:view", VIEW_DENIED)
@mail.customer_errors()
def list_credentials(tenant: str, email: str, team: str | None = None) -> dict:
	"""The account's app passwords and API keys, without their secrets."""
	client = mail.get_client(team, tenant)
	return {f"{kind}s": client.list_credentials(email, kind) for kind in CREDENTIAL_KINDS}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def create_credential(
	tenant: str,
	email: str,
	kind: str,
	description: str,
	expires_at: str | None = None,
	allowed_ips: list[str] | None = None,
	team: str | None = None,
) -> dict:
	"""Mint an app password or an API key for the account and return its `secret`. This is the
	only time it is shown. `expires_at` is an ISO 8601 time; without one it does not expire.
	`allowed_ips` are the only addresses and networks that can use it; without them, any address
	can. Mailroom checks them and answers with the form that the mail server keeps."""
	refuse_credential_for_oauth_request()
	validate_kind(kind)
	description = description.strip()
	if not description:
		frappe.throw(_("Enter a name so you can identify this credential later."))

	return mail.get_client(team, tenant).create_credential(
		email, kind, description, expires_at or None, allowed_ips or None
	)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("mail:manage", MANAGE_DENIED)
@mail.customer_errors()
def delete_credential(tenant: str, email: str, kind: str, id: str, team: str | None = None) -> dict:
	"""Revoke one app password or API key. It stops working at once."""
	validate_kind(kind)
	mail.get_client(team, tenant).delete_credential(email, kind, id)
	return {"id": id}


def get_profile(tenant: str, profile: dict) -> dict:
	"""What the console reads of a Mailroom tenant profile, under the name of the Team Mail
	Tenant."""
	return {"name": tenant, **{field: profile[field] for field in PROFILE_FIELDS}}


def validate_kind(kind: str) -> None:
	"""`kind` becomes part of the Mailroom method name, so it is one of the known kinds."""
	if kind not in CREDENTIAL_KINDS:
		frappe.throw(_("Choose an app password or an API key."))
