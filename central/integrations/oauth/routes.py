"""Which site a connected provider account belongs to. Every provider with accounts uses this one table."""

import base64
import hmac
import secrets
from dataclasses import asdict

import frappe
from frappe import _
from frappe.utils import add_to_date, now_datetime
from frappe.utils.password import get_decrypted_password

from central.integrations.oauth.oauth import refuse_with
from central.integrations.oauth.sites import CallingSite, find_site_record

ROUTE = "OAuth Account Route"
SITE_FIELDS = ("team", "server", "site", "site_name", "host")
ACCOUNT_IN_USE = "account_in_use"  # another site has the account
ACCOUNT_NOT_CONNECTED = "account_not_connected"  # the caller is not the site that connected the account
WEBHOOK_SECRET_PREFIX = "whsec_"
# a site saves its new secret only after Central saves the route, so both are good for a while
PREVIOUS_SECRET_HOURS = 24


def get_route_name(provider: str, account_id: str) -> str:
	return f"{provider}:{account_id}"


def make_webhook_secret() -> str:
	"""A Standard Webhooks secret: the signing key is the base64-decoded part after the prefix."""
	return WEBHOOK_SECRET_PREFIX + base64.b64encode(secrets.token_bytes(32)).decode()


def check_route(provider: str, account_id: str, site: CallingSite, in_use_code: str = ACCOUNT_IN_USE) -> None:
	"""One site per account: another site's account is refused before the provider is changed for it."""
	route = frappe.db.get_value(ROUTE, get_route_name(provider, account_id), SITE_FIELDS, as_dict=True)
	refuse_other_site(route, site, in_use_code)


def refuse_other_site(route: dict | None, site: CallingSite, in_use_code: str) -> None:
	if route and not site.has_route(route):
		refuse_with(in_use_code)


def save_route(
	provider: str,
	account_id: str,
	site: CallingSite,
	webhook_secret: str,
	in_use_code: str = ACCOUNT_IN_USE,
) -> None:
	"""Route the account to `site`. The caller has proved that the sign-in may use the account."""
	values = {
		**asdict(site),
		"webhook_secret": webhook_secret,
		"proved_at": now_datetime(),
	}
	name = get_route_name(provider, account_id)
	# a Pilot call: no signed-in user, the credential and the site were checked by the caller
	if not frappe.db.exists(ROUTE, name):
		try:
			frappe.new_doc(ROUTE, provider=provider, account_id=account_id, **values).insert(
				ignore_permissions=True
			)
			return
		except frappe.DuplicateEntryError:
			pass  # another sign-in made the route meanwhile: check it below
	# another sign-in may have routed the account since check_route: check the site again on the locked row
	route = frappe.get_doc(ROUTE, name, for_update=True)
	refuse_other_site(route, site, in_use_code)
	route.previous_webhook_secret = route.get_password("webhook_secret", raise_exception=False)
	route.update(values)
	route.save(ignore_permissions=True)


def get_route_secrets(route: dict) -> list[str]:
	"""The current secret, then the one of the last sign-in while the site may still use it."""
	fields = ["webhook_secret"]
	if route.proved_at > add_to_date(now_datetime(), hours=-PREVIOUS_SECRET_HOURS):
		fields.append("previous_webhook_secret")
	secrets = [get_decrypted_password(ROUTE, route.name, field, raise_exception=False) for field in fields]
	return [secret for secret in secrets if secret]


def check_connected_site(
	provider: str, account_id: str | None, team: str, server: str | None, webhook_secret: str | None
) -> None:
	"""Refuse a refresh from any site but the one that connected the account. The secret of its sign-in proves
	the site, so a site that was renamed can still refresh."""
	name = get_route_name(provider, account_id or "")
	fields = ["name", "team", "server", "proved_at"]
	route = frappe.db.get_value(ROUTE, name, fields, as_dict=True)
	if not route or (route.team, route.server) != (team, server):
		refuse_with(ACCOUNT_NOT_CONNECTED)
	given = (webhook_secret or "").encode()
	if not any(hmac.compare_digest(secret.encode(), given) for secret in get_route_secrets(route)):
		refuse_with(ACCOUNT_NOT_CONNECTED)


def disconnect_account(
	provider: str, account_id: str, team: str, server: str | None, pilot_site: str | None
) -> None:
	"""Stop routing the account's webhooks. Only the site they go to can stop them. `pilot_site` is the
	calling site as its Pilot names it, or None from a Pilot that does not send it."""
	name = get_route_name(provider, account_id)
	route = frappe.db.get_value(ROUTE, name, SITE_FIELDS, as_dict=True)
	if not route:
		return
	if (route.team, route.server) != (team, server):
		frappe.throw(_("This account is not connected to this server"), frappe.PermissionError)
	if not is_route_site(route, pilot_site):
		frappe.throw(_("This account is not connected to this site"), frappe.PermissionError)
	# a Pilot call: no signed-in user, the team, server and site were checked above
	frappe.delete_doc(ROUTE, name, ignore_permissions=True)


def is_route_site(route: dict, pilot_site: str | None) -> bool:
	"""Whether the calling site is the route's site. With no name, only a server with one site is clear."""
	if route.site_name:
		return pilot_site == route.site_name
	if pilot_site:
		return find_site_record(pilot_site, route.team, route.server) == route.site
	has_other_site = frappe.db.exists(ROUTE, {"server": route.server, "site_name": ("is", "set")})
	return not has_other_site and frappe.db.count("Site", {"server": route.server}) == 1


def delete_routes(**filters) -> None:
	"""Stop routing the accounts whose site or server is gone. A later sign-in can route them again."""
	for name in frappe.get_all(ROUTE, filters, pluck="name"):
		# a system cleanup: a server's termination, a site's deletion or the site's own 410
		frappe.delete_doc(ROUTE, name, ignore_permissions=True)
