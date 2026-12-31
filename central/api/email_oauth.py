"""Sign a V2 site in to an OAuth provider in one click: a mailbox, or QuickBooks Online.

Central holds Frappe Cloud's app for each provider; a site reaches `get_active_providers`, `start`, `relay_token` and `relay_revoke` through its Pilot.
"""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from central.api.pilot import pilot_credential_auth
from central.iam import can
from central.integrations.email_oauth.adapters import get_adapter
from central.integrations.email_oauth.email_oauth import (
	CALLBACK_PATH,
	claim_code,
	exchange_token,
	forget_sign_in,
	get_sign_in,
	mark_login_sent,
	remember_code_owner,
	revoke_token,
	start_sign_in,
)

LOGIN_PATH = "/dashboard/login"


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["POST"], rate_limit=None)
@pilot_credential_auth
def start(
	provider: str, state: str, code_challenge: str, return_url: str, login_hint: str | None = None
) -> dict:
	"""Called by a site through its Pilot: remember where to send the browser back, return the provider's sign-in link."""
	credential = frappe.local.pilot_credential
	return start_sign_in(
		provider, state, code_challenge, return_url, credential.team, credential.server, login_hint
	)


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["POST"], rate_limit=None)
@pilot_credential_auth
def get_active_providers() -> dict[str, str | None]:
	"""Called by a site through its Pilot: the providers a mailbox can sign in with right now.
	Google's comes with its client ID, which a Google Workspace admin looks up to allow the app."""
	providers = frappe.get_all(
		"Email OAuth Provider", filters={"enabled": 1}, fields=["name", "client_id"], order_by="name"
	)
	return {p.name: p.client_id if p.name == "google" else None for p in providers}


# nosemgrep: guest-whitelisted-method -- the provider sends the browser here; the code only goes to the site's team.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=60, seconds=60)
def callback(
	state: str | None = None,
	code: str | None = None,
	error: str | None = None,
	error_description: str | None = None,
) -> None:
	"""Every provider sends the browser here. Single use: the note is deleted on the first read."""
	note = get_sign_in(state)
	if not note:
		frappe.respond_as_web_page(
			_("Link expired"),
			_("This sign-in has expired or was already used. Please start again from your site."),
			http_status_code=400,
			primary_action=None,
		)
		return
	# a logged-out browser signs in to Central once, then comes back here with the same code (D3)
	if code and not error and frappe.session.user == "Guest" and not note.get("login_sent"):
		mark_login_sent(state, note)
		back = add_query_params(CALLBACK_PATH, state=state, code=code, **get_provider_values(note))
		redirect(add_query_params(LOGIN_PATH, **{"redirect-to": back}))
		return
	forget_sign_in(state)
	redirect(
		add_query_params(note["return_url"], state=state, **site_params(note, code, error, error_description))
	)


def site_params(note: dict, code: str | None, error: str | None, error_description: str | None) -> dict:
	if error or not code:
		return {"error": error or "invalid_request", "error_description": error_description}
	# the code goes only to the site's team, so a stranger's site never gets it (consent phishing)
	if can(frappe.session.user, note["team"], "server:view", server=note["server"]):
		remember_code_owner(code, note["team"], note["server"])
		return {"code": code, **get_provider_values(note)}
	return {"error": "not_team_member"}


def get_provider_values(note: dict) -> dict:
	"""What the provider sends on the callback besides the code, such as QuickBooks' `realmId`."""
	return {name: frappe.form_dict.get(name) for name in get_adapter(note.get("provider")).callback_params}


def redirect(location: str) -> None:
	frappe.local.response.type = "redirect"
	frappe.local.response.location = location


def add_query_params(url: str, **params: str | None) -> str:
	"""`url` with `params` in its query, replacing any it already has, and never in its fragment."""
	parts = urlsplit(url)
	added = {key: value for key, value in params.items() if value}
	kept = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key not in added]
	return urlunsplit(parts._replace(query=urlencode([*kept, *added.items()])))


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["POST"], rate_limit=None)
@pilot_credential_auth
def relay_token(
	provider: str,
	grant_type: str,
	code: str | None = None,
	code_verifier: str | None = None,
	refresh_token: str | None = None,
	scope: str | None = None,
) -> dict:
	"""Called by a site through its Pilot: swap a code or refresh token at the provider using Frappe Cloud's app secret."""
	if grant_type == "authorization_code":  # initial exchange of the authorization code for a token
		credential = frappe.local.pilot_credential
		claim_code(code, credential.team, credential.server)
	return exchange_token(
		provider,
		grant_type,
		code=code,
		code_verifier=code_verifier,
		refresh_token=refresh_token,
		scope=scope,
	)


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["POST"], rate_limit=None)
@pilot_credential_auth
def relay_revoke(provider: str, token: str) -> None:
	"""Called by a site through its Pilot when it disconnects: revoke the grant at the provider using Frappe Cloud's app secret."""
	revoke_token(provider, token)
