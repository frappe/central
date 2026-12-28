# Copyright (c) 2026, frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import set_request

from central.api.email_oauth import callback, get_active_providers, relay_revoke, relay_token, start
from central.api.oauth import get_active_providers as oauth_get_active_providers
from central.api.oauth import start as oauth_start
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine
from central.integrations.oauth.oauth import PROVIDER, PROVIDER_UNAVAILABLE, exchange_token
from central.integrations.oauth.setup import DEFAULT_PROVIDERS, ensure_email_oauth_providers
from central.tests.test_iam import ensure_user
from central.tests.utils import ensure_atlas_instance

ZONE = "oauth.example.test"
SITE_CALLBACK = "/api/method/frappe.integrations.frappe_providers.email_oauth.callback"
QUICKBOOKS_CALLBACK = "/api/method/quickbooks_integration.api.oauth.callback"
WHATSAPP_CALLBACK = "/api/method/whatsapp.whatsapp.oauth.callback"


def site_key_of(pilot_site: str | None) -> str | None:
	"""The key that Pilot sends for a site. Each test site name gets its own key, so two names are two sites;
	a test of a rename sends one key with two names."""
	return pilot_site and f"key:{pilot_site.lower()}"


def pilot_headers(token: str, pilot_site: str | None = None, site_key: str | None = None) -> dict:
	"""The headers of a call that Pilot forwards for a site. With no name and key, an older Pilot."""
	headers = {"X-Pilot-Token": token}
	if pilot_site:
		headers["X-Pilot-Site"] = pilot_site
	if site_key:
		headers["X-Pilot-Site-Key"] = site_key
	return headers


