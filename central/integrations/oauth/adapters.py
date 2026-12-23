class OAuthAdapter:
	"""Plain OAuth 2.0 with PKCE and the client secret in the token request body, as the mail providers use.
	A provider without an entry in ADAPTERS uses it."""

	site_callback_path = "/api/method/frappe.integrations.frappe_providers.email_oauth.callback"
	use_pkce = True
	callback_params: tuple[str, ...] = ()
	revoke_url: str | None = None

	def get_token_request(self, data: dict, client_id: str, client_secret: str) -> dict:
		"""Keyword arguments for `requests.post` to the provider's token URL."""
		return {"data": {**data, "client_id": client_id, "client_secret": client_secret}}

	def get_revoke_request(self, token: str, client_id: str, client_secret: str) -> dict:
		"""Keyword arguments for `requests.post` to `revoke_url`."""
		return {"data": {"token": token, "client_id": client_id, "client_secret": client_secret}}


class QuickBooksAdapter(OAuthAdapter):
	"""Intuit takes the app's credentials as HTTP Basic, names the company in `realmId`, and has no PKCE."""

	site_callback_path = "/api/method/quickbooks_integration.api.oauth.callback"
	use_pkce = False
	callback_params = ("realmId",)
	revoke_url = "https://developer.api.intuit.com/v2/oauth2/tokens/revoke"

	def get_token_request(self, data: dict, client_id: str, client_secret: str) -> dict:
		return {"data": data, "auth": (client_id, client_secret), "headers": {"Accept": "application/json"}}

	def get_revoke_request(self, token: str, client_id: str, client_secret: str) -> dict:
		return {
			"json": {"token": token},
			"auth": (client_id, client_secret),
			"headers": {"Accept": "application/json"},
		}


class MetaAdapter(OAuthAdapter):
	"""Meta's login dialog documents no PKCE parameters; its code is still single use and bound to one server."""

	site_callback_path = "/api/method/whatsapp.whatsapp.oauth.callback"
	use_pkce = False


ADAPTERS: dict[str, type[OAuthAdapter]] = {"meta": MetaAdapter, "quickbooks": QuickBooksAdapter}


def get_adapter(provider: str | None) -> OAuthAdapter:
	return ADAPTERS.get(provider, OAuthAdapter)()
