import socket
from http import HTTPStatus
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe
import httpx
import requests
from atlas_proxy_client.api.domains import delete_domain, patch_domain
from atlas_proxy_client.api.sites import patch_site
from atlas_proxy_client.types import Response
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from central.infrastructure.doctype.region.region import Region
from central.infrastructure.doctype.site_domain.site_domain import (
	MAXIMUM_ATTEMPTS,
	VERIFICATION_RECORD,
	DomainNotVerifiedError,
	SiteDomain,
	release_held_routes,
	remove_server_routes,
	retry_failed,
)
from central.integrations.proxy import (
	PRE_AUTHORIZE_PATH,
	ProxyClient,
	ProxyError,
	get_pre_authorized_zone,
)
from central.tests.test_iam import ensure_user
from central.tests.utils import ensure_atlas_instance

WILDCARD = "example.test"
GET_PROXY_CLIENT = "central.infrastructure.doctype.site_domain.site_domain.Region.get_proxy_client"
RESOLVE_TXT = "central.infrastructure.doctype.site_domain.site_domain._resolve_txt"
PRE_AUTHORIZED_ZONE = "central.infrastructure.doctype.site_domain.site_domain.get_pre_authorized_zone"
GETADDRINFO = "central.integrations.proxy.socket.getaddrinfo"
SEND_REQUEST = "central.integrations.proxy.send_limited_request"
# Globally routable addresses. Documentation ranges such as 203.0.113.0/24 and 2001:db8::/32 are
# not global, so the pre-authorize check refuses them.
PUBLIC_IPV4 = "93.184.215.14"
PUBLIC_IPV6 = "2606:2800:21f:cb07:6820:80da:af6b:8b2c"
FRAPPE_CLOUD_IPV6 = "fdaa:1:0:2a::1"