class TestEmailOAuth(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.enterContext(patch.object(VirtualMachine, "ensure_subscription_enabled"))
		frappe.db.set_single_value("Central Settings", "wildcard_domain", "example.test")
		ensure_email_oauth_providers()
		self.microsoft = frappe.get_doc(PROVIDER, "microsoft")
		self.microsoft.update(
			{
				"client_id": "ms-client-id",
				"client_secret": "ms-secret",
				"enabled": 1,
				"scopes": [{"scope": scope} for scope in DEFAULT_PROVIDERS["microsoft"]["scopes"]],
			}
		).save()

		# fixtures roll back only after the whole class, so each test gets its own names
		suffix = frappe.generate_hash(length=6)
		self.owner = ensure_user("oauth.owner@example.test")
		self.team = (
			frappe.get_doc(
				{
					"doctype": "Team",
					"team_name": "OAuth Team",
					"owner_user": self.owner,
					"members": [{"user": self.owner, "role": "Owner", "status": "Active"}],
				}
			)
			.insert()
			.name
		)
		region = ensure_atlas_instance("test-email-oauth", proxy_domain=ZONE)
		self.server = (
			frappe.get_doc(
				{
					"doctype": "Virtual Machine",
					"resource_id": f"vm-{suffix}",
					"team": self.team,
					"region": region,
				}
			)
			.insert()
			.name
		)
		self.site = (
			frappe.get_doc(
				{
					"doctype": "Site",
					"site_name": f"acme-{suffix}.{ZONE}",
					"team": self.team,
					"server": self.server,
				}
			)
			.insert()
			.name
		)
		self.site_key = site_key_of(self.site)
		self.token = PilotCredential.mint(
			team=self.team, pilot_credential_id=f"oauth-{suffix}", server=self.server
		)

	def as_pilot(self, path: str):
		set_request(method="POST", path=path, headers=pilot_headers(self.token, self.site, self.site_key))

	def call_start(self, return_url: str, state: str = "state-1", **kwargs) -> dict:
		self.as_pilot("/api/method/central.api.email_oauth.start")
		return start(
			provider="microsoft", state=state, code_challenge="challenge-1", return_url=return_url, **kwargs
		)

	def call_callback(self, user: str, **params) -> frappe._dict:
		frappe.set_user(user)
		frappe.local.response = frappe._dict()
		frappe.local.form_dict = frappe._dict(params)
		callback(**{k: v for k, v in params.items() if k != "realmId"})
		return frappe.local.response

	# start

	def test_start_returns_microsofts_link_for_this_sign_in(self):
		result = self.call_start(f"https://{self.site}{SITE_CALLBACK}")

		query = parse_qs(urlsplit(result["authorize_url"]).query)
		self.assertEqual(result["client_id"], "ms-client-id")
		self.assertEqual(result["scopes"], DEFAULT_PROVIDERS["microsoft"]["scopes"])
		self.assertEqual(query["state"], ["state-1"])
		self.assertEqual(query["code_challenge"], ["challenge-1"])
		self.assertEqual(query["prompt"], ["select_account"])
		self.assertNotIn("login_hint", query)
		self.assertTrue(query["redirect_uri"][0].endswith("/api/method/central.api.oauth.callback"))
		note = frappe.cache.get_value("email_oauth:state-1")
		self.assertEqual((note["team"], note["server"]), (self.team, self.server))

	def test_start_with_a_login_hint_goes_to_that_account(self):
		result = self.call_start(f"https://{self.site}{SITE_CALLBACK}", login_hint="admin@example.com")

		query = parse_qs(urlsplit(result["authorize_url"]).query)
		self.assertEqual(query["login_hint"], ["admin@example.com"])
		self.assertNotIn("prompt", query)

	def test_start_refuses_a_return_url_off_this_server(self):
		for url in (
			f"https://evil.example.com{SITE_CALLBACK}",
			f"https://{self.site}/some/other/path",
			f"https://attacker@{self.site}{SITE_CALLBACK}",
		):
			with self.subTest(url=url), self.assertRaises(frappe.PermissionError):
				self.call_start(url)

	def test_start_refuses_a_provider_without_an_app(self):
		self.as_pilot("/api/method/central.api.email_oauth.start")
		for provider in ("google", "evil"):
			with (
				self.subTest(provider=provider),
				self.assertRaisesRegex(frappe.ValidationError, PROVIDER_UNAVAILABLE),
			):
				start(
					provider=provider,
					state="s",
					code_challenge="c",
					return_url=f"https://{self.site}{SITE_CALLBACK}",
				)

	def test_start_refuses_a_disabled_provider(self):
		self.microsoft.reload().update({"enabled": 0}).save()

		with self.assertRaisesRegex(frappe.ValidationError, PROVIDER_UNAVAILABLE):
			self.call_start(f"https://{self.site}{SITE_CALLBACK}")

	# get_active_providers

	def test_get_active_providers_lists_only_the_enabled_ones(self):
		frappe.db.set_value(PROVIDER, {"name": ("!=", "microsoft")}, "enabled", 0)
		self.as_pilot("/api/method/central.api.email_oauth.get_active_providers")
		self.assertEqual(get_active_providers(), {"microsoft": None})

		self.microsoft.reload().update({"enabled": 0}).save()

		self.assertEqual(get_active_providers(), {})

	def test_get_active_providers_sends_only_googles_client_id(self):
		frappe.db.set_value(PROVIDER, {"name": ("not in", ["microsoft", "google"])}, "enabled", 0)
		saved = frappe.db.get_value(PROVIDER, "google", ["enabled", "client_id"], as_dict=True)
		self.addCleanup(frappe.db.set_value, PROVIDER, "google", saved)
		frappe.db.set_value(PROVIDER, "google", {"enabled": 1, "client_id": "google-client-id"})
		self.as_pilot("/api/method/central.api.email_oauth.get_active_providers")

		self.assertEqual(get_active_providers(), {"google": "google-client-id", "microsoft": None})

	# OAuth Provider

	def test_provider_cannot_be_enabled_without_credentials(self):
		doc = frappe.get_doc(PROVIDER, "microsoft").update({"client_id": ""})

		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_seeding_leaves_an_edited_provider_alone(self):
		self.microsoft.reload().update({"scopes": [{"scope": "openid"}]}).save()

		ensure_email_oauth_providers()

		doc = frappe.get_doc(PROVIDER, "microsoft")
		self.assertEqual(doc.get_scopes(), ["openid"])
		self.assertEqual(doc.client_id, "ms-client-id")

	def test_mail_providers_are_oauth_provider_records(self):
		self.assertEqual(PROVIDER, "OAuth Provider")
		self.assertLessEqual(set(DEFAULT_PROVIDERS), set(frappe.get_all(PROVIDER, pluck="name")))
		self.assertEqual(frappe.get_doc(PROVIDER, "microsoft").get_password("client_secret"), "ms-secret")

	def test_rename_patch_moves_secrets_left_under_the_old_name(self):
		# A run that stopped after rename_doc committed leaves the secrets under the old name.
		from frappe.query_builder import Table

		from central.patches.v0_0.rename_email_oauth_provider_to_oauth_provider import execute

		auth = Table("__Auth")
		frappe.qb.update(auth).set(auth.doctype, "Email OAuth Provider").where(
			(auth.doctype == PROVIDER) & (auth.name == "microsoft")
		).run()
		count = frappe.db.count(PROVIDER)

		execute()
		execute()

		self.assertEqual(frappe.get_doc(PROVIDER, "microsoft").get_password("client_secret"), "ms-secret")
		self.assertEqual(frappe.db.count(PROVIDER), count)
		self.assertFalse(frappe.db.exists("__Auth", {"doctype": "Email OAuth Provider"}))

	# every Pilot endpoint

	def test_endpoints_need_a_pilot_credential(self):
		calls = {
			"get_active_providers": get_active_providers,
			"start": lambda: start(
				provider="microsoft",
				state="s",
				code_challenge="c",
				return_url=f"https://{self.site}{SITE_CALLBACK}",
			),
			"relay_token": lambda: relay_token(
				provider="microsoft", grant_type="refresh_token", refresh_token="old"
			),
			"relay_revoke": lambda: relay_revoke(provider="quickbooks", token="rt"),
		}
		for name, call in calls.items():
			set_request(method="POST", path=f"/api/method/central.api.email_oauth.{name}")
			with self.subTest(endpoint=name), self.assertRaises(frappe.AuthenticationError):
				call()

	# callback

	def test_callback_gives_the_code_to_a_team_member(self):
		self.call_start(f"https://{self.site}{SITE_CALLBACK}")

		response = self.call_callback(self.owner, state="state-1", code="the-code")

		self.assertEqual(response.type, "redirect")
		self.assertEqual(parse_qs(urlsplit(response.location).query)["code"], ["the-code"])

	def test_callback_refuses_someone_outside_the_team(self):
		self.call_start(f"https://{self.site}{SITE_CALLBACK}")
		outsider = ensure_user("oauth.outsider@example.test")

		response = self.call_callback(outsider, state="state-1", code="the-code")

		query = parse_qs(urlsplit(response.location).query)
		self.assertEqual(query["error"], ["not_team_member"])
		self.assertNotIn("code", query)

	def test_callback_passes_on_a_cancelled_sign_in(self):
		self.call_start(f"https://{self.site}{SITE_CALLBACK}")

		response = self.call_callback(self.owner, state="state-1", error="access_denied")

		query = parse_qs(urlsplit(response.location).query)
		self.assertEqual(query["error"], ["access_denied"])
		self.assertNotIn("code", query)

	def test_callback_sends_a_logged_out_browser_to_log_in_and_back(self):
		self.call_start(f"https://{self.site}{SITE_CALLBACK}")

		response = self.call_callback("Guest", state="state-1", code="the-code")

		login = urlsplit(response.location)
		self.assertEqual(login.path, "/dashboard/login")
		back = urlsplit(parse_qs(login.query)["redirect-to"][0])
		self.assertEqual(back.path, "/api/method/central.api.oauth.callback")
		self.assertEqual(parse_qs(back.query), {"state": ["state-1"], "code": ["the-code"]})

		# back from the login as a team member: the code goes on to the site
		response = self.call_callback(self.owner, state="state-1", code="the-code")
		self.assertEqual(parse_qs(urlsplit(response.location).query)["code"], ["the-code"])

	def test_callback_sends_a_browser_to_log_in_only_once(self):
		self.call_start(f"https://{self.site}{SITE_CALLBACK}")
		self.call_callback("Guest", state="state-1", code="the-code")

		response = self.call_callback("Guest", state="state-1", code="the-code")

		self.assertEqual(parse_qs(urlsplit(response.location).query)["error"], ["not_team_member"])
		self.assertIsNone(frappe.cache.get_value("email_oauth:state-1"))

	def test_callback_passes_on_an_error_without_a_login(self):
		self.call_start(f"https://{self.site}{SITE_CALLBACK}")

		response = self.call_callback("Guest", state="state-1", error="access_denied")

		self.assertEqual(parse_qs(urlsplit(response.location).query)["error"], ["access_denied"])

	def test_callback_works_only_once(self):
		self.call_start(f"https://{self.site}{SITE_CALLBACK}")
		self.call_callback(self.owner, state="state-1", code="the-code")

		response = self.call_callback(self.owner, state="state-1", code="the-code")

		self.assertNotEqual(response.get("type"), "redirect")

	# relay_token

	def call_relay_token(self, microsoft_status: int, microsoft_body: dict, **params):
		post = self.enterContext(patch("central.integrations.oauth.oauth.requests.post"))
		post.return_value = Mock(ok=microsoft_status < 400, json=Mock(return_value=microsoft_body))
		self.as_pilot("/api/method/central.api.email_oauth.relay_token")
		return relay_token(provider="microsoft", **params), post

	def sign_in(self, code: str = "the-code"):
		self.call_start(f"https://{self.site}{SITE_CALLBACK}")
		self.call_callback(self.owner, state="state-1", code=code)
		frappe.set_user("Administrator")

	def test_relay_token_adds_the_secret_and_returns_microsofts_tokens(self):
		self.sign_in()

		token, post = self.call_relay_token(
			200,
			{"access_token": "at", "refresh_token": "rt"},
			grant_type="authorization_code",
			code="the-code",
			code_verifier="verifier-1",
		)

		self.assertEqual(token["access_token"], "at")
		sent = post.call_args.kwargs["data"]
		self.assertEqual((sent["client_id"], sent["client_secret"]), ("ms-client-id", "ms-secret"))
		self.assertTrue(sent["redirect_uri"].endswith("/api/method/central.api.oauth.callback"))

	def test_relay_token_swaps_a_code_only_for_the_server_whose_sign_in_got_it(self):
		self.sign_in()
		other_server = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": f"vm-other-{frappe.generate_hash(length=6)}",
				"team": self.team,
				"region": frappe.db.get_value("Virtual Machine", self.server, "region"),
			}
		).insert()
		self.token = PilotCredential.mint(
			team=self.team,
			pilot_credential_id=f"oauth-other-{frappe.generate_hash(length=6)}",
			server=other_server.name,
		)

		with self.assertRaises(frappe.PermissionError):
			self.call_relay_token(
				200,
				{"access_token": "at"},
				grant_type="authorization_code",
				code="the-code",
				code_verifier="verifier-1",
			)

	def test_relay_token_refuses_a_code_central_never_gave_out(self):
		with self.assertRaises(frappe.PermissionError):
			self.call_relay_token(
				200,
				{"access_token": "at"},
				grant_type="authorization_code",
				code="stolen-code",
				code_verifier="verifier-1",
			)

	def test_relay_token_passes_on_microsofts_error_code(self):
		with self.assertRaises(frappe.ValidationError) as caught:
			self.call_relay_token(
				400, {"error": "invalid_grant"}, grant_type="refresh_token", refresh_token="old"
			)
		self.assertIn("invalid_grant", str(caught.exception))

	# QuickBooks Online

	def enable_quickbooks(self):
		frappe.get_doc(PROVIDER, "quickbooks").update(
			{"client_id": "qb-client-id", "client_secret": "qb-secret", "enabled": 1}
		).save()

	def test_quickbooks_sign_in_skips_pkce_and_returns_the_company(self):
		self.enable_quickbooks()
		self.as_pilot("/api/method/central.api.oauth.start")
		link = start(
			provider="quickbooks",
			state="state-1",
			code_challenge="challenge-1",
			return_url=f"https://{self.site}{QUICKBOOKS_CALLBACK}",
		)
		self.assertNotIn("code_challenge", parse_qs(urlsplit(link["authorize_url"]).query))

		# a logged-out browser keeps the company through the login
		login = self.call_callback("Guest", state="state-1", code="the-code", realmId="9130").location
		back = parse_qs(urlsplit(parse_qs(urlsplit(login).query)["redirect-to"][0]).query)
		self.assertEqual(back["realmId"], ["9130"])
		response = self.call_callback(self.owner, state="state-1", code="the-code", realmId="9130")

		query = parse_qs(urlsplit(response.location).query)
		self.assertEqual((query["code"], query["realmId"]), (["the-code"], ["9130"]))

	def test_quickbooks_token_request_sends_the_secret_as_basic_auth(self):
		self.enable_quickbooks()
		post = self.enterContext(patch("central.integrations.oauth.oauth.requests.post"))
		post.return_value = Mock(ok=True, json=Mock(return_value={"access_token": "at"}))

		exchange_token("quickbooks", "refresh_token", refresh_token="old", code_verifier="v")

		sent = post.call_args.kwargs
		self.assertEqual(sent["auth"], ("qb-client-id", "qb-secret"))
		self.assertEqual(sent["data"], {"refresh_token": "old", "grant_type": "refresh_token"})

	def test_relay_revoke_revokes_at_intuit_with_the_app_secret(self):
		self.enable_quickbooks()
		post = self.enterContext(patch("central.integrations.oauth.oauth.requests.post"))
		post.return_value = Mock(ok=True)
		self.as_pilot("/api/method/central.api.oauth.relay_revoke")

		relay_revoke(provider="quickbooks", token="rt")

		self.assertEqual(post.call_args.args[0], "https://developer.api.intuit.com/v2/oauth2/tokens/revoke")
		self.assertEqual(post.call_args.kwargs["json"], {"token": "rt"})
		self.assertEqual(post.call_args.kwargs["auth"], ("qb-client-id", "qb-secret"))

	def test_relay_revoke_refuses_a_provider_without_a_revoke_url(self):
		post = self.enterContext(patch("central.integrations.oauth.oauth.requests.post"))
		self.as_pilot("/api/method/central.api.oauth.relay_revoke")

		with self.assertRaises(frappe.ValidationError):
			relay_revoke(provider="microsoft", token="rt")
		post.assert_not_called()

	# central.api.oauth: the path for every provider, and each provider's site callback

	def enable_meta(self):
		if not frappe.db.exists(PROVIDER, "meta"):
			frappe.get_doc(
				{
					"doctype": PROVIDER,
					"provider": "meta",
					"authorize_url": "https://www.facebook.com/dialog/oauth",
					"token_url": "https://graph.facebook.com/oauth/access_token",
				}
			).insert()
		meta = frappe.get_doc(PROVIDER, "meta")
		self.addCleanup(frappe.db.set_value, PROVIDER, "meta", "enabled", meta.enabled)
		meta.update({"client_id": "meta-app-id", "client_secret": "meta-secret", "enabled": 1}).save()

	def test_email_oauth_is_an_alias_of_oauth(self):
		import central.api.email_oauth
		import central.api.oauth

		for name in ("start", "get_active_providers", "callback", "relay_token", "relay_revoke"):
			old = frappe.get_attr(f"central.api.email_oauth.{name}")
			with self.subTest(endpoint=name):
				self.assertIs(old, getattr(central.api.oauth, name))
				self.assertIs(old, getattr(central.api.email_oauth, name))
				self.assertIn(old, frappe.guest_methods)

	def test_oauth_start_returns_each_provider_only_to_its_own_callback(self):
		self.enable_meta()
		self.enable_quickbooks()
		self.as_pilot("/api/method/central.api.oauth.start")
		for provider, good, bad in (
			("meta", WHATSAPP_CALLBACK, SITE_CALLBACK),
			("quickbooks", QUICKBOOKS_CALLBACK, SITE_CALLBACK),
			("microsoft", SITE_CALLBACK, WHATSAPP_CALLBACK),
		):
			with self.subTest(provider=provider):
				result = oauth_start(
					provider=provider, state="s", code_challenge="c", return_url=f"https://{self.site}{good}"
				)
				self.assertIn("authorize_url", result)
				with self.assertRaises(frappe.PermissionError):
					oauth_start(
						provider=provider,
						state="s",
						code_challenge="c",
						return_url=f"https://{self.site}{bad}",
					)

	def test_oauth_get_active_providers_includes_meta_when_enabled(self):
		frappe.db.set_value(PROVIDER, {"name": ("!=", "microsoft")}, "enabled", 0)
		self.as_pilot("/api/method/central.api.oauth.get_active_providers")
		self.assertNotIn("meta", oauth_get_active_providers())

		self.enable_meta()

		self.assertEqual(oauth_get_active_providers(), {"meta": None, "microsoft": None})
