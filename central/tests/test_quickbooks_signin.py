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
from central.integrations.oauth.oauth import PROVIDER
from central.integrations.oauth.routes import (
	ACCOUNT_IN_USE,
	ACCOUNT_NOT_CONNECTED,
	ROUTE,
	get_route_name,
	save_route,
)
from central.integrations.oauth.setup import ensure_email_oauth_providers
from central.integrations.oauth.sites import CallingSite
from central.tests import test_email_oauth, test_meta_signin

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
		self, provider: str = "quickbooks", host: str | None = None, pilot_site: str | None = None, **callback
	) -> None:
		headers = {"X-Pilot-Token": self.token, **({"X-Pilot-Site": pilot_site} if pilot_site else {})}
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
		self.as_pilot("/api/method/central.api.oauth.relay_token")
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
		for other_host, pilot_site in ((host, "third.local"), (self.site, "site.local"), (self.site, None)):
			with self.subTest(pilot_site=pilot_site):
				self.sign_in(host=other_host, pilot_site=pilot_site, realmId=self.realm_id)
				with self.assertRaisesRegex(frappe.ValidationError, f"^{ACCOUNT_IN_USE}$"):
					self.relay()
		self.assertEqual(self.get_route(), route)

	def test_the_first_site_keeps_its_record_under_each_of_its_names(self):
		domain = self.add_domain(self.site)
		for host, pilot_site in ((self.site, "site.local"), (domain, "SITE.local"), (domain, self.site)):
			with self.subTest(host=host, pilot_site=pilot_site):
				self.sign_in(host=host, pilot_site=pilot_site, realmId=self.realm_id)
				self.relay()
				route = self.get_route()
				self.assertEqual((route.site, route.site_name, route.host), (self.site, None, self.site))

	def test_a_site_of_a_server_with_no_site_record_connects(self):
		host = self.add_domain(None)
		frappe.delete_doc("Site", self.site, force=True)
		self.sign_in(host=host, pilot_site="site.local", realmId=self.realm_id)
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
		second = CallingSite(self.team, self.server, site_name="second.local", host=host)
		for pilot_site, ends in (
			(None, False),
			("site.local", False),
			(self.site, False),
			(host, False),
			("second.local", True),
		):
			with self.subTest(pilot_site=pilot_site):
				self.assertEqual(self.disconnect_as(pilot_site, second), ends)

		# now the server has two sites, so a call with no name does not show which one it is
		save_route("quickbooks", f"9{self.realm_id}", second, "secret")
		self.assertFalse(self.disconnect_as(None))
		self.assertTrue(self.disconnect_as("site.local"))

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
		save_route(
			"quickbooks", self.realm_id, CallingSite(self.team, self.server, self.other_site()), "secret"
		)
		for callback, code in (({}, ACCOUNT_MISSING), ({"realmId": self.realm_id}, ACCOUNT_IN_USE)):
			with self.subTest(code=code):
				self.sign_in(**callback)
				with self.assertRaisesRegex(frappe.ValidationError, f"^{code}$"):
					self.relay()
				self.token_call.assert_not_called()

	def refresh(self, token: str | None = None, **values) -> tuple[str | None, int]:
		"""Refresh as the connected site. Returns the new token or the refusal, and how often Intuit was called."""
		self.as_pilot("/api/method/central.api.oauth.relay_token", token)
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

		save_route("quickbooks", self.realm_id, CallingSite(self.team, self.server, self.site), "secret")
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
		site = CallingSite(self.team, self.server, self.site)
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
		save_route("quickbooks", self.realm_id, CallingSite(self.team, self.server, self.site), "secret")
		self.as_pilot("/api/method/central.api.oauth.disconnect", self.other_server_token())
		with self.assertRaises(frappe.PermissionError):
			disconnect(provider="quickbooks", account_id=self.realm_id)
		self.assertTrue(frappe.db.exists(ROUTE, self.route))

		self.as_pilot("/api/method/central.api.oauth.disconnect")
		disconnect(provider="quickbooks", account_id=self.realm_id)
		self.assertFalse(frappe.db.exists(ROUTE, self.route))

	def disconnect_as(self, pilot_site: str | None, site: CallingSite | None = None) -> bool:
		"""Disconnect as the site that Pilot names; returns whether the route ended."""
		site = site or CallingSite(self.team, self.server, self.site)
		save_route("quickbooks", self.realm_id, site, "secret")
		headers = {"X-Pilot-Token": self.token}
		if pilot_site:
			headers["X-Pilot-Site"] = pilot_site
		set_request(method="POST", path="/api/method/central.api.oauth.disconnect", headers=headers)
		try:
			disconnect(provider="quickbooks", account_id=self.realm_id)
		except frappe.PermissionError:
			pass
		return not frappe.db.exists(ROUTE, self.route)

	def test_a_site_cannot_disconnect_the_company_of_another_site_on_its_server(self):
		# with one site, an older Pilot that sends no name and the name of the image are both clear
		for pilot_site in (None, "site.local", self.site):
			with self.subTest(pilot_site=pilot_site):
				self.assertTrue(self.disconnect_as(pilot_site))
		self.assertFalse(self.disconnect_as("not-in-central.example.com"))

		other_site = self.other_site()
		for pilot_site, ends in (
			(None, False),
			("site.local", False),
			(other_site, False),
			(self.site, True),
		):
			with self.subTest(pilot_site=pilot_site, sites=2):
				self.assertEqual(self.disconnect_as(pilot_site), ends)

	def test_a_renamed_site_can_disconnect_with_its_new_name(self):
		self.other_site()
		# Central links each domain of a server to its Site record, so a domain does not prove the site
		self.assertFalse(self.disconnect_as(self.add_domain(self.site)))

		frappe.db.set_value("Site", self.site, "subdomain", "acme-books")
		zone = self.site.split(".", 1)[1]
		self.assertTrue(self.disconnect_as(f"acme-books.{zone}"))


def company_info(status: int, body: dict | None = None) -> requests.Response:
	response = requests.Response()
	response.status_code = status
	response.json = lambda: {"CompanyInfo": {"CompanyName": "Acme"}} if body is None else body
	return response
