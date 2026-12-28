import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any

import requests
from werkzeug.wrappers import Request, Response


@dataclass
class InboundEvent:
	"""One event of one connected account, taken from a provider's delivery."""

	account_id: str
	event_type: str
	event_id: str = ""  # empty when the provider sends none
	occurred_at: str = ""
	resource_type: str = ""
	resource_id: str = ""
	data: Any = None  # the provider's own item, passed on to the site


class OAuthAdapter:
	"""Plain OAuth 2.0 with PKCE and the client secret in the token request body, as the mail providers use,
	and no webhooks. A provider without an entry in ADAPTERS uses it.

	A provider with webhooks sets `site_webhook_path` and writes `verify_webhook` and `split_webhook`."""

	site_callback_path = "/api/method/frappe.integrations.frappe_providers.email_oauth.callback"
	use_pkce = True
	callback_params: tuple[str, ...] = ()
	revoke_url: str | None = None
	# the sign-in connects an account of a site, so it must come from one
	needs_site = False
	# the callback parameter that names the connected account
	account_param: str | None = None
	# where the webhook gateway sends this provider's events on the site
	site_webhook_path: str | None = None

	def get_token_request(self, data: dict, client_id: str, client_secret: str) -> dict:
		"""Keyword arguments for `requests.post` to the provider's token URL."""
		return {"data": {**data, "client_id": client_id, "client_secret": client_secret}}

	def get_revoke_request(self, token: str, client_id: str, client_secret: str) -> dict:
		"""Keyword arguments for `requests.post` to `revoke_url`."""
		return {"data": {"token": token, "client_id": client_id, "client_secret": client_secret}}

	def is_account_of_token(self, access_token: str, account_id: str) -> bool:
		"""Ask the provider whether the new token can read this account. The account ID comes through the
		browser, so without this check a site could claim another customer's webhooks."""
		raise NotImplementedError

	# Webhooks. `webhook_secrets` holds the current secret, then the replaced one while it is accepted.

	def answer_handshake(self, request: Request, webhook_secrets: list[str]) -> Response | None:
		"""Answer the provider's check of the URL. None means that this is a delivery."""
		return None

	def verify_webhook(self, request: Request, webhook_secrets: list[str]) -> bool:
		"""Check the whole request, because some providers sign the URL or a header with the body."""
		raise NotImplementedError

	def split_webhook(self, request: Request) -> list[InboundEvent]:
		"""One event per item, each with its account. Raises ValueError for a body it cannot read."""
		raise NotImplementedError

	def get_dedupe_key(self, event: InboundEvent) -> str:
		"""The same for a repeated delivery. Built from the event when the provider sends no ID."""
		if event.event_id:
			return event.event_id
		return json.dumps([event.event_type, event.resource_type, event.resource_id, event.occurred_at])

	def acknowledge(self, events: list[InboundEvent]) -> Response:
		return Response("OK", status=200)

	# Subscriptions of one account, for a provider that has no single webhook URL per app

	def subscribe(self, access_token: str, account_id: str, webhook_url: str) -> dict | None:
		"""Subscribe the account to webhooks. None means that the app's own subscription covers it."""
		return None

	def renew_subscription(self, access_token: str, subscription: dict) -> dict | None:
		"""Extend a subscription that expires."""
		return None

	def unsubscribe(self, access_token: str, subscription: dict) -> None:
		"""End the subscription of an account that is disconnected."""


class QuickBooksAdapter(OAuthAdapter):
	"""Intuit takes the app's credentials as HTTP Basic, names the company in `realmId`, and has no PKCE."""

	site_callback_path = "/api/method/quickbooks_integration.api.oauth.callback"
	use_pkce = False
	callback_params = ("realmId",)
	revoke_url = "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"
	needs_site = True
	account_param = "realmId"
	site_webhook_path = "/api/method/quickbooks_integration.api.webhooks.receive"
	api_url = "https://quickbooks.api.intuit.com"

	def get_token_request(self, data: dict, client_id: str, client_secret: str) -> dict:
		return {"data": data, "auth": (client_id, client_secret), "headers": {"Accept": "application/json"}}

	def get_revoke_request(self, token: str, client_id: str, client_secret: str) -> dict:
		return {
			"json": {"token": token},
			"auth": (client_id, client_secret),
			"headers": {"Accept": "application/json"},
		}

	def is_account_of_token(self, access_token: str, account_id: str) -> bool:
		if not (account_id.isascii() and account_id.isdigit()):  # it goes into the URL
			return False
		response = requests.get(
			f"{self.api_url}/v3/company/{account_id}/companyinfo/{account_id}",
			headers={"Authorization": f"Bearer {access_token}", "Accept": "application/json"},
			timeout=30,
			allow_redirects=False,
		)
		if response.status_code == 429 or response.status_code >= 500:
			response.raise_for_status()
		return response.ok and bool(response.json().get("CompanyInfo"))

	def verify_webhook(self, request: Request, webhook_secrets: list[str]) -> bool:
		"""Intuit signs the body with the app's verifier token: `intuit-signature: <base64 HMAC-SHA256>`."""
		signature = request.headers.get("intuit-signature", "").encode()
		return any(
			hmac.compare_digest(
				base64.b64encode(hmac.new(secret.encode(), request.get_data(), hashlib.sha256).digest()),
				signature,
			)
			for secret in webhook_secrets
		)

	def split_webhook(self, request: Request) -> list[InboundEvent]:
		"""Intuit sends a list of CloudEvents, for all companies together. The type is `qbo.<entity>.<operation>.v1`."""
		body = json.loads(request.get_data())
		items = body if isinstance(body, list) else [body]
		return [
			InboundEvent(
				account_id=str(item["intuitaccountid"]),
				event_type=str(item.get("type") or ""),
				event_id=str(item["id"]),
				occurred_at=str(item.get("time") or ""),
				resource_type=[*str(item.get("type") or "").split("."), ""][1],
				resource_id=str(item.get("intuitentityid") or ""),
				data=item,
			)
			for item in items
			if isinstance(item, dict) and item.get("intuitaccountid") and item.get("id")
		]


class QuickBooksSandboxAdapter(QuickBooksAdapter):
	"""Intuit's sandbox companies. The same app has other keys and another verifier token there."""

	api_url = "https://sandbox-quickbooks.api.intuit.com"


class MetaAdapter(OAuthAdapter):
	"""Meta's login dialog documents no PKCE parameters; its code is still single use and bound to one server."""

	site_callback_path = "/api/method/whatsapp.whatsapp.oauth.callback"
	use_pkce = False
	needs_site = True


ADAPTERS: dict[str, type[OAuthAdapter]] = {
	"meta": MetaAdapter,
	"quickbooks": QuickBooksAdapter,
	"quickbooks-sandbox": QuickBooksSandboxAdapter,
}


def get_adapter(provider: str | None) -> OAuthAdapter:
	return ADAPTERS.get(provider, OAuthAdapter)()
