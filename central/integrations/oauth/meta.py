import secrets

import frappe
import requests

from central.integrations.oauth.oauth import get_meta_refusal, get_provider, refuse_with
from central.integrations.oauth.routes import check_route, save_route
from central.integrations.oauth.sites import CallingSite

GRAPH_URL = "https://graph.facebook.com/v23.0"
PIN_MISMATCH = 133005  # Graph error code: the number has another two-step PIN

# Refusal codes: Pilot passes on only the error text, and the site shows its own message for each
WABA_IN_USE = "waba_in_use"  # another site has the account
NO_WABA = "no_waba"  # the sign-in shared no account
NO_PHONE_NUMBER = "no_phone_number"
PHONE_NUMBER_UNCLEAR = "phone_number_unclear"  # more than one number could be the new one
PIN_CHANGED = "pin_changed"  # register failed after the PIN change: connecting again finishes it

# Graph error codes the site has its own message for
# (developers.facebook.com/docs/whatsapp/cloud-api/support/error-codes)
GRAPH_REFUSALS = {
	**dict.fromkeys((3, 10, *range(200, 300), 131005), "no_permission"),
	**dict.fromkeys((0, 102, 190), "expired"),
	**dict.fromkeys((4, 17, 80007, 80008, 130429, 133008, 133009, 133015, 133016), "rate_limited"),
	**dict.fromkeys((1, 2, 131000, 131016, 133004), "meta_unavailable"),
	**dict.fromkeys((368, 131031), "account_restricted"),
	**dict.fromkeys((133006, 133010, 2388091, 2388093), "number_not_verified"),
}


def connect_whatsapp(access_token: str, site: CallingSite) -> dict:
	"""After Meta's code exchange: ready the signed-in WhatsApp Business Account (WABA) to send and
	receive, route its webhooks to `site`, and return what the site needs to use it."""
	config = get_provider("meta")
	waba_id = get_waba_id(access_token, config.client_id, config.get_password("client_secret"))
	check_route("meta", waba_id, site, WABA_IN_USE)

	number = get_new_number(waba_id, access_token)
	phone_id = number["id"]
	subscribe_app(waba_id, config.client_id, access_token)
	pin = f"{secrets.randbelow(10**6):06d}"
	register(phone_id, access_token, pin)

	webhook_secret = secrets.token_urlsafe(32)
	save_route("meta", waba_id, site, webhook_secret, WABA_IN_USE)
	return {
		"access_token": access_token,
		"app_id": config.client_id,
		"waba_id": waba_id,
		"phone_id": phone_id,
		"pin": pin,
		"webhook_secret": webhook_secret,
		# for the site to name the account; Meta may leave either out
		"display_phone_number": number.get("display_phone_number"),
		"verified_name": number.get("verified_name"),
	}


def subscribe_app(waba_id: str, app_id: str, access_token: str) -> None:
	"""Subscribe the app to the WABA's webhooks. Meta can refuse the subscribe with a permission error
	when the app is already subscribed, so a WABA that already has the app is left as it is."""
	apps = call_graph("GET", f"{waba_id}/subscribed_apps", access_token)["data"]
	if not any(app.get("whatsapp_business_api_data", {}).get("id") == app_id for app in apps):
		call_graph("POST", f"{waba_id}/subscribed_apps", access_token)


def get_waba_id(access_token: str, app_id: str, app_secret: str) -> str:
	"""The WABA the user picked in Meta's sign-in; the token's granular scopes name it."""
	token = call_graph("GET", "debug_token", f"{app_id}|{app_secret}", params={"input_token": access_token})
	for scope in token["data"].get("granular_scopes", []):
		if scope.get("scope") == "whatsapp_business_management" and scope.get("target_ids"):
			return scope["target_ids"][0]
	refuse_with(NO_WABA)


def get_new_number(waba_id: str, access_token: str) -> dict:
	"""The number just signed in, with its ID, number and business name. Embedded Signup adds one
	number that is not on the Cloud API yet; an account with a single number is that number signed
	in again."""
	fields = "id,platform_type,display_phone_number,verified_name"
	numbers = call_graph("GET", f"{waba_id}/phone_numbers", access_token, params={"fields": fields})["data"]
	new = [n for n in numbers if n.get("platform_type") == "NOT_APPLICABLE"] or numbers
	if not new:
		refuse_with(NO_PHONE_NUMBER)
	if len(new) > 1:
		# a wrong guess would change the two-step PIN of, and re-register, a number in use
		refuse_with(PHONE_NUMBER_UNCLEAR)
	return new[0]


def register(phone_id: str, access_token: str, pin: str) -> None:
	"""Register the number for the Cloud API with `pin` as its two-step PIN. Its PIN is replaced
	only when it already has another one, so a failed register leaves a number's PIN as it was."""
	path, data = f"{phone_id}/register", {"messaging_product": "whatsapp", "pin": pin}
	body = call_graph("POST", path, access_token, check=False, json=data)
	if "error" not in body:
		return
	if body["error"].get("code") != PIN_MISMATCH:
		refuse(body)
	call_graph("POST", phone_id, access_token, json={"pin": pin})
	body = call_graph("POST", path, access_token, check=False, json=data)
	if "error" in body:
		refuse_with(PIN_CHANGED)


def call_graph(method: str, path: str, access_token: str, check: bool = True, **kwargs) -> dict:
	"""Call the Graph API. With `check` off, a refusal comes back as the body with its "error"."""
	response = requests.request(
		method,
		f"{GRAPH_URL}/{path}",
		headers={"Authorization": f"Bearer {access_token}"},
		timeout=30,
		allow_redirects=False,
		**kwargs,
	)
	body = response.json()
	if response.ok:
		return body
	body.setdefault("error", {})
	if check:
		refuse(body)
	return body


def refuse(body: dict) -> None:
	"""Refuse with the site's code for Graph's error code, else with Meta's code and its text for users."""
	error = body["error"]
	if code := GRAPH_REFUSALS.get(error.get("code")):
		refuse_with(code)
	# Graph's error never holds a token or the PIN
	frappe.log_error("Meta refused a WhatsApp connect", error)
	refuse_with(get_meta_refusal(error))