class TestSiteDomain(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Central Settings", "wildcard_domain", WILDCARD)
		self.suffix = frappe.generate_hash(length=8)
		self.zone = f"sd-{self.suffix}.{WILDCARD}"
		self.region = ensure_atlas_instance(f"sd-{self.suffix}", proxy_domain=self.zone)
		self.owner = ensure_user("site.domain.owner@example.test")
		self.viewer = ensure_user("site.domain.viewer@example.test")
		self.team = self._team("Site Domain A", self.viewer, "Viewer")
		self.other_team = self._team("Site Domain B", self.owner, "Owner")
		self.server = self._server("a", self.team, "2001:db8::10")

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_one_label_below_the_zone_is_a_site(self):
		route = self._route(f"erp-{self.suffix}.{self.zone}")

		self.assertEqual(route.route_type, "Site")
		self.assertEqual(route.site_label, f"erp-{self.suffix}")

	def test_a_name_outside_the_zone_is_a_custom_domain(self):
		route = self._route(f"WWW.Shop-{self.suffix}.com.")

		self.assertEqual(route.route_type, "Domain")
		self.assertEqual(route.domain, f"www.shop-{self.suffix}.com")

	def test_invalid_names_are_refused(self):
		for domain in (
			self.zone,
			f"a.b.{self.zone}",
			f"proxy.{self.zone}",
			f"proxy-001.{self.zone}",
			"*.x.com",
		):
			with self.subTest(domain=domain), self.assertRaises(frappe.ValidationError):
				self._route(domain)

	def test_validate_only_alphanumeric_names(self):
		# A Site Domain name is DNS labels only: letters, digits, and hyphens, joined by dots.
		# Regression: register ran verify_ownership before validate, so a crafted name reached the
		# TXT lookup and the HTTP request. The desk insert and both Pilot calls must refuse it first.
		credential = self._credential(self.server)
		operations = {
			"insert": self._route,
			"domain_records": lambda domain: SiteDomain.get_dns_records(credential, domain),
			"register": lambda domain: SiteDomain.register(credential, domain),
		}
		names = (
			"10.0.0.5:8000/admin/x?.attacker.com",
			"169.254.169.254/latest/meta-data?.attacker.com",
			"shop_1.com",
			"bücher.de",
			# An IPv4 address and its integer form are not hostnames.
			"93.184.215.14",
			"2130706433",
			# Every label is valid, but the name is one character over the 140 the name column holds.
			f"{'a' * 63}.{'b' * 63}.{'c' * 9}.com",
		)

		with patch(RESOLVE_TXT) as resolve_txt, patch(PRE_AUTHORIZED_ZONE) as pre_authorized_zone:
			for domain in names:
				for operation, call in operations.items():
					with (
						self.subTest(domain=domain, operation=operation),
						self.assertRaisesRegex(frappe.ValidationError, "without a wildcard, URL, or port"),
					):
						call(domain)

		resolve_txt.assert_not_called()
		pre_authorized_zone.assert_not_called()
		for domain in names:
			self.assertFalse(frappe.db.exists("Site Domain", domain))

	def test_server_of_another_team_is_refused(self):
		other_asset = self._server("b", self.other_team, "2001:db8::11")

		with self.assertRaises(frappe.ValidationError):
			self._route(f"x-{self.suffix}.com", server=other_asset, team=self.team)

	def test_apply_routes_the_server_address(self):
		route = self._route(f"erp-{self.suffix}.{self.zone}")
		proxy = MagicMock()

		with patch(GET_PROXY_CLIENT, return_value=proxy):
			route.apply()

		proxy.set_site.assert_called_once_with(f"erp-{self.suffix}", "2001:db8::10")
		proxy.set_domain.assert_not_called()
		route.reload()
		self.assertEqual((route.status, route.attempts, route.ipv6_address), ("Active", 0, "2001:db8::10"))
		self.assertIsNone(route.failure_reason)

	def test_apply_records_the_failure_reason(self):
		route = self._route(f"fail-{self.suffix}.com")
		proxy = MagicMock()
		proxy.set_domain.side_effect = ProxyError("HTTP 503: not ready")

		with patch(GET_PROXY_CLIENT, return_value=proxy):
			route.apply()

		route.reload()
		self.assertEqual((route.status, route.attempts), ("Failed", 1))
		self.assertEqual(
			route.failure_reason,
			"Could not update this route. It will retry automatically.",
		)
		self.assertIn("HTTP 503", route.diagnostic)

	def test_apply_records_an_unreachable_proxy(self):
		route = self._route(f"down-{self.suffix}.com")
		proxy = MagicMock()
		proxy.set_domain.side_effect = httpx.ConnectError("connection refused")

		with patch(GET_PROXY_CLIENT, return_value=proxy):
			route.apply()

		route.reload()
		self.assertEqual(route.status, "Failed")
		self.assertIn("connection refused", route.diagnostic)

	def test_apply_fails_without_a_server_address(self):
		server = self._server("c", self.team, None)
		route = self._route(f"noip-{self.suffix}.com", server=server)

		with patch(GET_PROXY_CLIENT) as get_proxy_client:
			route.apply()

		get_proxy_client.assert_not_called()
		self.assertEqual(frappe.db.get_value("Site Domain", route.name, "status"), "Failed")

	def test_scheduler_stops_at_the_attempt_limit(self):
		retried = self._route(f"retry-{self.suffix}.com")
		retried.db_set({"status": "Failed", "attempts": MAXIMUM_ATTEMPTS - 1})
		exhausted = self._route(f"done-{self.suffix}.com")
		exhausted.db_set({"status": "Failed", "attempts": MAXIMUM_ATTEMPTS})
		proxy = MagicMock()

		with patch(GET_PROXY_CLIENT, return_value=proxy), patch.object(frappe.db, "commit"):
			retry_failed()

		routed = {call.args[0] for call in proxy.set_domain.call_args_list}
		self.assertIn(retried.domain, routed)
		self.assertNotIn(exhausted.domain, routed)

	def test_delete_removes_the_route_from_the_proxy(self):
		route = self._route(f"gone-{self.suffix}.com")
		proxy = MagicMock()

		with patch(GET_PROXY_CLIENT, return_value=proxy):
			route.delete()

		proxy.delete_domain.assert_called_once_with(route.domain)
		self.assertFalse(frappe.db.exists("Site Domain", route.name))

	def test_delete_is_refused_when_the_proxy_fails(self):
		route = self._route(f"stay-{self.suffix}.com")
		proxy = MagicMock()
		proxy.delete_domain.side_effect = ProxyError("refused")

		with patch(GET_PROXY_CLIENT, return_value=proxy), self.assertRaises(ProxyError):
			route.delete()

		self.assertTrue(frappe.db.exists("Site Domain", route.name))

	def test_terminating_a_server_removes_its_routes(self):
		site = self._route(f"erp-{self.suffix}.{self.zone}")
		domain = self._route(f"shop-{self.suffix}.com")
		proxy = MagicMock()
		server = frappe.get_doc("Virtual Machine", self.server.name)
		server.status = "Terminated"

		with (
			patch(GET_PROXY_CLIENT, return_value=proxy),
			patch.object(frappe.db, "commit"),
			patch("frappe.enqueue", side_effect=_run_route_removal),
		):
			server.save(ignore_permissions=True)

		proxy.delete_site.assert_called_once_with(site.site_label)
		proxy.delete_domain.assert_called_once_with(domain.domain)
		self.assertFalse(frappe.db.exists("Site Domain", {"server": self.server.name}))

	def test_a_held_site_label_keeps_its_name_and_redirects_to_the_deleted_page(self):
		route = self._held_route(trial_deletes_on=nowdate())
		proxy = MagicMock()

		with patch(GET_PROXY_CLIENT, return_value=proxy), patch.object(frappe.db, "commit"):
			remove_server_routes(self.server.name)

		proxy.set_site.assert_called_once_with(route.site_label, route.get_page_url("deleted", route.domain))
		proxy.delete_site.assert_not_called()
		self.assertEqual(frappe.db.get_value("Site Domain", route.name, "status"), "Active")

	def test_a_closed_trial_site_redirects_its_own_host_and_stops_its_custom_domain(self):
		site = self._site(self.server, f"shop-{self.suffix}")
		domain = self._route(f"shop-{self.suffix}.com")
		domain.db_set("site", site.name)
		host_label = site.name.split(".", 1)[0]
		proxy = MagicMock()

		site.db_set("trial_site_closed", 1)
		with patch(GET_PROXY_CLIENT, return_value=proxy):
			SiteDomain.apply_site_routes(site.name)

		proxy.set_site.assert_called_once_with(host_label, SiteDomain.get_page_url("closed", site.name))
		proxy.delete_domain.assert_called_once_with(domain.domain)
		proxy.set_domain.assert_not_called()

		proxy.reset_mock()
		site.db_set("trial_site_closed", 0)
		with patch(GET_PROXY_CLIENT, return_value=proxy):
			SiteDomain.apply_site_routes(site.name)

		proxy.delete_site.assert_called_once_with(host_label)
		proxy.set_domain.assert_called_once_with(domain.domain, "2001:db8::10")

	def test_terminating_a_closed_trial_server_removes_its_host_redirect(self):
		site = self._site(self.server, f"shop-{self.suffix}")
		site.db_set("trial_site_closed", 1)
		self.server.db_set("status", "Terminated")
		proxy = MagicMock()

		with patch(GET_PROXY_CLIENT, return_value=proxy), patch.object(frappe.db, "commit"):
			remove_server_routes(self.server.name)

		proxy.delete_site.assert_called_once_with(site.name.split(".", 1)[0])
		proxy.set_site.assert_not_called()

	def test_a_held_site_label_is_freed_after_the_deleted_page_days(self):
		route = self._held_route(trial_deletes_on=add_days(nowdate(), -7))
		proxy = MagicMock()

		with patch(GET_PROXY_CLIENT, return_value=proxy), patch.object(frappe.db, "commit"):
			release_held_routes()

		proxy.delete_site.assert_called_once_with(route.site_label)
		self.assertFalse(frappe.db.exists("Site Domain", route.name))

	def test_the_unavailable_page_shows_only_a_valid_site_address(self):
		from central.www import site_unavailable

		for site, shown in (("acme.frappe.cloud", "acme.frappe.cloud"), ("<b>x</b>", "this domain")):
			frappe.local.form_dict = frappe._dict(state="deleted", site=site)
			context = frappe._dict()
			site_unavailable.get_context(context)
			self.assertEqual((context.state, context.site), ("deleted", shown))

	def test_retry_is_post_only(self):
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[SiteDomain.retry], ("POST",))

	def test_a_failed_route_removal_stays_until_a_retry_removes_it(self):
		route = self._route(f"stuck-{self.suffix}.com")
		self.server.db_set("status", "Terminated")
		proxy = MagicMock()
		proxy.delete_domain.side_effect = ProxyError("HTTP 503: not ready")

		with patch(GET_PROXY_CLIENT, return_value=proxy), patch.object(frappe.db, "commit"):
			remove_server_routes(self.server.name)

		route.reload()
		self.assertEqual((route.status, route.attempts), ("Failed", 1))
		self.assertEqual(
			route.failure_reason,
			"Could not remove this route. It will retry automatically.",
		)
		self.assertIn("HTTP 503", route.diagnostic)

		proxy.delete_domain.side_effect = None
		with patch(GET_PROXY_CLIENT, return_value=proxy), patch.object(frappe.db, "commit"):
			retry_failed()

		proxy.set_domain.assert_not_called()
		self.assertFalse(frappe.db.exists("Site Domain", route.name))

	def test_route_removal_runs_as_the_user_that_queued_it(self):
		"""A region report runs as Guest, and a console terminate as a team member. Neither may
		delete a route, yet the job they queue must still remove it."""
		self.server.db_set("status", "Terminated")
		proxy = MagicMock()

		for label, user in (("guest", "Guest"), ("member", self.viewer)):
			with self.subTest(user=user):
				route = self._route(f"{label}-{self.suffix}.com")
				frappe.set_user(user)
				with patch(GET_PROXY_CLIENT, return_value=proxy), patch.object(frappe.db, "commit"):
					remove_server_routes(self.server.name)

				frappe.set_user("Administrator")
				self.assertFalse(frappe.db.exists("Site Domain", route.name))

	def test_team_members_read_only_their_team_routes(self):
		own = self._route(f"own-{self.suffix}.com")
		other = self._route(
			f"other-{self.suffix}.com", server=self._server("d", self.other_team, "2001:db8::12")
		)

		frappe.set_user(self.viewer)
		names = set(frappe.get_list("Site Domain", pluck="name"))

		self.assertIn(own.name, names)
		self.assertNotIn(other.name, names)
		self.assertTrue(frappe.has_permission("Site Domain", "read", own.name))
		self.assertFalse(frappe.has_permission("Site Domain", "read", other.name))
		self.assertFalse(frappe.has_permission("Site Domain", "write", own.name))

	def test_a_site_needs_no_dns_records_and_registers_directly(self):
		credential = self._credential(self.server)
		domain = f"shop-{self.suffix}.{self.zone}"
		proxy = MagicMock()

		self.assertEqual(SiteDomain.get_dns_records(credential, domain), {})
		with patch(GET_PROXY_CLIENT, return_value=proxy):
			SiteDomain.register(credential, domain)

		proxy.set_site.assert_called_once_with(f"shop-{self.suffix}", "2001:db8::10")
		self.assertEqual(frappe.db.get_value("Site Domain", domain, "status"), "Active")

	def test_the_routed_names_of_a_server_need_no_proxy_call(self):
		"""The region answers `admin-vm-*` and `site-*` from the label itself."""
		credential = self._credential(self.server)
		proxy = MagicMock()

		for domain in self._routed_names():
			with self.subTest(domain=domain), patch(GET_PROXY_CLIENT, return_value=proxy):
				SiteDomain.register(credential, domain)
				SiteDomain.deregister(credential, domain)

			self.assertFalse(frappe.db.exists("Site Domain", domain))

		proxy.set_site.assert_not_called()
		proxy.delete_site.assert_not_called()

	def test_a_routed_name_takes_no_record(self):
		for domain in self._routed_names():
			with self.subTest(domain=domain), self.assertRaises(frappe.ValidationError):
				self._route(domain)

	def test_a_routed_name_of_another_server_is_refused(self):
		other = self._server("f", self.team, "2001:db8::20")
		domain = self._routed_names(other)[0]

		with self.assertRaises(frappe.ValidationError):
			SiteDomain.register(self._credential(self.server), domain)

		self.assertFalse(frappe.db.exists("Site Domain", domain))

	def test_a_routed_name_outside_the_zone_is_a_custom_domain(self):
		route = self._route(f"admin-vm-{self.suffix}.example.com")

		self.assertEqual(route.route_type, "Domain")
		self.assertFalse(route.is_auto_routed)

	def test_a_route_names_the_site_its_server_runs(self):
		"""A Pilot only knows its machine, so the site comes from the machine."""
		site = frappe.get_doc(
			{
				"doctype": "Site",
				"site_name": f"site-{self.suffix}.{self.zone}",
				"team": self.team,
				"server": self.server.name,
			}
		).insert(ignore_permissions=True)

		route = SiteDomain.new_for_pilot(self._credential(self.server), f"www.own-{self.suffix}.com")

		self.assertEqual(route.site, site.name)

	def test_a_domain_registers_after_its_dns_records_match(self):
		credential = self._credential(self.server)
		domain = f"www.shop-{self.suffix}.com"
		records = SiteDomain.get_dns_records(credential, domain)["cname"]
		token = records[1]["value"]
		txt = {f"{VERIFICATION_RECORD}.{domain}": [token]}

		self.assertEqual(records[0], {"type": "CNAME", "host": domain, "value": f"proxy.{self.zone}"})
		self.assertEqual(SiteDomain.get_dns_records(credential, domain)["cname"][1]["value"], token)
		with (
			patch(RESOLVE_TXT, side_effect=lambda name: txt.get(name, [])),
			patch(PRE_AUTHORIZED_ZONE, return_value=self.zone),
			patch(GET_PROXY_CLIENT, return_value=MagicMock()),
		):
			SiteDomain.register(credential, domain)

		self.assertEqual(frappe.db.get_value("Site Domain", domain, "status"), "Active")

	def test_a_domain_is_not_recorded_until_verified(self):
		credential = self._credential(self.server)
		domain = f"www.wait-{self.suffix}.com"

		with self.assertRaises(DomainNotVerifiedError):
			SiteDomain.register(credential, domain)

		SiteDomain.get_dns_records(credential, domain)
		with patch(RESOLVE_TXT, return_value=[]), self.assertRaises(DomainNotVerifiedError):
			SiteDomain.register(credential, domain)

		self.assertFalse(frappe.db.exists("Site Domain", domain))

	def test_a_domain_that_misses_the_region_proxy_is_refused(self):
		credential = self._credential(self.server)
		domain = f"elsewhere-{self.suffix}.com"
		token = SiteDomain.get_dns_records(credential, domain)["cname"][1]["value"]

		for zone in ("", f"other.{WILDCARD}"):
			with (
				self.subTest(zone=zone),
				patch(RESOLVE_TXT, return_value=[token]),
				patch(PRE_AUTHORIZED_ZONE, return_value=zone),
				self.assertRaisesRegex(DomainNotVerifiedError, f"does not point to proxy.{self.zone}"),
			):
				SiteDomain.register(credential, domain)

		self.assertFalse(frappe.db.exists("Site Domain", domain))

	def test_a_route_of_another_server_is_refused(self):
		route = self._route(f"taken-{self.suffix}.{self.zone}")
		other = self._credential(self._server("e", self.team, "2001:db8::13"))

		with self.assertRaises(frappe.DuplicateEntryError):
			SiteDomain.register(other, route.domain)
		with self.assertRaises(frappe.PermissionError):
			SiteDomain.deregister(other, route.domain)

		self.assertTrue(frappe.db.exists("Site Domain", route.name))

	def test_a_name_another_server_chose_is_refused(self):
		"""A Site holds its chosen name before its rename routes it."""
		self._site(self._server("g", self.team, "2001:db8::21"), subdomain=f"chosen-{self.suffix}")
		domain = f"chosen-{self.suffix}.{self.zone}"

		with patch(GET_PROXY_CLIENT, return_value=MagicMock()), self.assertRaises(frappe.DuplicateEntryError):
			SiteDomain.register(self._credential(self.server), domain)

		self.assertFalse(frappe.db.exists("Site Domain", domain))

	def test_dns_records_refuse_a_name_another_server_holds(self):
		"""A Pilot asks for records before it creates a site, so it can refuse the name at once."""
		route = self._route(f"held-{self.suffix}.{self.zone}")
		other = self._credential(self._server("h", self.team, "2001:db8::22"))

		with self.assertRaisesRegex(frappe.DuplicateEntryError, "already registered"):
			SiteDomain.get_dns_records(other, route.domain)

	def test_dns_records_refuse_a_name_another_server_chose(self):
		self._site(self._server("i", self.team, "2001:db8::23"), subdomain=f"picked-{self.suffix}")

		with self.assertRaisesRegex(frappe.DuplicateEntryError, "already registered"):
			SiteDomain.get_dns_records(self._credential(self.server), f"picked-{self.suffix}.{self.zone}")

	def test_dns_records_accept_a_name_the_server_holds(self):
		route = self._route(f"own-{self.suffix}.{self.zone}")

		self.assertEqual(SiteDomain.get_dns_records(self._credential(self.server), route.domain), {})

	def test_a_server_registers_the_name_its_own_site_chose(self):
		self._site(self.server, subdomain=f"mine-{self.suffix}")
		domain = f"mine-{self.suffix}.{self.zone}"

		with patch(GET_PROXY_CLIENT, return_value=MagicMock()):
			SiteDomain.register(self._credential(self.server), domain)

		self.assertEqual(frappe.db.get_value("Site Domain", domain, "status"), "Active")

	def test_deregister_removes_the_route(self):
		route = self._route(f"bye-{self.suffix}.com")
		proxy = MagicMock()

		with patch(GET_PROXY_CLIENT, return_value=proxy):
			SiteDomain.deregister(self._credential(self.server), route.domain)
			SiteDomain.deregister(self._credential(self.server), route.domain)

		proxy.delete_domain.assert_called_once_with(route.domain)
		self.assertFalse(frappe.db.exists("Site Domain", route.name))

	def _routed_names(self, server=None) -> tuple[str, str]:
		"""The admin and site hostnames the region routes to a server without a map entry."""
		server = server or self.server
		instance = frappe.get_doc("Region", self.region)
		return (
			instance.get_vm_admin_host(server.ipv6_address),
			instance.get_vm_site_host(server.ipv6_address),
		)

	def _credential(self, server):
		return SimpleNamespace(team=server.team, server=server.name, pilot_credential_id=f"pc-{server.name}")

	def _route(self, domain: str, server=None, team: str | None = None):
		server = server or self.server
		return frappe.get_doc(
			{
				"doctype": "Site Domain",
				"domain": domain,
				"team": team or server.team,
				"region": self.region,
				"server": server.name,
			}
		).insert(ignore_permissions=True)

	def _held_route(self, trial_deletes_on: str):
		"""The site label of a trial that Central deleted on `trial_deletes_on` with a kept backup, on a
		terminated server."""
		site = self._site(self.server, f"held-{self.suffix}")
		site.db_set(
			{
				"trial_state": "Deleted",
				"trial_deletes_on": trial_deletes_on,
				"trial_backup_deletes_on": add_days(nowdate(), 30),
			}
		)
		route = self._route(f"held-{self.suffix}.{self.zone}")
		route.db_set({"site": site.name, "status": "Active"})
		self.server.db_set("status", "Terminated")
		return route

	def _site(self, server, subdomain: str):
		return frappe.get_doc(
			{
				"doctype": "Site",
				"site_name": f"site-{server.name}.{self.zone}",
				"team": server.team,
				"server": server.name,
				"subdomain": subdomain,
			}
		).insert(ignore_permissions=True)

	def _team(self, label: str, user: str, role: str) -> str:
		members = [{"user": self.owner, "role": "Owner", "status": "Active"}]
		if user != self.owner:
			members.append({"user": user, "role": role, "status": "Active"})
		team = frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": f"{label} {self.suffix}",
				"owner_user": self.owner,
				"members": members,
			}
		)
		return team.insert().name

	def _server(self, label: str, team: str, ipv6_address: str | None):
		return frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": f"vm-sd-{label}-{self.suffix}",
				"team": team,
				"region": self.region,
				"status": "Running",
				"ipv6_address": ipv6_address,
			}
		).insert(ignore_permissions=True)


