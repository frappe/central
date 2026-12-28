# Copyright (c) 2026, frappe and Contributors
# See license.txt

from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime, set_request

from central.api.oauth import disconnect, relay_token, start
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.integrations.oauth.accounts import ACCOUNT_CHECK_FAILED, ACCOUNT_MISSING, ACCOUNT_NOT_PROVED
from central.integrations.oauth.oauth import PILOT_UPDATE_REQUIRED, PROVIDER
from central.integrations.oauth.routes import (
	ACCOUNT_IN_USE,
	ACCOUNT_NOT_CONNECTED,
	ROUTE,
	get_route_name,
	save_route,
)
from central.integrations.oauth.setup import ensure_email_oauth_providers
from central.integrations.oauth.sites import CallingSite, is_host_on_server
from central.tests import test_email_oauth, test_meta_signin
from central.tests.test_email_oauth import pilot_headers, site_key_of

CALLBACK = "/api/method/quickbooks_integration.api.oauth.callback"


class TestQuickBooksSignIn(IntegrationTestCase):
	setUp_site = test_email_oauth.TestEmailOAuth.setUp
	call_callback = test_email_oauth.TestEmailOAuth.call_callback
	as_pilot = test_meta_signin.TestMetaSignIn.as_pilot
	other_site = test_meta_signin.TestMetaSignIn.other_site
	add_domain = test_meta_signin.TestMetaSignIn.add_domain

	def setUp(self):
		self.setUp_site()
		ensure_email_oauth_providers()
		for key in ("quickbooks", "quickbooks-sandbox"):
			provider = frappe.get_doc(PROVIDER, key)
			provider.update({"enabled": 1, "client_id": "intuit-id", "client_secret": "intuit-secret"})
			provider.save()
		self.realm_id = str(int(frappe.generate_hash(length=10), 16))
		self.route = get_route_name("quickbooks", self.realm_id)

	def sign_in(
		self,
		provider: str = "quickbooks",
		host: str | None = None,
		pilot_site: str | None = None,
		site_key: str | None = None,
		**callback,
	) -> None:
		"""Sign in as the site that Pilot names: this site, or `pilot_site` with its own key or `site_key`."""
		pilot_site = pilot_site or self.site
		headers = pilot_headers(self.token, pilot_site, site_key or site_key_of(pilot_site))
		self.signed_in_as = headers  # the site that starts a sign-in also swaps its code
		set_request(method="POST", path="/api/method/central.api.oauth.start", headers=headers)
		start(
			provider=provider,
			state="state-1",
			code_challenge="challenge-1",
			return_url=f"https://{host or self.site}{CALLBACK}",
		)
		self.call_callback(self.owner, state="state-1", code="intuit-code", **callback)
		frappe.set_user("Administrator")

	def relay(self, provider: str = "quickbooks", company_reply=None) -> dict:
		"""relay_token against a fake Intuit. Keeps the fake calls for a test whose relay raises."""
		self.token_call = self.enterContext(patch("central.integrations.oauth.oauth.requests.post"))
		self.token_call.return_value = Mock(
			ok=True, json=Mock(return_value={"access_token": "qb-token", "refresh_token": "qb-refresh"})
		)
		self.company_call = self.enterContext(patch("central.integrations.oauth.adapters.requests.get"))
		self.company_call.side_effect = [company_info(200) if company_reply is None else company_reply]
		path = "/api/method/central.api.oauth.relay_token"
		set_request(method="POST", path=path, headers=self.signed_in_as)
		return relay_token(provider=provider, grant_type="authorization_code", code="intuit-code")

	def test_a_sign_in_proves_the_company_and_routes_its_webhooks_to_the_site(self):
		for provider, host in (
			("quickbooks", "quickbooks.api.intuit.com"),
			("quickbooks-sandbox", "sandbox-quickbooks.api.intuit.com"),
		):
			with self.subTest(provider=provider):
				self.sign_in(provider, realmId=self.realm_id)
				result = self.relay(provider)

				self.assertEqual(
					self.company_call.call_args.args[0],
					f"https://{host}/v3/company/{self.realm_id}/companyinfo/{self.realm_id}",
				)
				self.assertEqual(
					self.company_call.call_args.kwargs["headers"]["Authorization"], "Bearer qb-token"
				)
				self.assertEqual((result["access_token"], result["account_id"]), ("qb-token", self.realm_id))
				route = frappe.get_doc(ROUTE, get_route_name(provider, self.realm_id))
				self.assertEqual((route.team, route.server, route.site), (self.team, self.server, self.site))
				self.assertEqual(route.get_password("webhook_secret"), result["webhook_secret"])

	def get_route(self):
		fields = ["site", "site_name", "host", "server"]
		return frappe.db.get_value(ROUTE, self.route, fields, as_dict=True)

	def test_a_second_site_of_a_server_connects_under_its_own_name(self):
		sites = frappe.db.count("Site")
		host = self.add_domain(self.site)  # Central links each domain of the server to its first site
		for _attempt in range(2):  # a second sign-in finds the same site
			self.sign_in(host=host, pilot_site="second.local", realmId=self.realm_id)
			self.relay()

		route = self.get_route()
		self.assertEqual(
			(route.site, route.site_name, route.host, route.server), (None, "second.local", host, self.server)
		)
		self.assertEqual(frappe.db.count("Site"), sites)
		activity = {"event": "site.account_connected", "resource_label": host, "server": self.server}
		self.assertTrue(frappe.db.exists("Activity Event", activity))

		# neither another new site nor the first site can take the company
		for other_host, pilot_site in ((host, "third.local"), (self.site, "site.local")):
			with self.subTest(pilot_site=pilot_site):
				self.sign_in(host=other_host, pilot_site=pilot_site, realmId=self.realm_id)
				with self.assertRaisesRegex(frappe.ValidationError, f"^{ACCOUNT_IN_USE}$"):
					self.relay()
		self.assertEqual(self.get_route(), route)

	def test_the_first_site_keeps_its_record_under_each_of_its_names(self):
		domain = self.add_domain(self.site)
		for host, pilot_site in ((self.site, "site.local"), (domain, "SITE.local"), (domain, self.site)):
			with self.subTest(host=host, pilot_site=pilot_site):
				self.sign_in(host=host, pilot_site=pilot_site, site_key=self.site_key, realmId=self.realm_id)
				self.relay()
				route = self.get_route()
				self.assertEqual((route.site, route.site_name, route.host), (self.site, None, self.site))

	def test_a_site_of_a_server_with_no_site_record_connects(self):
		host = self.add_domain(None)
		frappe.delete_doc("Site", self.site, force=True)
		self.sign_in(host=host, pilot_site="site.local", site_key=self.site_key, realmId=self.realm_id)
		self.relay()
		self.assertEqual((self.get_route().site_name, self.get_route().host), ("site.local", host))

	def test_a_second_site_cannot_sign_in_at_the_address_of_another_site(self):
		other_host = self.other_site()
		for host, pilot_site in (
			(self.site, "second.local"),
			(other_host, self.site),
			("not-on-this-server.example.com", "second.local"),
		):
			with self.subTest(host=host), self.assertRaises(frappe.PermissionError):
				self.sign_in(host=host, pilot_site=pilot_site)

	def test_only_the_second_site_can_disconnect_its_company(self):
		host = self.add_domain(self.site)
		second = CallingSite(
			self.team, self.server, site_name="second.local", host=host, site_key=site_key_of("second.local")
		)
		for pilot_site, ends in (
			(None, False),
			("site.local", False),
			(self.site, False),
			(host, False),
			("second.local", True),
		):
			with self.subTest(pilot_site=pilot_site):
				self.assertEqual(self.disconnect_as(pilot_site, second), ends)

	def test_a_company_the_token_cannot_read_is_not_routed(self):
		for reply, code in (
			(company_info(403), ACCOUNT_NOT_PROVED),
			(company_info(200, body={}), ACCOUNT_NOT_PROVED),
			(company_info(503), ACCOUNT_CHECK_FAILED),
			(requests.ConnectionError("down"), ACCOUNT_CHECK_FAILED),
		):
			with self.subTest(code=code, reply=reply):
				self.sign_in(realmId=self.realm_id)
				with self.assertRaisesRegex(frappe.ValidationError, f"^{code}$"):
					self.relay(company_reply=reply)
				self.assertFalse(frappe.db.exists(ROUTE, self.route))

	def test_a_company_id_that_is_no_number_is_never_put_in_a_url(self):
		self.sign_in(realmId="1/../2")
		with self.assertRaisesRegex(frappe.ValidationError, f"^{ACCOUNT_NOT_PROVED}$"):
			self.relay()
		self.company_call.assert_not_called()

	def test_a_sign_in_is_refused_before_the_code_is_used(self):
		save_route("quickbooks", self.realm_id, self.site_of(self.other_site()), "secret")
		for callback, code in (({}, ACCOUNT_MISSING), ({"realmId": self.realm_id}, ACCOUNT_IN_USE)):
			with self.subTest(code=code):
				self.sign_in(**callback)
				with self.assertRaisesRegex(frappe.ValidationError, f"^{code}$"):
					self.relay()
				self.token_call.assert_not_called()

	def refresh(
		self, token: str | None = None, pilot_site: str | None = None, site_key: str | None = None, **values
	) -> tuple[str | None, int]:
		"""Refresh as a site, by default the connected one. Returns the new token or the refusal, and how often
		Intuit was called."""
		pilot_site = pilot_site or self.site
		headers = pilot_headers(token or self.token, pilot_site, site_key or site_key_of(pilot_site))
		set_request(method="POST", path="/api/method/central.api.oauth.relay_token", headers=headers)
		with patch("central.integrations.oauth.oauth.requests.post") as post:
			post.return_value = Mock(ok=True, json=Mock(return_value={"access_token": "new-token"}))
			body = {"account_id": self.realm_id, "webhook_secret": "secret", **values}
			try:
				token = relay_token(
					provider="quickbooks", grant_type="refresh_token", refresh_token="old", **body
				)
			except frappe.ValidationError as e:
				return str(e), post.call_count
			sent = post.call_args.kwargs["data"]
			self.assertEqual(sent, {"grant_type": "refresh_token", "refresh_token": "old"})
			return token["access_token"], post.call_count

	def test_only_the_connected_site_can_refresh_the_token(self):
		refused = (ACCOUNT_NOT_CONNECTED, 0)
		self.assertEqual(self.refresh(), refused)  # no route

		save_route(
			"quickbooks",
			self.realm_id,
			CallingSite(self.team, self.server, self.site, site_key=self.site_key),
			"secret",
		)
		self.assertEqual(self.refresh(), ("new-token", 1))
		for name, values in (
			("no account", {"account_id": None}),
			("another account", {"account_id": f"9{self.realm_id}"}),
			("no secret", {"webhook_secret": None}),
			("another secret", {"webhook_secret": "other"}),
			("a secret that is not ASCII", {"webhook_secret": "sécret"}),
			("another server with the secret", {"token": self.other_server_token()}),
		):
			with self.subTest(name):
				self.assertEqual(self.refresh(**values), refused)

	def test_a_refresh_accepts_the_previous_secret_for_a_day(self):
		site = CallingSite(self.team, self.server, self.site, site_key=self.site_key)
		save_route("quickbooks", self.realm_id, site, "secret")
		save_route("quickbooks", self.realm_id, site, "new secret")
		self.assertEqual(self.refresh()[0], "new-token")
		self.assertEqual(self.refresh(webhook_secret="new secret")[0], "new-token")

		frappe.db.set_value(ROUTE, self.route, "proved_at", add_to_date(now_datetime(), hours=-25))
		self.assertEqual(self.refresh()[0], ACCOUNT_NOT_CONNECTED)
		self.assertEqual(self.refresh(webhook_secret="new secret")[0], "new-token")

	def test_a_network_error_at_intuit_hides_the_request(self):
		self.sign_in(realmId=self.realm_id)
		self.as_pilot("/api/method/central.api.oauth.relay_token")
		with (
			patch(
				"central.integrations.oauth.oauth.requests.post", side_effect=requests.ConnectionError("down")
			),
			self.assertRaisesRegex(frappe.ValidationError, "did not answer"),
		):
			relay_token(provider="quickbooks", grant_type="authorization_code", code="intuit-code")

	def site_of(self, site: str) -> CallingSite:
		return CallingSite(self.team, self.server, site, site_key=site_key_of(site))

	def other_server_token(self) -> str:
		"""The Pilot credential of another server of the same team."""
		other_server = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": f"vm-{frappe.generate_hash(length=6)}",
				"team": self.team,
				"region": frappe.db.get_value("Virtual Machine", self.server, "region"),
			}
		).insert()
		return PilotCredential.mint(
			team=self.team,
			pilot_credential_id=f"oauth-{frappe.generate_hash(length=6)}",
			server=other_server.name,
		)

	def test_only_the_server_of_the_route_can_disconnect_the_company(self):
		save_route(
			"quickbooks",
			self.realm_id,
			CallingSite(self.team, self.server, self.site, site_key=self.site_key),
			"secret",
		)
		self.as_pilot("/api/method/central.api.oauth.disconnect", self.other_server_token())
		with self.assertRaisesRegex(frappe.ValidationError, f"^{ACCOUNT_NOT_CONNECTED}$"):
			disconnect(provider="quickbooks", account_id=self.realm_id)
		self.assertTrue(frappe.db.exists(ROUTE, self.route))

		self.as_pilot("/api/method/central.api.oauth.disconnect")
		disconnect(provider="quickbooks", account_id=self.realm_id)
		self.assertFalse(frappe.db.exists(ROUTE, self.route))

	def disconnect_as(
		self, pilot_site: str | None, site: CallingSite | None = None, site_key: str | None = None
	) -> bool:
		"""Disconnect as the site that Pilot names, with its own key or `site_key`; returns whether the route
		ended. With no name, an older Pilot."""
		site = site or CallingSite(self.team, self.server, self.site, site_key=self.site_key)
		save_route("quickbooks", self.realm_id, site, "secret")
		headers = pilot_headers(self.token, pilot_site, site_key or site_key_of(pilot_site))
		set_request(method="POST", path="/api/method/central.api.oauth.disconnect", headers=headers)
		try:
			disconnect(provider="quickbooks", account_id=self.realm_id)
		except frappe.ValidationError as e:
			self.assertEqual(str(e), ACCOUNT_NOT_CONNECTED, "a code, so the site does not retry")
		return not frappe.db.exists(ROUTE, self.route)

	def test_a_site_cannot_disconnect_the_company_of_another_site_on_its_server(self):
		other_site = self.other_site()
		for pilot_site, site_key, ends in (
			(None, None, False),  # an older Pilot
			(other_site, None, False),
			("site.local", None, False),  # another site that the server calls by the image's name
			("site.local", self.site_key, True),  # this site under the image's name
			(self.site, None, True),
		):
			with self.subTest(pilot_site=pilot_site, site_key=site_key):
				self.assertEqual(self.disconnect_as(pilot_site, site_key=site_key), ends)

	def test_a_renamed_site_can_disconnect_with_its_new_name(self):
		self.assertTrue(self.disconnect_as("renamed.local", site_key=self.site_key))

	def test_a_refresh_follows_a_renamed_site(self):
		second = CallingSite(
			self.team,
			self.server,
			site_name="second.local",
			host=self.add_domain(self.site),
			site_key=site_key_of("second.local"),
		)
		save_route("quickbooks", self.realm_id, second, "secret")
		self.assertEqual(self.refresh(pilot_site="renamed.local", site_key=second.site_key)[0], "new-token")
		self.assertEqual(self.get_route().site_name, "renamed.local")

	def test_a_rename_never_moves_a_route_onto_or_off_a_site_record(self):
		# delivery trusts the host of a route with a Site record, so a rename must not pair one with a domain
		domain = self.add_domain(self.site)
		second = CallingSite(
			self.team,
			self.server,
			site_name="second.local",
			host=domain,
			site_key=site_key_of("second.local"),
		)
		record = CallingSite(self.team, self.server, self.site, host=self.site, site_key=self.site_key)
		for owner, pilot_site in ((second, self.site), (second, "site.local"), (record, "renamed.local")):
			with self.subTest(owner=owner.site or owner.site_name, pilot_site=pilot_site):
				frappe.db.delete(ROUTE, self.route)
				save_route("quickbooks", self.realm_id, owner, "secret")
				self.assertEqual(self.refresh(pilot_site=pilot_site, site_key=owner.site_key)[0], "new-token")
				route = self.get_route()
				self.assertEqual(
					(route.site, route.site_name, route.host), (owner.site, owner.site_name, owner.host)
				)

	def test_a_route_with_a_site_record_goes_only_to_its_address(self):
		route = frappe._dict(site=self.site, host=self.add_domain(self.site), server=self.server)
		self.assertFalse(is_host_on_server(route))
		self.assertTrue(is_host_on_server(route.update(host=self.site)))

	def test_another_site_of_the_server_cannot_swap_the_code(self):
		self.sign_in(realmId=self.realm_id)
		other_site = self.other_site()
		headers = pilot_headers(self.token, other_site, site_key_of(other_site))
		set_request(method="POST", path="/api/method/central.api.oauth.relay_token", headers=headers)
		with patch("central.integrations.oauth.oauth.requests.post") as post:
			with self.assertRaisesRegex(frappe.PermissionError, "not given to this site"):
				relay_token(provider="quickbooks", grant_type="authorization_code", code="intuit-code")
			post.assert_not_called()
		self.assertFalse(frappe.db.exists(ROUTE, self.route))

	def test_a_copy_of_the_site_cannot_refresh_with_the_copied_secret(self):
		save_route("quickbooks", self.realm_id, self.site_of(self.site), "secret")
		self.assertEqual(self.refresh(pilot_site="copy.local"), (ACCOUNT_NOT_CONNECTED, 0))
		self.assertEqual(self.refresh(pilot_site=self.site, site_key="key:copy"), (ACCOUNT_NOT_CONNECTED, 0))
		self.assertEqual(self.refresh()[0], "new-token")

	def test_an_older_pilot_is_refused_before_intuit(self):
		set_request(
			method="POST", path="/api/method/central.api.oauth.start", headers=pilot_headers(self.token)
		)
		with self.assertRaisesRegex(frappe.ValidationError, f"^{PILOT_UPDATE_REQUIRED}$"):
			start(
				provider="quickbooks",
				state="state-1",
				code_challenge="",
				return_url=f"https://{self.site}{CALLBACK}",
			)


def company_info(status: int, body: dict | None = None) -> requests.Response:
	response = requests.Response()
	response.status_code = status
	response.json = lambda: {"CompanyInfo": {"CompanyName": "Acme"}} if body is None else body
	return response
