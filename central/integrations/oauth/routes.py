"""Which site a connected provider account belongs to. Every provider with accounts uses this one table."""

import base64
import hmac
import secrets
from dataclasses import asdict

import frappe
from frappe.utils import add_to_date, now_datetime
from frappe.utils.password import get_decrypted_password

from central.integrations.oauth.oauth import refuse_with
from central.integrations.oauth.sites import CallingSite

ROUTE = "OAuth Account Route"
SITE_FIELDS = ("team", "server", "site", "site_name", "host", "site_key")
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
	if route and not site.owns(route):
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
	provider: str, account_id: str | None, caller: CallingSite, webhook_secret: str | None
) -> None:
	"""Refuse a refresh from any site but the one that connected the account. The site key and the secret of
	its sign-in prove the site: a copy has the secret but another key. A renamed site keeps its key, so the
	route follows the new name."""
	name = get_route_name(provider, account_id or "")
	route = frappe.db.get_value(ROUTE, name, ["name", "proved_at", *SITE_FIELDS], as_dict=True)
	if not route or not caller.owns(route):
		refuse_with(ACCOUNT_NOT_CONNECTED)
	given = (webhook_secret or "").encode()
	if not any(hmac.compare_digest(secret.encode(), given) for secret in get_route_secrets(route)):
		refuse_with(ACCOUNT_NOT_CONNECTED)
	follow_rename(route, caller)


def follow_rename(route: dict, caller: CallingSite) -> None:
	"""Save the new name of a renamed site. Only a site with no Site record follows a rename: its host is
	a domain, which delivery checks against the server. A route with a record sends to the record's
	address, so a rename must not move a route onto a record or off one. A new sign-in does that."""
	if route.site or caller.site or not caller.site_name or caller.site_name == route.site_name:
		return
	frappe.db.set_value(ROUTE, route.name, "site_name", caller.site_name)


def disconnect_account(provider: str, account_id: str, caller: CallingSite) -> None:
	"""Stop routing the account's webhooks. Only the site that owns the route can stop them."""
	name = get_route_name(provider, account_id)
	route = frappe.db.get_value(ROUTE, name, SITE_FIELDS, as_dict=True)
	if not route:
		return
	if not caller.owns(route):
		# a code, so the site knows that a retry cannot help: a copy of the site never owns the route
		refuse_with(ACCOUNT_NOT_CONNECTED)
	# a Pilot call: no signed-in user, the owner was checked above
	frappe.delete_doc(ROUTE, name, ignore_permissions=True)


def delete_routes(**filters) -> None:
	"""Stop routing the accounts whose site or server is gone. A later sign-in can route them again."""
	for name in frappe.get_all(ROUTE, filters, pluck="name"):
		# a system cleanup: a server's termination, a site's deletion or the site's own 410
		frappe.delete_doc(ROUTE, name, ignore_permissions=True)