def _run_route_removal(method, **kwargs):
	"""Run the route-removal job inline, as the worker would after commit."""
	if isinstance(method, str) and method.endswith("remove_server_routes"):
		remove_server_routes(kwargs["server"])


def _answer(text: str, status_code: int = 200) -> SimpleNamespace:
	return SimpleNamespace(text=text, status_code=status_code)


def _resolved(*addresses: str) -> list[tuple]:
	"""A socket.getaddrinfo answer with one TCP entry for each address."""
	answer = []
	for address in addresses:
		if ":" in address:
			answer.append((socket.AF_INET6, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 80, 0, 0)))
		else:
			answer.append((socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, 80)))
	return answer


class TestRegionProxyClient(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		frappe.db.set_single_value("Central Settings", "wildcard_domain", WILDCARD)
		self.region = ensure_atlas_instance(f"pc-{frappe.generate_hash(length=8)}")

	def test_service_url_uses_the_regional_zone(self):
		self.assertEqual(
			Region.get_service_url("cargo", self.region), f"https://cargo.{self.region}.{WILDCARD}"
		)

	def test_proxy_client_needs_the_region_id(self):
		with self.assertRaises(frappe.ValidationError):
			Region.get_proxy_client(self.region)

		frappe.db.set_value("Region", self.region, "atlas_region_id", "65001")
		with patch(
			"central.infrastructure.doctype.region.region.mint_proxy_token", return_value="token"
		) as mint:
			client = Region.get_proxy_client(self.region)

		mint.assert_called_once_with(65001)
		self.assertEqual(client.base_url, f"https://proxy.{self.region}.{WILDCARD}")

	def test_pre_authorized_zone_is_empty_unless_a_proxy_answers(self):
		# The request goes to the address Central resolved, and the Host header carries the domain,
		# so the proxy still sees the domain it routes.
		answers = {
			"mumbai.example.test": _answer(" Mumbai.Example.Test\n"),
			"": _answer("", status_code=301),
		}
		for zone, response in answers.items():
			with (
				self.subTest(zone=zone),
				patch(GETADDRINFO, return_value=_resolved(PUBLIC_IPV4)),
				patch(SEND_REQUEST, return_value=response) as get,
			):
				self.assertEqual(get_pre_authorized_zone("www.example.com"), zone)
				get.assert_called_once()
				self.assertEqual(get.call_args.args, ("GET", f"http://{PUBLIC_IPV4}{PRE_AUTHORIZE_PATH}"))
				self.assertEqual(get.call_args.kwargs["headers"], {"Host": "www.example.com"})

		with (
			patch(GETADDRINFO, return_value=_resolved(PUBLIC_IPV4)),
			patch(SEND_REQUEST, side_effect=requests.ConnectionError("refused")),
		):
			self.assertEqual(get_pre_authorized_zone("www.example.com"), "")

	def test_pre_authorized_zone_refuses_a_domain_with_an_internal_address(self):
		# Regression: a customer's A record could point Central at its own network or at the cloud
		# metadata service. Any internal address, even next to a public one, means no request.
		for addresses in (
			("10.0.0.5",),
			("127.0.0.1",),
			("169.254.169.254",),
			("100.64.0.1",),
			("fd00:ec2::254",),
			("::ffff:10.0.0.5",),
			("224.0.0.1",),
			# NAT64 form of the metadata address. A NAT64 gateway would reach 169.254.169.254.
			("64:ff9b::a9fe:a9fe",),
			# A private address just outside the Frappe Cloud network (fdaa::/16).
			("fdab::1",),
			(PUBLIC_IPV4, "10.0.0.5"),
		):
			with (
				self.subTest(addresses=addresses),
				patch(GETADDRINFO, return_value=_resolved(*addresses)),
				patch(SEND_REQUEST) as get,
			):
				self.assertEqual(get_pre_authorized_zone("www.example.com"), "")
				get.assert_not_called()

		# A name that does not resolve gets no request either.
		with (
			patch(GETADDRINFO, side_effect=socket.gaierror("Name or service not known")),
			patch(SEND_REQUEST) as get,
		):
			self.assertEqual(get_pre_authorized_zone("www.example.com"), "")
			get.assert_not_called()

	def test_pre_authorized_zone_reaches_the_frappe_cloud_network(self):
		# The regional proxy also answers on the Frappe Cloud network (fdaa::/16). Central uses that
		# network on purpose, so a domain that resolves there is checked like a public one.
		response = _answer("zone.example.test")

		with (
			patch(GETADDRINFO, return_value=_resolved(FRAPPE_CLOUD_IPV6)),
			patch(SEND_REQUEST, return_value=response) as get,
		):
			self.assertEqual(get_pre_authorized_zone("www.example.com"), "zone.example.test")

		self.assertEqual(get.call_args.args[1], f"http://[{FRAPPE_CLOUD_IPV6}]{PRE_AUTHORIZE_PATH}")

	def test_pre_authorized_zone_tries_the_next_address(self):
		# When one address does not connect, the next one is tried. An IPv6 address goes in
		# square brackets in the URL.
		responses = [
			requests.ConnectionError("unreachable"),
			_answer("zone.example.test"),
		]

		with (
			patch(GETADDRINFO, return_value=_resolved(PUBLIC_IPV6, PUBLIC_IPV4)),
			patch(SEND_REQUEST, side_effect=responses) as get,
		):
			self.assertEqual(get_pre_authorized_zone("www.example.com"), "zone.example.test")

		self.assertEqual(
			[call.args[1] for call in get.call_args_list],
			[f"http://[{PUBLIC_IPV6}]{PRE_AUTHORIZE_PATH}", f"http://{PUBLIC_IPV4}{PRE_AUTHORIZE_PATH}"],
		)

		# All addresses share one time limit, also when each one breaks off late.
		with (
			patch(GETADDRINFO, return_value=_resolved(PUBLIC_IPV6, PUBLIC_IPV4)),
			patch("central.integrations.proxy.time.monotonic", side_effect=[0, 0, 9]),
			patch(SEND_REQUEST, side_effect=requests.ConnectionError("reset")) as get,
		):
			self.assertEqual(get_pre_authorized_zone("www.example.com"), "")
		self.assertEqual([call.kwargs["total_seconds"] for call in get.call_args_list], [10, 1])

		# A timeout ends the check, so a domain with many slow addresses cannot hold a worker
		# for 10 seconds per address.
		with (
			patch(GETADDRINFO, return_value=_resolved(PUBLIC_IPV6, PUBLIC_IPV4)),
			patch(SEND_REQUEST, side_effect=requests.ConnectTimeout("slow")) as get,
		):
			self.assertEqual(get_pre_authorized_zone("www.example.com"), "")

		get.assert_called_once()

	def test_proxy_client_raises_when_a_site_change_is_refused(self):
		refused = Response(status_code=HTTPStatus.CONFLICT, content=b"reserved", headers={}, parsed=None)

		with patch.object(patch_site, "sync_detailed", return_value=refused):
			with self.assertRaises(ProxyError) as context:
				ProxyClient("https://proxy.test", "token").set_site("proxy", "2001:db8::1")

		self.assertIn("409", str(context.exception))

	def test_proxy_client_raises_when_a_domain_change_is_refused(self):
		refused = Response(status_code=HTTPStatus.SERVICE_UNAVAILABLE, content=b"", headers={}, parsed=None)

		with patch.object(patch_domain, "sync_detailed", return_value=refused):
			with self.assertRaises(ProxyError):
				ProxyClient("https://proxy.test", "token").set_domain("www.example.com", "2001:db8::1")

	def test_proxy_client_accepts_a_removed_domain(self):
		removed = Response(status_code=HTTPStatus.NO_CONTENT, content=b"", headers={}, parsed=None)

		with patch.object(delete_domain, "sync_detailed", return_value=removed) as endpoint:
			ProxyClient("https://proxy.test", "token").delete_domain("www.example.com")

		self.assertEqual(endpoint.call_args.args, ("www.example.com",))
