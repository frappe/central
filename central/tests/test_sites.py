import hmac
from datetime import datetime
from hashlib import sha256
from unittest.mock import Mock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase

from central.api.sites import (
	claim_site,
	connector_sites,
	get_site,
	login_site,
	onboarding_status,
	terminate_site,
)
from central.errors import AtlasResourceGone
from central.infrastructure.doctype.blocked_domain.blocked_domain import BlockedDomain
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.infrastructure.doctype.site.site import (
	Site,
	on_host,
	poll_site_renames,
	record_ready_sites,
	retry_refused_renames,
)
from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine
from central.integrations.pilot import PilotLoginPending, fetch_site_login_url
from central.integrations.servers import observe_server
from central.signups.funnel import capture_trial_event
from central.signups.journey import SetupJourney, get_eta_seconds
from central.site_provisioning import (
	get_suggested_subdomain,
	signup_offering,
	subdomain_availability,
	trial_configuration,
)
from central.tests.test_iam import ensure_user


def pilot_error(status_code: int, body: str = "") -> requests.HTTPError:
	response = requests.Response()
	response.status_code = status_code
	response._content = body.encode()
	return requests.HTTPError(response=response)


class SiteOnAMachine(IntegrationTestCase):
	"""One machine running the site its Pilot image baked."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.db.rollback)
		self.enterContext(patch("frappe.enqueue"))
		self.enqueue_doc = self.enterContext(patch("frappe.enqueue_doc"))
		self.enterContext(patch.object(VirtualMachine, "ensure_subscription_enabled"))
		self.enterContext(patch.object(VirtualMachine, "disable_active_subscription"))
		self.team = frappe.get_doc(
			{"doctype": "Team", "team_name": "Trial", "owner_user": "Administrator"}
		).insert()
		self.region = frappe.get_doc(
			{
				"doctype": "Region",
				"region": "site-" + frappe.generate_hash(length=8),
				"base_url": "https://atlas.example.test",
				"proxy_domain": "par-2.example.test",
				"status": "Active",
			}
		).insert()
		self.server = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": "server-" + frappe.generate_hash(length=8),
				"team": self.team.name,
				"region": self.region.name,
				"atlas_vm_id": "vm-00001",
				"status": "Provisioning",
				"has_site": 1,
			}
		).insert()
		self.client = self.enterContext(patch("central.integrations.servers.AtlasClient")).return_value
		self.client.tenant_id = self.team.tenant_id
		self.client.get_vm.return_value = {
			"id": "vm-00001",
			"tenant_id": self.team.tenant_id,
			"current_state": "running",
			"error": None,
			"compute": {"cpu_millicores": 1000, "memory_mib": 512},
			"disk": {"size_mib": 20480},
			"network": {"mesh_ipv6": "fdaa:1::1", "public_ipv4": None},
		}

	def enroll(self) -> str:
		"""Enrol a Pilot the way provisioning does, audience and all."""
		credential = "pcred-" + self.server.name
		return PilotCredential.mint(
			team=self.team.name,
			pilot_credential_id=credential,
			server=self.server.name,
			audience_id=credential,
		)

	def site(self):
		return frappe.get_doc("Site", {"server": self.server.name})

	def record_creation(self, has_site: str) -> None:
		"""Save the creation request that built this machine from an image with this tag."""
		frappe.get_doc(
			{
				"doctype": "Resource Action",
				"action": "create",
				"team": self.team.name,
				"region": self.region.name,
				"title": self.server.name,
				"resource_type": "Server",
				"server": self.server.name,
				"request_key": "request-" + frappe.generate_hash(length=8),
				"request_payload": {"image_tags": {"purpose": "pilot", "has_site": has_site}},
			}
		).insert(ignore_permissions=True)


class TestSiteMirror(SiteOnAMachine):
	def test_an_enrolled_machine_carries_the_site_its_image_baked(self):
		self.enroll()
		observe_server(self.server)

		site = self.site()
		self.assertEqual(site.name, "site-1z141z4.par-2.example.test")
		self.assertEqual(site.url, "https://site-1z141z4.par-2.example.test")
		self.assertEqual(site.team, self.team.name)
		self.assertIsNone(site.subdomain)

	def test_the_site_address_and_the_admin_address_name_the_same_machine(self):
		self.enroll()
		observe_server(self.server)

		self.assertEqual(self.server.reload().gateway_url, "https://admin-vm-1z141z4.par-2.example.test")
		self.assertEqual(self.site().url, "https://site-1z141z4.par-2.example.test")

	def test_the_site_is_for_the_product_its_trial_request_named(self):
		frappe.get_doc(
			{"doctype": "Product", "product_key": "raven-site", "title": "Raven", "signup_app": "raven"}
		).insert()
		frappe.get_doc(
			{
				"doctype": "Resource Action",
				"action": "create",
				"team": self.team.name,
				"region": self.region.name,
				"title": self.server.name,
				"server": self.server.name,
				"resource_type": "Site",
				"request_key": "request-" + frappe.generate_hash(length=8),
				"request_payload": {"image_tags": {"purpose": "pilot"}, "site": {"product": "raven-site"}},
			}
		).insert(ignore_permissions=True)
		self.enroll()
		observe_server(self.server)

		self.assertEqual(self.site().product, "raven-site")

	def test_a_machine_with_no_enrolled_pilot_has_no_site(self):
		observe_server(self.server)

		self.assertFalse(frappe.db.exists("Site", {"server": self.server.name}))

	def test_a_machine_whose_image_has_no_site_has_no_site(self):
		self.server.db_set("has_site", 0)
		self.enroll()
		observe_server(self.server)

		self.assertFalse(frappe.db.exists("Site", {"server": self.server.name}))

	def test_the_patch_removes_a_site_its_machine_never_carried(self):
		from central.patches.v0_0.record_server_has_site import execute

		self.enroll()
		observe_server(self.server)
		self.server.db_set("has_site", 0)
		self.record_creation(has_site="0")

		execute()

		self.assertFalse(frappe.db.exists("Site", {"server": self.server.name}))

	def test_the_patch_keeps_a_site_when_no_request_names_the_image(self):
		from central.patches.v0_0.record_server_has_site import execute

		self.enroll()
		observe_server(self.server)
		self.server.db_set("has_site", 0)

		execute()

		self.assertTrue(frappe.db.exists("Site", {"server": self.server.name}))
		self.assertEqual(self.server.reload().has_site, 1)

	def test_the_patch_keeps_the_domain_of_a_site_it_removes(self):
		from central.patches.v0_0.record_server_has_site import execute

		self.enroll()
		observe_server(self.server)
		frappe.db.set_single_value("Central Settings", "wildcard_domain", "example.test")
		domain = frappe.get_doc(
			{
				"doctype": "Site Domain",
				"domain": "shop.example.com",
				"team": self.team.name,
				"region": self.region.name,
				"server": self.server.name,
				"site": self.site().name,
			}
		).insert()
		self.server.db_set("has_site", 0)
		self.record_creation(has_site="0")

		execute()

		self.assertFalse(frappe.db.exists("Site", {"server": self.server.name}))
		self.assertIsNone(frappe.db.get_value("Site Domain", domain.name, "site"))

	def test_a_site_reads_its_state_from_the_machine_it_is(self):
		self.enroll()
		observe_server(self.server)
		self.client.get_vm.return_value["current_state"] = "stopped"

		observe_server(self.server)

		# Nothing was written to the site: its state was never its own to write.
		self.assertEqual(self.site().status, "Stopped")
		self.assertEqual(frappe.db.count("Site", {"server": self.server.name}), 1)

	def test_a_terminated_machine_takes_its_site_with_it(self):
		self.enroll()
		observe_server(self.server)
		self.client.get_vm.side_effect = AtlasResourceGone("gone")

		self.assertEqual(observe_server(self.server), "Terminated")

		self.assertEqual(self.site().status, "Terminated")


class TestSiteRoutes(SiteOnAMachine):
	def setUp(self):
		super().setUp()
		self.enroll()
		observe_server(self.server)
		self.enqueue_doc.reset_mock()

	def test_a_site_is_ready_only_once_it_answers_on_its_own_address(self):
		with patch("central.api.sites.is_site_reachable", return_value=False) as reachable:
			state = get_site(self.site().name)

		reachable.assert_called_once_with("https://site-1z141z4.par-2.example.test")
		self.assertFalse(state["ready"])
		self.assertIsNone(state["login_url"])

	def test_a_read_reports_readiness_without_recording_it(self):
		site = self.site()
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch("central.notification.engine.queue_event") as queue_event,
		):
			self.assertTrue(get_site(site.name)["ready"])

		self.assertIsNone(site.reload().ready_at)
		queue_event.assert_not_called()

	def test_the_scheduled_probe_leaves_a_site_that_is_not_a_trial(self):
		site = self.site()
		site.db_set("trial_state", "")
		self.server.db_set("status", "Running")
		with (
			patch.object(frappe.db, "commit"),
			patch("central.integrations.pilot.is_site_reachable", return_value=True),
		):
			record_ready_sites()

		self.assertIsNone(site.reload().ready_at)

	def test_the_scheduled_probe_records_and_announces_readiness_once(self):
		site = self.site()
		site.db_set("trial_state", "Active")
		self.server.db_set("status", "Running")
		with (
			patch.object(frappe.db, "commit"),
			patch("central.integrations.pilot.is_site_reachable", return_value=True),
			patch("central.infrastructure.doctype.site.site.capture_trial_event") as capture,
			patch("central.notification.engine.queue_event") as queue_event,
		):
			record_ready_sites()
			record_ready_sites()

		self.assertTrue(site.reload().ready_at)
		self.assertEqual([call.args[0] for call in capture.call_args_list], ["trial_ready"])
		queue_event.assert_called_once_with(
			site.team,
			"site_ready",
			context=None,
			reference_doctype="Site",
			reference_name=site.name,
		)

	def test_status_read_does_not_create_a_login(self):
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			) as login,
		):
			state = get_site(self.site().name)

		self.assertTrue(state["ready"])
		self.assertIsNone(state["login_url"])
		login.assert_not_called()

	def test_explicit_login_hands_back_a_sign_in_url(self):
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			) as login,
		):
			state = login_site(self.site().name)

		self.assertEqual(login.call_args.args[2], "site.local")
		self.assertEqual(state["login_url"], "https://site-1z141z4.par-2.example.test/desk?sid=abc")

	def test_a_product_site_lands_on_the_products_page(self):
		product = frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": "raven",
				"title": "Raven",
				"signup_app": "raven",
				"landing_route": "/raven",
			}
		).insert(ignore_if_duplicate=True)
		self.site().db_set("product", product.name)
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			),
		):
			state = login_site(self.site().name)

		self.assertEqual(state["login_url"], "https://site-1z141z4.par-2.example.test/raven?sid=abc")

	def connector_product(self) -> str:
		product = frappe.get_doc(
			{
				"doctype": "Product",
				"product_key": "connector-test",
				"title": "Connector Test",
				"signup_app": "crm",
				"connector_route": "/api/method/crm.api.connector.return_to_connector",
				"connector_hosts": "connect.example.test",
			}
		).insert(ignore_if_duplicate=True)
		self.site().db_set("product", product.name)
		return product.name

	def test_a_connector_sign_in_lands_on_the_connector_route(self):
		self.connector_product()
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch.object(Site, "get_login_user", return_value=("asha@example.test", "Asha Rao")),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			),
		):
			state = login_site(self.site().name, return_to="https://connect.example.test/connect/return")

		self.assertEqual(
			state["login_url"],
			"https://site-1z141z4.par-2.example.test/api/method/crm.api.connector.return_to_connector"
			"?sid=abc&return_to=https%3A%2F%2Fconnect.example.test%2Fconnect%2Freturn"
			"%3Fsite%3Dsite-1z141z4.par-2.example.test",
		)

	def test_a_connector_never_gets_an_administrator_session(self):
		self.connector_product()
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch("central.integrations.pilot.fetch_site_login_url") as login,
		):
			state = login_site(self.site().name, return_to="https://connect.example.test/connect/return")

		login.assert_not_called()
		self.assertEqual(
			state["login_url"],
			"https://connect.example.test/connect/return?site=site-1z141z4.par-2.example.test",
		)

	def test_a_connector_return_is_signed_with_the_shared_secret(self):
		self.connector_product()
		return_to = "https://connect.example.test/connect/return?flow=abc"
		host = "site-1z141z4.par-2.example.test"
		with (
			patch.dict(frappe.conf, {"connector_secret": "shh"}),
			patch("central.api.sites.is_site_reachable", return_value=True),
		):
			state = login_site(self.site().name, return_to=return_to)

		signature = hmac.new(b"shh", f"{return_to}\n{host}".encode(), sha256).hexdigest()
		self.assertEqual(state["login_url"], f"{return_to}&site={host}&site_signature={signature}")

	def test_a_connector_sign_in_to_an_unlisted_host_is_refused(self):
		self.connector_product()
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch("central.integrations.pilot.fetch_site_login_url") as login,
			self.assertRaises(frappe.ValidationError),
		):
			login_site(self.site().name, return_to="https://evil.example.test/connect/return")

		login.assert_not_called()

	def test_a_connector_sign_in_to_plain_http_or_with_a_fragment_is_refused(self):
		self.connector_product()
		for return_to in (
			"http://connect.example.test/connect/return",
			"https://connect.example.test/connect/return#x",
		):
			with (
				patch("central.api.sites.is_site_reachable", return_value=True),
				patch("central.integrations.pilot.fetch_site_login_url") as login,
				self.assertRaises(frappe.ValidationError),
			):
				login_site(self.site().name, return_to=return_to)

			login.assert_not_called()

	def test_a_connector_gets_the_sites_address_without_pilot_access(self):
		self.connector_product()
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch.object(Site, "get_pilot_access", return_value=(None, None)),
		):
			state = login_site(self.site().name, return_to="https://connect.example.test/connect/return")

		self.assertEqual(
			state["login_url"],
			"https://connect.example.test/connect/return?site=site-1z141z4.par-2.example.test",
		)

	def test_a_terminated_site_refuses_a_login_or_a_claim(self):
		self.server.db_set("status", "Terminated")
		with patch("central.api.sites.is_site_reachable", return_value=True) as probe:
			for action in (login_site, claim_site):
				with (
					self.subTest(action.__name__),
					self.assertRaisesRegex(frappe.ValidationError, "terminated"),
				):
					action(self.site().name)

		probe.assert_not_called()
		self.assertIsNone(self.site().claimed_at)

	def test_a_connector_claim_without_a_site_user_does_not_claim_or_rename(self):
		self.connector_product()
		self.site().db_set("subdomain", "acme")
		with patch("central.api.sites.is_site_reachable", return_value=True):
			state = claim_site(self.site().name, return_to="https://connect.example.test/connect/return")

		self.assertTrue(state["login_url"])
		self.assertIsNone(self.site().claimed_at)
		self.enqueue_doc.assert_not_called()

	def test_a_connector_claim_that_signs_the_user_in_claims_the_site(self):
		self.connector_product()
		self.site().db_set("subdomain", "acme")
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch.object(Site, "get_login_user", return_value=("asha@example.test", "Asha Rao")),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			),
		):
			state = claim_site(self.site().name, return_to="https://connect.example.test/connect/return")

		self.assertTrue(state["login_url"])
		self.assertTrue(self.site().claimed_at)
		self.enqueue_doc.assert_called_once()

	def test_a_site_is_ready_before_the_machine_reports_running(self):
		"""The mirrored status still says Provisioning: only the site's own answer gates readiness."""
		self.server.db_set("status", "Provisioning")
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			),
		):
			state = login_site(self.site().name)

		self.assertEqual(state["status"], "Provisioning")
		self.assertTrue(state["ready"])
		self.assertEqual(state["login_url"], "https://site-1z141z4.par-2.example.test/desk?sid=abc")

	def test_a_successful_claim_returns_before_the_rename_runs(self):
		self.site().db_set("subdomain", "acme")
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			),
			patch("central.integrations.pilot.rename_site") as rename,
		):
			state = claim_site(self.site().name)

		self.assertTrue(state["login_url"])
		self.assertTrue(self.site().claimed_at)
		self.enqueue_doc.assert_called_once()
		rename.assert_not_called()

	def test_a_blank_login_does_not_claim_or_rename(self):
		self.site().db_set("subdomain", "acme")
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch("central.integrations.pilot.fetch_site_login_url", return_value=None),
		):
			state = claim_site(self.site().name)

		self.assertIsNone(state["login_url"])
		self.assertFalse(state["login_pending"])
		self.assertIsNone(self.site().claimed_at)
		self.enqueue_doc.assert_not_called()

	def test_an_unauthorized_login_is_reported_as_pending(self):
		self.site().db_set("subdomain", "acme")
		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				side_effect=PilotLoginPending,
			),
		):
			state = claim_site(self.site().name)

		self.assertIsNone(state["login_url"])
		self.assertTrue(state["login_pending"])
		self.assertIsNone(self.site().claimed_at)
		self.enqueue_doc.assert_not_called()

	def test_a_missed_probe_during_a_claim_is_reported_as_pending(self):
		with (
			patch("central.api.sites.is_site_reachable", return_value=False),
			patch("central.integrations.pilot.fetch_site_login_url") as login,
		):
			state = claim_site(self.site().name)

		self.assertTrue(state["login_pending"])
		self.assertIsNone(self.site().claimed_at)
		login.assert_not_called()

	def test_terminating_a_site_terminates_the_machine_it_is(self):
		result = terminate_site(self.site().name)

		action = frappe.get_doc("Resource Action", result["action"])
		self.assertEqual(action.action, "terminate")
		self.assertEqual(action.server, self.server.name)

	def test_another_team_cannot_reach_this_site(self):
		other = frappe.get_doc(
			{"doctype": "User", "email": "outsider@example.test", "first_name": "Outsider"}
		).insert(ignore_permissions=True)
		frappe.set_user(other.name)

		with self.assertRaises(frappe.PermissionError):
			get_site(self.site().name)
		with self.assertRaises(frappe.PermissionError):
			login_site(self.site().name)

	def test_a_viewer_reads_a_site_but_cannot_sign_in_as_administrator(self):
		viewer = ensure_user("site.viewer@example.test")
		self.team.append("members", {"user": viewer, "role": "Viewer", "status": "Active"})
		self.team.save()
		frappe.set_user(viewer)

		with patch("central.api.sites.is_site_reachable", return_value=False):
			self.assertEqual(get_site(self.site().name)["name"], self.site().name)
		with self.assertRaises(frappe.PermissionError):
			login_site(self.site().name)
		with self.assertRaises(frappe.PermissionError):
			claim_site(self.site().name)

	def test_an_operator_opens_a_site_and_both_records_note_it(self):
		site = self.site()
		with patch.object(type(site), "get_login_url", return_value="https://site.example.test/desk?sid=x"):
			self.assertEqual(site.open_as_administrator(), "https://site.example.test/desk?sid=x")

		for doctype, name in (("Site", site.name), ("Virtual Machine", site.server)):
			self.assertTrue(
				frappe.db.exists(
					"Comment",
					{
						"reference_doctype": doctype,
						"reference_name": name,
						"content": ("like", "%as Administrator%"),
					},
				)
			)

		frappe.set_user(ensure_user("site.member@example.test"))
		with self.assertRaises(frappe.PermissionError):
			site.open_as_administrator()

	def sign_ins(self) -> list[tuple]:
		event = {"resource_name": self.site().name, "event": ("like", "site.%signed_in")}
		return list(frappe.get_all("Activity Event", event, ["event", "actor"], as_list=True))

	def test_each_administrator_sign_in_shows_in_the_activity_with_its_address(self):
		self.enroll()
		member = ensure_user("site.signer@example.test")
		self.team.append("members", {"user": member, "role": "Admin", "status": "Active"})
		self.team.save()
		operator = ensure_user("site.operator@example.test")
		frappe.get_doc("User", operator).add_roles("System Manager")
		frappe.local.request_ip = "203.0.113.7"
		self.addCleanup(setattr, frappe.local, "request_ip", None)

		with (
			patch("central.api.sites.is_site_reachable", return_value=True),
			patch("central.integrations.pilot.is_site_reachable", return_value=False),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			) as login,
		):
			frappe.set_user(member)
			get_site(self.site().name)
			self.assertEqual(self.sign_ins(), [])

			login.side_effect = PilotLoginPending
			login_site(self.site().name)
			self.assertEqual(self.sign_ins(), [])

			login.side_effect = None
			login_site(self.site().name)
			self.assertEqual(self.sign_ins(), [("site.signed_in", member)])

			frappe.set_user(operator)
			self.site().open_as_administrator()

		self.assertCountEqual(
			self.sign_ins(), [("site.signed_in", member), ("site.support_signed_in", operator)]
		)
		details = frappe.db.get_value(
			"Activity Event", {"event": "site.signed_in", "actor": member}, "details"
		)
		self.assertEqual(frappe.parse_json(details)[0]["to"], "203.0.113.7")

	def test_a_sign_in_as_oneself_is_no_administrator_sign_in(self):
		self.enroll()
		with (
			patch("central.integrations.pilot.is_site_reachable", return_value=False),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			),
			patch.object(Site, "get_login_user", return_value=("asha@example.test", "Asha Rao")),
		):
			self.assertTrue(self.site().get_login_url("asha@example.test"))

		self.assertEqual(self.sign_ins(), [])

	def test_an_operator_checks_readiness_and_it_is_recorded(self):
		site = self.site()
		with patch("central.integrations.pilot.is_site_reachable", return_value=True):
			self.assertTrue(site.check_readiness())
		self.assertTrue(site.reload().ready_at)

	def test_a_missing_site_and_a_foreign_site_answer_alike(self):
		frappe.set_user(ensure_user("outsider@example.test"))

		with self.assertRaises(frappe.PermissionError) as foreign:
			get_site(self.site().name)
		with self.assertRaises(frappe.PermissionError) as missing:
			get_site("no-such-site.example.test")
		self.assertEqual(str(foreign.exception), str(missing.exception))

	def test_a_connector_lists_the_teams_live_sites_with_their_region(self):
		self.region.db_set("display_name", "Paris")
		site = self.site()

		self.assertEqual(
			connector_sites(self.team.name),
			[
				{
					"name": site.name,
					"title": self.server.title,
					"url": site.primary_url,
					"region": "Paris",
					"claimed": False,
				}
			],
		)

	def test_a_connector_sees_which_sites_were_claimed(self):
		site = self.site()
		site.db_set("claimed_at", frappe.utils.now_datetime())

		self.assertTrue(connector_sites(self.team.name)[0]["claimed"])

	def test_a_connector_does_not_list_a_terminated_site(self):
		self.server.db_set("status", "Terminated")
		self.assertEqual(connector_sites(self.team.name), [])

	def test_a_viewer_cannot_list_sites_for_a_connector(self):
		viewer = ensure_user("connector.viewer@example.test")
		self.team.append("members", {"user": viewer, "role": "Viewer", "status": "Active"})
		self.team.save()
		frappe.set_user(viewer)

		with self.assertRaises(frappe.PermissionError):
			connector_sites(self.team.name)

	def test_another_team_cannot_list_sites_for_a_connector(self):
		frappe.set_user(ensure_user("connector.outsider@example.test"))
		with self.assertRaises(frappe.PermissionError):
			connector_sites(self.team.name)

	def test_status_is_get_and_login_is_post_only(self):
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[get_site], ("GET", "QUERY"))
		self.assertEqual(frappe.allowed_http_methods_for_whitelisted_func[login_site], ("POST",))

	def test_onboarding_follows_only_a_site_creation(self):
		server_action = self.creation_action("Server")
		self.assert_nothing_to_resume(onboarding_status(self.team.name))

		site_action = self.creation_action("Site")
		state = onboarding_status(self.team.name)

		self.assertEqual(state["site"]["name"], self.site().name)
		self.assertIsNone(state["creation"])
		self.assertNotEqual(server_action, site_action)

	def test_the_journey_names_the_chosen_address_and_its_request(self):
		action = self.creation_action("Site")
		frappe.db.set_value("Resource Action", action, {"subdomain": "raven", "region": self.region.name})

		with patch("central.api.sites.is_site_reachable", return_value=False):
			journey = onboarding_status(self.team.name)["journey"]

		self.assertEqual(journey["subdomain"], "raven")
		self.assertEqual(journey["domain"], "par-2.example.test")
		self.assertEqual(journey["reference"], action)

	def test_the_journey_moves_only_when_each_record_reaches_its_milestone(self):
		def phase(status: str, server: str | None = None, is_ready: bool = False) -> str:
			action = frappe._dict(status=status, server=server)
			return SetupJourney(action, site_state={"ready": is_ready}).get_phase()

		self.assertEqual(phase("Queued"), "booking")
		self.assertEqual(phase("Sent"), "server")
		self.server.db_set("status", "Provisioning")
		self.assertEqual(phase("Succeeded", self.server.name), "server")
		self.server.db_set("status", "Running")
		self.assertEqual(phase("Succeeded", self.server.name), "app")
		self.assertEqual(phase("Succeeded", self.server.name, is_ready=True), "signing")
		self.assertEqual(phase("Timed Out"), "failed")

	def test_the_estimate_is_the_median_of_recent_trials_in_the_region(self):
		get_eta_seconds.clear_cache()
		self.addCleanup(get_eta_seconds.clear_cache)
		ready_at = frappe.utils.now_datetime()
		self.site().db_set("ready_at", ready_at)
		for seconds in (30, 40):
			self.timed_creation(ready_at, seconds)
		self.assertIsNone(get_eta_seconds(self.region.name))

		get_eta_seconds.clear_cache()
		self.timed_creation(ready_at, 90)
		self.assertEqual(get_eta_seconds(self.region.name), 40)

	def test_the_operator_timeline_stops_at_the_step_that_failed(self):
		action = frappe.get_doc("Resource Action", self.creation_action("Site"))
		action.db_set({"status": "Timed Out", "error_message": None})
		self.site().db_set("ready_at", None)

		steps = {step["label"]: step for step in action.get_setup_timeline()}

		self.assertEqual(steps["Server created"]["error"], "Timed Out")
		self.assertIsNotNone(steps["Site addressable"]["at"])
		self.assertIsNone(steps["Site answered"]["at"])

	def test_another_product_does_not_resume_the_existing_site(self):
		raven = self.signup_product("raven-return")
		crm = self.signup_product("crm-return")
		self.site().db_set("product", raven)
		self.creation_action("Site", raven)

		self.assert_nothing_to_resume(onboarding_status(self.team.name, crm))

	def test_a_claimed_product_site_is_found_without_a_new_login(self):
		product = self.signup_product("raven-return")
		self.site().db_set({"product": product, "claimed_at": frappe.utils.now_datetime()})
		with patch("central.api.sites.is_site_reachable", return_value=False):
			state = onboarding_status(self.team.name, product)

		self.assertEqual(state["site"]["name"], self.site().name)
		self.assertTrue(state["site"]["claimed"])
		self.assertIsNone(state["site"]["login_url"])

	def test_a_product_resumes_its_pending_action_before_a_site_exists(self):
		product = self.signup_product("crm-return")
		action = self.creation_action("Site", product)
		frappe.db.set_value("Resource Action", action, {"server": None, "status": "Queued"})
		self.creation_action("Site", self.signup_product("raven-return"))

		state = onboarding_status(self.team.name, product)

		self.assertIsNone(state["site"])
		self.assertEqual(state["creation"]["action"], action)

	def test_a_plain_signup_does_not_resume_a_product_trial(self):
		self.creation_action("Site", self.signup_product("raven-return"))

		self.assert_nothing_to_resume(onboarding_status(self.team.name))

	def test_a_terminated_product_site_does_not_block_a_new_trial(self):
		product = self.signup_product("raven-return")
		self.site().db_set("product", product)
		self.creation_action("Site", product)
		self.server.db_set("status", "Terminated")

		self.assert_nothing_to_resume(onboarding_status(self.team.name, product))

	def test_another_team_cannot_resume_a_product_site(self):
		product = self.signup_product("raven-return")
		self.site().db_set("product", product)
		user = frappe.get_doc(
			{"doctype": "User", "email": "product-outsider@example.test", "first_name": "Outsider"}
		).insert()
		frappe.set_user(user.name)

		with self.assertRaises(frappe.PermissionError):
			onboarding_status(self.team.name, product)

	def test_a_new_product_site_says_whether_it_is_free(self):
		product = self.signup_product("raven-terms")

		with patch("central.signups.eligibility.has_active_payment_method", return_value=False):
			self.assertTrue(onboarding_status(self.team.name, product)["is_free_trial"])
		with patch("central.signups.eligibility.has_active_payment_method", return_value=True):
			self.assertFalse(onboarding_status(self.team.name, product)["is_free_trial"])

	def test_a_disabled_product_refuses_a_new_site_but_resumes_a_started_one(self):
		product = self.signup_product("raven-disabled")
		frappe.db.set_value("Product", product, "enabled", 0)

		with self.assertRaises(frappe.ValidationError):
			onboarding_status(self.team.name, product)

		self.site().db_set("product", product)
		self.creation_action("Site", product)
		with patch("central.api.sites.is_site_reachable", return_value=False):
			self.assertEqual(onboarding_status(self.team.name, product)["site"]["name"], self.site().name)

	def test_the_patch_records_the_product_of_existing_trial_actions(self):
		from central.patches.v0_0.record_trial_action_product import execute

		product = self.signup_product("raven-return")
		action = self.creation_action("Site")
		frappe.db.set_value(
			"Resource Action", action, "request_payload", frappe.as_json({"site": {"product": product}})
		)

		execute()

		self.assertEqual(frappe.db.get_value("Resource Action", action, "product"), product)

	def assert_nothing_to_resume(self, status: dict) -> None:
		self.assertEqual((status["site"], status["creation"], status["journey"]), (None, None, None))

	def signup_product(self, key: str) -> str:
		return (
			frappe.get_doc({"doctype": "Product", "product_key": key, "title": key, "signup_app": "raven"})
			.insert()
			.name
		)

	def timed_creation(self, ready_at, seconds: int) -> None:
		action = self.creation_action("Site")
		requested_at = frappe.utils.add_to_date(ready_at, seconds=-seconds)
		frappe.db.set_value("Resource Action", action, {"region": self.region.name, "creation": requested_at})

	def creation_action(self, resource_type: str, product: str | None = None) -> str:
		return (
			frappe.get_doc(
				{
					"doctype": "Resource Action",
					"resource_type": resource_type,
					"product": product,
					"action": "create",
					"team": self.team.name,
					"server": self.server.name,
					"resource_id": self.server.name,
					"requested_by": "Administrator",
					"correlation_id": frappe.generate_hash(length=32),
					"status": "Succeeded",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)


class TestSiteHandoff(IntegrationTestCase):
	def test_a_401_login_response_is_retryable(self):
		response = Mock(status_code=401)
		with (
			patch("central.integrations.pilot.mint_site_login", return_value="token"),
			patch("central.integrations.pilot.send_limited_request", return_value=response),
			self.assertRaises(PilotLoginPending),
		):
			fetch_site_login_url("https://pilot.example.test", "pilot-1", "site.local")

	def test_a_busy_or_unreachable_machine_is_retryable(self):
		import requests

		post = Mock(side_effect=[Mock(status_code=429), Mock(status_code=503), requests.Timeout()])
		for attempt in ("rate limited", "server error", "timeout"):
			with (
				self.subTest(attempt),
				patch("central.integrations.pilot.mint_site_login", return_value="token"),
				patch("central.integrations.pilot.send_limited_request", post),
				self.assertRaises(PilotLoginPending),
			):
				fetch_site_login_url("https://pilot.example.test", "pilot-1", "site.local")

	def test_a_login_token_names_the_user_or_administrator(self):
		from central.sso import mint_site_login

		with patch("central.sso._mint") as mint:
			mint_site_login("pilot-1", "site.local", "asha@example.test", "Asha Rao")
			mint_site_login("pilot-1", "site.local")

		self.assertEqual(
			mint.call_args_list[0].args[3],
			{"sub": "asha@example.test", "site": "site.local", "name": "Asha Rao"},
		)
		self.assertEqual(mint.call_args_list[1].args[3], {"sub": "admin", "site": "site.local"})

	def test_a_minted_session_moves_onto_the_public_address(self):
		self.assertEqual(
			on_host("http://site.local/desk?sid=abc", "site-1z1.par-2.example.test"),
			"https://site-1z1.par-2.example.test/desk?sid=abc",
		)


class TestSignupOffering(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)
		frappe.db.delete("Image Offering")

	def make_offering(self, title: str, available_in: str) -> str:
		return (
			frappe.get_doc(
				{
					"doctype": "Image Offering",
					"offering_key": "offer-" + frappe.generate_hash(length=8).lower(),
					"title": title,
					"enabled": 1,
					"available_in": available_in,
					"required_tags": [{"key": "purpose", "value": "pilot"}],
				}
			)
			.insert()
			.name
		)

	def test_an_offering_kept_for_signup_wins_over_a_shared_one(self):
		self.make_offering("Alpha", "Both")
		dedicated = self.make_offering("Zulu", "Signup")

		self.assertEqual(signup_offering(), dedicated)

	def test_signup_stops_when_no_offering_is_configured(self):
		self.make_offering("Server only", "Server")

		with self.assertRaises(frappe.ValidationError):
			signup_offering()


class TestTrialRegion(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)

	def test_a_region_with_no_proxy_zone_cannot_serve_trials(self):
		"""A site's address is built from the zone, so without one there is no site."""
		frappe.db.set_value("Region", {"status": "Active"}, "proxy_domain", None)

		with (
			patch("central.site_provisioning.signup_offering", return_value="pilot"),
			self.assertRaisesRegex(frappe.ValidationError, "No region is offering"),
		):
			trial_configuration("any-team")


class TestTrialImage(IntegrationTestCase):
	"""A trial is the site the image carries, so the region is asked for that image alone."""

	def setUp(self):
		super().setUp()
		frappe.db.set_single_value("Central Settings", "signup_image_minimum_age_minutes", 30)
		self.enterContext(patch("central.site_provisioning.time.time", return_value=10000))

	def images(self, count: int) -> dict:
		return {
			"items": [{"id": f"image-{index}", "created_at": index, "tags": {}} for index in range(count)]
		}

	def resolve(self, page: dict, product: frappe._dict | None = None) -> tuple[dict, dict]:
		with (
			patch("central.site_provisioning.signup_offering", return_value="pilot"),
			patch("central.site_provisioning.trial_regions", return_value=["par-2"]),
			patch("central.site_provisioning.get_cheapest_trial_plan", return_value="plan-trial"),
			patch("central.site_provisioning.list_images", return_value=page) as list_images,
		):
			return trial_configuration("any-team", product), list_images.call_args.kwargs

	def test_the_region_is_asked_for_a_site_image_on_the_signup_version(self):
		"""The tags ride the regional query, so a page of other images cannot hide a match."""
		_, asked = self.resolve(self.images(1))

		self.assertEqual(asked["extra_tags"], {"has_site": "1", "frappe_version": "version-16-hotfix"})

	def test_the_newest_offered_image_is_chosen(self):
		configuration, _ = self.resolve(self.images(3))

		self.assertEqual(configuration["image_id"], "image-2")

	def test_the_newest_image_at_least_thirty_minutes_old_is_preferred(self):
		page = self.images(4)
		for image, created_at in zip(page["items"], (6000, 8200, 8201, 9900), strict=True):
			image["created_at"] = created_at

		configuration, _ = self.resolve(page)

		self.assertEqual(configuration["image_id"], "image-1")

	def test_the_latest_image_is_used_when_none_is_old_enough(self):
		page = self.images(2)
		page["items"][0]["created_at"] = 8201
		page["items"][1]["created_at"] = 9900

		configuration, _ = self.resolve(page)

		self.assertEqual(configuration["image_id"], "image-1")

	def test_the_configured_age_and_zero_are_used(self):
		page = self.images(2)
		page["items"][0]["created_at"] = 6000
		page["items"][1]["created_at"] = 8200
		for minimum_age, expected in ((60, "image-0"), (0, "image-1")):
			with self.subTest(minimum_age=minimum_age):
				frappe.db.set_single_value(
					"Central Settings", "signup_image_minimum_age_minutes", minimum_age
				)
				configuration, _ = self.resolve(page)
				self.assertEqual(configuration["image_id"], expected)

	def test_an_older_product_image_can_be_on_a_later_page(self):
		pages = [
			{"items": [{"id": "fresh", "created_at": 9900, "tags": {"app": "raven"}}], "next_offset": 100},
			{"items": [{"id": "cached", "created_at": 8200, "tags": {"app": "raven"}}], "next_offset": None},
		]
		with (
			patch("central.site_provisioning.signup_offering", return_value="pilot"),
			patch("central.site_provisioning.trial_regions", return_value=["par-2"]),
			patch("central.site_provisioning.get_cheapest_trial_plan", return_value="plan-trial"),
			patch("central.site_provisioning.list_images", side_effect=pages) as list_images,
		):
			configuration = trial_configuration(
				"any-team", frappe._dict(signup_app="raven", frappe_version="version-16-hotfix")
			)

		self.assertEqual(configuration["image_id"], "cached")
		self.assertEqual([call.kwargs["offset"] for call in list_images.call_args_list], [0, 100])

	def test_an_image_with_a_signup_app_is_never_chosen(self):
		"""The newest build can be one with an app on its site, which a trial must not get."""
		page = self.images(2)
		page["items"].append({"id": "image-erpnext", "created_at": 5, "tags": {"app": "erpnext"}})

		configuration, _ = self.resolve(page)

		self.assertEqual(configuration["image_id"], "image-1")

	def test_a_product_trial_asks_the_region_for_its_app_on_its_frappe_version(self):
		page = {"items": [{"id": "image-raven", "created_at": 1, "tags": {"app": "raven"}}]}
		product = frappe._dict(signup_app="raven", frappe_version="version-16")

		configuration, asked = self.resolve(page, product)

		self.assertEqual(
			asked["extra_tags"], {"has_site": "1", "frappe_version": "version-16", "app": "raven"}
		)
		self.assertEqual(configuration["image_id"], "image-raven")

	def test_a_region_with_only_app_images_stops_the_trial(self):
		page = {"items": [{"id": "image-crm", "created_at": 1, "tags": {"app": "crm"}}]}

		with self.assertRaises(frappe.ValidationError):
			self.resolve(page)

	def test_a_region_that_offers_none_stops_the_trial(self):
		with self.assertRaisesRegex(frappe.ValidationError, "No trial image"):
			self.resolve(self.images(0))

	def test_a_later_region_with_the_image_serves_the_trial(self):
		with (
			patch("central.site_provisioning.signup_offering", return_value="pilot"),
			patch("central.site_provisioning.trial_regions", return_value=["blr-1", "par-2"]),
			patch("central.site_provisioning.get_cheapest_trial_plan", return_value="plan-trial"),
			patch("central.site_provisioning.list_images", side_effect=[self.images(0), self.images(1)]),
		):
			configuration = trial_configuration(
				"any-team", frappe._dict(signup_app="raven", frappe_version="develop")
			)

		self.assertEqual(configuration["region"], "par-2")
		self.assertEqual(configuration["image_id"], "image-0")


class TestSiteNaming(SiteOnAMachine):
	"""The address the region derives stays ours; the customer's name is renamed onto it."""

	def setUp(self):
		super().setUp()
		self.enroll()
		observe_server(self.server)
		self.site().db_set("subdomain", "acme")

	def test_a_renamed_site_signs_in_under_its_new_name(self):
		site = self.site()
		site.db_set("rename_task", "task-2")

		with (
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				side_effect=[None, "https://site.local/desk?sid=abc"],
			) as login,
			patch("central.integrations.pilot.is_site_reachable", return_value=True),
		):
			self.assertEqual(site.get_login_url(), f"https://{site.rename_target}/desk?sid=abc")

		self.assertEqual([call.args[2] for call in login.call_args_list], ["site.local", site.rename_target])

	def test_a_completed_rename_signs_in_under_the_new_name_first(self):
		"""Pilot refuses a login token for `site.local` after the rename, also while the new address does
		not answer."""
		site = self.site()
		site.db_set({"rename_task": "task-2", "rename_status": "success"})
		for is_reachable, host in ((True, site.rename_target), (False, site.name)):
			with (
				self.subTest(is_reachable=is_reachable),
				patch("central.integrations.pilot.is_site_reachable", return_value=is_reachable),
				patch(
					"central.integrations.pilot.fetch_site_login_url",
					return_value="https://site.local/desk?sid=abc",
				) as login,
			):
				self.assertEqual(site.get_login_url(), f"https://{host}/desk?sid=abc")
				self.assertEqual([call.args[2] for call in login.call_args_list], [site.rename_target])

	def test_the_chosen_name_signs_in_before_the_rename(self):
		"""The image serves every name in its zone, so the route alone makes the name answer."""
		site = self.site()
		with (
			patch("central.integrations.pilot.is_site_reachable", return_value=True),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			) as login,
		):
			self.assertEqual(site.get_login_url(), f"https://{site.rename_target}/desk?sid=abc")

		self.assertEqual(login.call_args.args[2], "site.local")
		self.assertEqual(self.site().primary_url, f"https://{site.rename_target}")

	def test_a_new_site_routes_its_chosen_name_to_its_server(self):
		site = self.site()
		zone = "central.infrastructure.doctype.region.region.Region.get_zone"
		with patch(zone, return_value=self.region.proxy_domain):
			site.route_subdomain()
			site.route_subdomain()

		route = frappe.get_doc("Site Domain", site.rename_target)
		self.assertEqual((route.server, route.site, route.route_type), (self.server.name, site.name, "Site"))

	def test_central_redirects_to_the_renamed_host_when_ready(self):
		site = self.site()
		site.db_set("rename_task", "task-2")
		with (
			patch("central.integrations.pilot.is_site_reachable", return_value=True) as probe,
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			) as login,
		):
			self.assertEqual(site.get_login_url(), f"https://{site.rename_target}/desk?sid=abc")
		probe.assert_called_once_with(f"https://{site.rename_target}")
		self.assertEqual(login.call_args.args[2], "site.local")
		self.assertEqual(self.site().primary_url, f"https://{site.rename_target}")

	def test_pending_route_keeps_the_automatic_redirect(self):
		site = self.site()
		site.db_set("rename_task", "task-2")
		with (
			patch("central.integrations.pilot.is_site_reachable", return_value=False),
			patch(
				"central.integrations.pilot.fetch_site_login_url",
				return_value="https://site.local/desk?sid=abc",
			) as login,
		):
			self.assertEqual(site.get_login_url(), f"https://{site.name}/desk?sid=abc")
		self.assertEqual(login.call_args.args[2], "site.local")
		self.assertIsNone(self.site().renamed_at)
		self.assertEqual(self.site().primary_url, site.url)

	def test_the_address_stays_ours_and_theirs_is_only_a_rename_target(self):
		site = self.site()

		self.assertEqual(site.url, "https://site-1z141z4.par-2.example.test")
		self.assertEqual(site.rename_target, "acme.par-2.example.test")

	def test_naming_submits_the_physical_rename_once(self):
		with patch("central.integrations.pilot.rename_site", return_value={"task_id": "task-1"}) as rename:
			self.site().apply_subdomain()
			self.site().apply_subdomain()

		rename.assert_called_once_with(
			self.server.name, "site.local", "acme.par-2.example.test", make_primary=True
		)
		self.assertEqual(self.site().rename_task, "task-1")
		self.assertEqual(self.site().rename_status, "queued")

	def test_a_site_nobody_named_is_never_renamed(self):
		self.site().db_set("subdomain", None)

		with patch("central.integrations.pilot.rename_site") as rename:
			self.site().apply_subdomain()

		rename.assert_not_called()

	def test_a_failed_rename_is_traceable_and_retryable(self):
		site = self.site()
		with patch("central.integrations.pilot.rename_site", side_effect=OSError("pilot unavailable")):
			site.apply_subdomain()

		self.assertIn("Retry", site.rename_error)
		self.assertIn("pilot unavailable", site.rename_diagnostic)

		self.enqueue_doc.reset_mock()
		site.retry_subdomain_rename()

		self.enqueue_doc.assert_called_once()
		self.assertIsNone(site.rename_error)

	def test_claim_only_enqueues_the_rename_after_commit(self):
		self.enqueue_doc.reset_mock()
		with patch("central.integrations.pilot.rename_site") as rename:
			self.site().mark_claimed()

		rename.assert_not_called()
		self.enqueue_doc.assert_called_once_with(
			"Site",
			self.site().name,
			"apply_subdomain",
			queue="short",
			enqueue_after_commit=True,
			job_id=f"site-rename:{self.site().name}",
			deduplicate=True,
		)
		self.assertIsNotNone(self.site().claimed_at)

	def test_a_rename_without_a_task_id_stays_retryable(self):
		site = self.site()
		with patch("central.integrations.pilot.rename_site", return_value={}):
			site.apply_subdomain()

		self.assertFalse(self.site().rename_task)
		self.assertIn("did not return a task", site.rename_error)

	def test_a_rename_pilot_refuses_with_401_is_retried_by_the_next_job(self):
		site = self.site()
		started = frappe.utils.now_datetime()
		with patch("central.integrations.pilot.rename_site", side_effect=pilot_error(401)):
			site.apply_subdomain()

		self.assertEqual(self.site().rename_status, "refused")
		self.assertEqual(self.count_rename_error_logs(since=started), 0)

		self.enqueue_doc.reset_mock()
		retry_refused_renames()
		self.enqueue_doc.assert_not_called()

		self.backdate_rename(claimed_minutes_ago=2)
		retry_refused_renames()
		self.enqueue_doc.assert_called_once()
		self.assertEqual(self.enqueue_doc.call_args.kwargs["job_id"], f"site-rename:{site.name}")

	def test_a_rename_refused_while_pilot_starts_is_retried_with_its_reply(self):
		reply = '{"error": {"code": "invalid_site_name", "message": "Domain provider is not available"}}'
		for status_code in (409, 422, 500, 502, 503, 504):
			with self.subTest(status_code=status_code):
				self.site().db_set({"rename_status": "", "rename_diagnostic": None})
				with patch(
					"central.integrations.pilot.rename_site", side_effect=pilot_error(status_code, reply)
				):
					self.site().apply_subdomain()

				site = self.site()
				self.assertEqual(site.rename_status, "refused")
				self.assertIn("Domain provider is not available", site.rename_diagnostic)

	def test_a_rename_to_a_taken_name_goes_to_an_operator(self):
		reply = '{"error": {"code": "site_name_conflict", "message": "The site name is already in use."}}'
		started = frappe.utils.now_datetime()
		with patch("central.integrations.pilot.rename_site", side_effect=pilot_error(409, reply)):
			self.site().apply_subdomain()

		site = self.site()
		self.assertEqual(site.rename_status, "")
		self.assertIn("already in use", site.rename_diagnostic)
		self.assertEqual(self.count_rename_error_logs(since=started), 1)

	def test_a_final_failure_ends_the_retries_of_a_refused_rename(self):
		blocked = patch.object(BlockedDomain, "validate_assignment", side_effect=frappe.ValidationError)
		conflict = pilot_error(409, '{"error": {"code": "site_name_conflict"}}')
		cases = {
			"name taken": patch("central.integrations.pilot.rename_site", side_effect=conflict),
			"no task": patch("central.integrations.pilot.rename_site", return_value={}),
			"name blocked": blocked,
		}
		for cause, failure in cases.items():
			with self.subTest(cause=cause):
				self.site().db_set("rename_status", "refused")
				with patch("central.integrations.pilot.find_rename_task", return_value=None), failure:
					self.site().apply_subdomain()

				self.enqueue_doc.reset_mock()
				self.backdate_rename(claimed_minutes_ago=2)
				retry_refused_renames()
				self.enqueue_doc.assert_not_called()

	def test_a_rename_with_a_lost_answer_is_retried_without_an_error_log(self):
		started = frappe.utils.now_datetime()
		for error in (requests.ConnectionError("closed"), requests.ReadTimeout("timed out")):
			with self.subTest(error=error):
				self.site().db_set({"rename_status": "", "rename_diagnostic": None})
				with patch("central.integrations.pilot.rename_site", side_effect=error):
					self.site().apply_subdomain()

				self.assertEqual(self.site().rename_status, "refused")
		self.assertEqual(self.count_rename_error_logs(since=started), 0)

	def test_a_retry_takes_the_task_pilot_already_accepted(self):
		self.site().db_set("rename_status", "refused")
		tasks = [self.rename_task("task-7", "running")]
		with (
			patch("central.integrations.pilot.read_pilot", return_value=tasks),
			patch("central.integrations.pilot.rename_site") as rename,
		):
			self.site().apply_subdomain()

		rename.assert_not_called()
		self.assertEqual(self.site().rename_task, "task-7")
		self.assertEqual(self.site().rename_status, "queued")

	def test_a_retry_sends_the_rename_again_when_its_last_task_failed(self):
		self.site().db_set("rename_status", "refused")
		tasks = [
			{"task_id": "task-8", "command": "backup-site", "status": "success", "args": {}},
			self.rename_task("task-7", "failed"),
		]
		with (
			patch("central.integrations.pilot.read_pilot", return_value=tasks),
			patch("central.integrations.pilot.rename_site", return_value={"task_id": "task-9"}) as rename,
		):
			self.site().apply_subdomain()

		rename.assert_called_once()
		self.assertEqual(self.site().rename_task, "task-9")

	def rename_task(self, task_id: str, status: str) -> dict:
		arguments = {"site": "site.local", "new_name": self.site().rename_target}
		return {"task_id": task_id, "command": "rename-site", "status": status, "args": arguments}

	def test_a_deleted_server_ends_the_rename_without_an_error_log(self):
		site = self.site()
		site.db_set("rename_status", "refused")
		self.backdate_rename(claimed_minutes_ago=61)
		frappe.db.set_value("Virtual Machine", self.server.name, "status", "Terminated")
		started = frappe.utils.now_datetime()

		self.enqueue_doc.reset_mock()
		retry_refused_renames()
		with patch("central.integrations.pilot.read_pilot") as read:
			site.apply_subdomain()

		self.enqueue_doc.assert_not_called()
		read.assert_not_called()
		self.assertEqual(self.count_rename_error_logs(since=started), 0)

	def test_a_rename_refused_for_an_hour_goes_to_an_operator(self):
		self.site().db_set({"rename_status": "refused", "rename_diagnostic": "401 Client Error"})
		self.backdate_rename(claimed_minutes_ago=61)
		started = frappe.utils.now_datetime()

		self.enqueue_doc.reset_mock()
		retry_refused_renames()

		site = self.site()
		self.enqueue_doc.assert_not_called()
		self.assertEqual(site.rename_status, "")
		self.assertIn("Retry", site.rename_error)
		self.assertEqual(self.count_rename_error_logs(since=started), 1)

	def backdate_rename(self, claimed_minutes_ago: int) -> None:
		now = frappe.utils.now_datetime()
		frappe.db.set_value(
			"Site",
			self.site().name,
			{
				"claimed_at": frappe.utils.add_to_date(now, minutes=-claimed_minutes_ago),
				"modified": frappe.utils.add_to_date(now, minutes=-2),
			},
			update_modified=False,
		)

	def count_rename_error_logs(self, since: datetime) -> int:
		filters = {
			"method": "Pilot site rename failed",
			"reference_doctype": "Site",
			"reference_name": self.site().name,
			"creation": [">=", since],
		}
		return len(frappe.get_all("Error Log", filters=filters, pluck="name"))

	def test_rename_completion_is_recorded_only_after_pilot_succeeds(self):
		site = self.site()
		site.db_set({"rename_task": "task-1", "rename_status": "queued"})
		with patch("central.integrations.pilot.get_task", return_value={"status": "running"}):
			site.record_rename_status()
		site.reload()
		self.assertEqual(site.rename_status, "running")
		self.assertIsNone(site.rename_completed_at)
		with patch("central.integrations.pilot.get_task", return_value={"status": "success"}) as get_task:
			site.record_rename_status()
		get_task.assert_called_once_with(self.server.name, "task-1")
		site.reload()
		self.assertEqual(site.rename_status, "success")
		self.assertIsNotNone(site.rename_completed_at)
		with patch("central.integrations.pilot.get_task") as get_task:
			site.record_rename_status()
		get_task.assert_not_called()

	def test_a_rename_task_that_fails_soon_after_the_claim_is_sent_again(self):
		self.site().db_set({"rename_task": "task-1", "rename_status": "queued"})
		self.backdate_rename(claimed_minutes_ago=2)
		started = frappe.utils.now_datetime()
		with patch(
			"central.integrations.pilot.get_task",
			return_value={"status": "failed", "failure": {"code": "command_failed"}},
		):
			self.site().record_rename_status()

		site = self.site()
		self.assertEqual(site.rename_status, "refused")
		self.assertIsNone(site.rename_task)
		self.assertIn("command_failed", site.rename_diagnostic)
		self.assertEqual(self.count_rename_error_logs(since=started), 0)

	def test_an_operator_retries_a_rename_task_that_failed(self):
		self.site().db_set(
			{"rename_task": "task-1", "rename_status": "failed", "rename_error": "Pilot did not complete"}
		)

		self.enqueue_doc.reset_mock()
		self.site().retry_subdomain_rename()

		site = self.site()
		self.enqueue_doc.assert_called_once()
		self.assertIsNone(site.rename_task)
		self.assertEqual(site.rename_status, "")

	def test_failed_rename_keeps_the_pilot_failure_for_the_operator(self):
		site = self.site()
		site.db_set({"rename_task": "task-1", "rename_status": "queued"})
		self.backdate_rename(claimed_minutes_ago=61)
		with patch(
			"central.integrations.pilot.get_task",
			return_value={"status": "failed", "failure": {"code": "task_interrupted"}},
		):
			site.record_rename_status()
		site.reload()
		self.assertEqual(site.rename_status, "failed")
		self.assertIn("Inspect the task in Pilot", site.rename_error)
		self.assertIn("task_interrupted", site.rename_diagnostic)
		self.assertIsNone(site.rename_completed_at)
		self.assertTrue(
			frappe.get_all(
				"Error Log",
				filters={
					"method": "Pilot site rename failed",
					"reference_doctype": "Site",
					"reference_name": site.name,
				},
				limit=1,
			)
		)

	def test_an_old_poll_cannot_complete_a_replacement_task(self):
		site = self.site()
		site.db_set({"rename_task": "task-1", "rename_status": "queued"})

		def answer(*args):
			frappe.db.set_value("Site", site.name, "rename_task", "task-2")
			return {"status": "success"}

		with patch("central.integrations.pilot.get_task", side_effect=answer):
			site.record_rename_status()
		site.reload()
		self.assertEqual(site.rename_task, "task-2")
		self.assertEqual(site.rename_status, "queued")
		self.assertIsNone(site.rename_completed_at)

	def test_a_failed_poll_does_not_stop_other_pending_sites(self):
		site = self.site()
		site.db_set({"rename_task": "task-1", "rename_status": "queued"})
		other = frappe.copy_doc(site)
		other.site_name = "second.par-2.example.test"
		other.rename_task = "task-2"
		other.insert()

		def answer(server, task):
			if task == "task-1":
				raise OSError("unreachable")
			return {"status": "success"}

		with (
			patch("central.integrations.pilot.get_task", side_effect=answer),
			patch("frappe.db.commit"),
			patch("frappe.db.rollback"),
			patch("frappe.log_error"),
		):
			poll_site_renames()
		self.assertEqual(site.reload().rename_status, "queued")
		self.assertEqual(other.reload().rename_status, "success")

	def test_a_poll_logs_an_unready_pilot_only_after_the_retry_window(self):
		self.site().db_set({"rename_task": "task-1", "rename_status": "queued"})
		for claimed_minutes_ago, logs in ((2, 0), (61, 1)):
			self.backdate_rename(claimed_minutes_ago)
			with (
				self.subTest(claimed_minutes_ago=claimed_minutes_ago),
				patch("central.integrations.pilot.get_task", side_effect=requests.ReadTimeout),
				patch("frappe.db.commit"),
				patch("frappe.db.rollback"),
				patch("frappe.log_error") as log_error,
			):
				poll_site_renames()
				self.assertEqual(log_error.call_count, logs)


class TestAdminHostname(SiteOnAMachine):
	def observe_and_run_admin_claim(self):
		observe_server(self.server)
		self.enqueue_doc.assert_any_call(
			"Virtual Machine",
			self.server.name,
			"claim_admin_hostname",
			queue="short",
			enqueue_after_commit=True,
			job_id=f"admin-domain:{self.server.name}",
			deduplicate=True,
		)
		self.server.reload().claim_admin_hostname()

	def test_site_discovery_does_not_wait_for_the_admin_api(self):
		self.enroll()
		with patch("central.integrations.pilot.rename_admin_domain", side_effect=TimeoutError) as rename:
			observe_server(self.server)
			self.assertTrue(frappe.db.exists("Site", {"server": self.server.name}))
			rename.assert_not_called()

	def test_a_running_pilot_machine_claims_its_admin_hostname_once(self):
		"""Every Pilot machine needs it, and TLS stays off behind the regional proxy."""
		self.enroll()

		with patch(
			"central.integrations.pilot.rename_admin_domain", return_value={"task_id": "task-2"}
		) as rename:
			self.observe_and_run_admin_claim()
			observe_server(self.server)

		rename.assert_called_once_with(self.server.name, tls=False)
		self.assertEqual(self.server.reload().admin_domain_task, "task-2")

	def test_a_failure_leaves_it_to_the_next_report(self):
		self.enroll()

		with patch("central.integrations.pilot.rename_admin_domain", side_effect=OSError("unreachable")):
			self.observe_and_run_admin_claim()

		server = self.server.reload()
		self.assertIsNone(server.admin_domain_task)
		self.assertIn("retry", server.admin_domain_error)
		self.assertIn("unreachable", server.admin_domain_diagnostic)

	def test_a_proxy_waiting_for_pilot_is_not_a_failure(self):
		self.enroll()
		for status_code in (502, 503):
			response = requests.Response()
			response.status_code = status_code
			with (
				self.subTest(status_code=status_code),
				patch(
					"central.integrations.pilot.rename_admin_domain",
					side_effect=requests.HTTPError(response=response),
				),
				patch("frappe.log_error") as log_error,
			):
				self.observe_and_run_admin_claim()

				log_error.assert_not_called()
				self.assertIsNone(self.server.reload().admin_domain_error)

	def test_a_response_without_a_task_leaves_it_to_the_next_report(self):
		self.enroll()

		with patch("central.integrations.pilot.rename_admin_domain", return_value={}) as rename:
			self.observe_and_run_admin_claim()
			self.observe_and_run_admin_claim()

		self.assertEqual(rename.call_count, 2)
		self.assertIsNone(self.server.reload().admin_domain_task)

	def test_a_stopped_machine_does_not_rename_its_admin_domain(self):
		self.enroll()
		self.client.get_vm.return_value["current_state"] = "stopped"

		with patch("central.integrations.pilot.rename_admin_domain") as rename:
			observe_server(self.server)

		rename.assert_not_called()


class TestSubdomainAvailability(SiteOnAMachine):
	def test_a_name_already_taken_is_refused(self):
		self.enroll()
		observe_server(self.server)
		self.site().db_set("subdomain", "acme")

		self.assertFalse(subdomain_availability("acme")["available"])
		self.assertTrue(subdomain_availability("acme-two")["available"])

	def test_a_name_of_a_terminated_server_is_free_again(self):
		self.enroll()
		observe_server(self.server)
		self.site().db_set("subdomain", "acme")
		self.server.db_set("status", "Terminated")

		self.assertTrue(subdomain_availability("acme")["available"])

	def test_a_route_holds_its_name_until_it_is_removed(self):
		self.enroll()
		observe_server(self.server)
		frappe.db.set_single_value("Central Settings", "wildcard_domain", "example.test")
		zone = f"{self.region.name}.example.test"
		self.region.db_set("proxy_domain", zone)
		frappe.get_doc(
			{
				"doctype": "Site Domain",
				"domain": f"acme.{zone}",
				"team": self.team.name,
				"region": self.region.name,
				"server": self.server.name,
			}
		).insert()

		self.server.db_set("status", "Terminated")
		self.assertFalse(subdomain_availability("acme")["available"])

	def test_a_malformed_or_reserved_name_is_refused(self):
		for name in ("", "-acme", "acme.two", "proxy", "admin"):
			with self.subTest(name=name):
				self.assertFalse(subdomain_availability(name)["available"])

	def test_a_name_without_a_letter_is_refused(self):
		for name in ("9876543210", "98-76"):
			with self.subTest(name=name):
				answer = subdomain_availability(name)
				self.assertFalse(answer["available"])
				self.assertEqual(answer["reason"], "Include at least one letter.")

		unique = "acme2" + frappe.generate_hash(length=6).lower()
		self.assertTrue(subdomain_availability(unique)["available"])

	def test_a_name_typed_in_capitals_is_taken_as_written(self):
		# A unique base keeps the availability check independent of subdomains a shared
		# site already holds, while still exercising the trim-and-lowercase normalization.
		unique = "acme" + frappe.generate_hash(length=6).lower()
		answer = subdomain_availability(f"  {unique.upper()}  ")

		self.assertTrue(answer["available"])
		self.assertEqual(answer["subdomain"], unique)


class TestSuggestedSubdomain(SiteOnAMachine):
	def setUp(self):
		super().setUp()
		self.unique = frappe.generate_hash(length=6).lower()

	def signup(self, email: str, first_name: str) -> str:
		user = ensure_user(email)
		frappe.db.set_value("User", user, "first_name", first_name)
		return user

	def test_a_work_email_suggests_its_company(self):
		user = self.signup(f"asha@acme{self.unique}.co.in", "Asha")

		self.assertEqual(get_suggested_subdomain(user), f"acme{self.unique}")

	def test_a_mail_subdomain_suggests_the_company_before_the_suffix(self):
		user = self.signup(f"asha@eng.acme{self.unique}.com", "Asha")
		student = self.signup(f"ravi{self.unique}@student.mes{self.unique}.ac.in", "Ravi")

		self.assertEqual(get_suggested_subdomain(user), f"acme{self.unique}")
		self.assertEqual(get_suggested_subdomain(student), f"mes{self.unique}")

	def test_a_free_mail_address_suggests_the_first_name(self):
		user = self.signup(f"zoe{self.unique}@gmail.com", f"Zoë {self.unique}")

		self.assertEqual(get_suggested_subdomain(user), f"zoe-{self.unique}")

	def test_a_taken_name_suggests_a_numbered_variant(self):
		self.enroll()
		observe_server(self.server)
		self.site().db_set("subdomain", f"acme{self.unique}")
		user = self.signup(f"asha@acme{self.unique}.com", "Asha")

		self.assertEqual(get_suggested_subdomain(user), f"acme{self.unique}-2")

	def test_a_name_without_a_letter_suggests_nothing(self):
		user = self.signup(f"{self.unique}@yahoo.com", "9876543210")

		self.assertIsNone(get_suggested_subdomain(user))


class TestTrialCreationIsQueued(IntegrationTestCase):
	"""A trial returns durable intent while the regional operation runs after commit."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)

	def start(self):
		from central.site_provisioning import create_trial_site

		with (
			patch("central.site_provisioning.validated_subdomain", return_value="acme"),
			patch("central.site_provisioning.get_signup_product", return_value=Mock(signup_app="raven")),
			patch("central.site_provisioning.trial_configuration", return_value={}),
			patch("central.site_provisioning.submit_request") as submit,
		):
			action = frappe.get_doc(
				{
					"doctype": "Resource Action",
					"resource_type": "Site",
					"action": "create",
					"team": frappe.get_doc(
						{"doctype": "Team", "team_name": "Inline", "owner_user": "Administrator"}
					)
					.insert()
					.name,
					"requested_by": "Administrator",
					"correlation_id": frappe.generate_hash(length=32),
					"status": "Queued",
				}
			).insert(ignore_permissions=True)
			submit.return_value = action.customer_status()
			self.action = action
			return create_trial_site(None, "acme", "key-" + frappe.generate_hash(length=8), "raven")

	def test_creation_returns_the_queued_action(self):
		status = self.start()

		self.assertEqual(status["status"], "Queued")
		self.assertEqual(status["action"], self.action.name)

	def test_site_and_server_requests_use_the_same_queue(self):
		team = frappe.get_doc(
			{"doctype": "Team", "team_name": "Queued", "owner_user": "Administrator"}
		).insert()

		with patch("frappe.enqueue") as enqueue:
			for resource_type in ("Site", "Server"):
				frappe.get_doc(
					{
						"doctype": "Resource Action",
						"resource_type": resource_type,
						"action": "create",
						"team": team.name,
						"requested_by": "Administrator",
						"correlation_id": frappe.generate_hash(length=32),
						"status": "Queued",
					}
				).insert(ignore_permissions=True)

		self.assertEqual(enqueue.call_count, 2)


class TestTrialFunnelEvents(SiteOnAMachine):
	"""A trial's create request sends its funnel step once, with the product it named."""

	def queue(self, resource_type: str):
		return frappe.get_doc(
			{
				"doctype": "Resource Action",
				"action": "create",
				"team": self.team.name,
				"region": self.region.name,
				"title": self.server.name,
				"resource_type": resource_type,
				"request_key": "request-" + frappe.generate_hash(length=8),
				"request_payload": {"image_tags": {"purpose": "pilot"}, "site": {"product": "raven"}},
			}
		).insert(ignore_permissions=True)

	def captured(self, resource_type: str):
		with patch("central.signups.funnel.capture") as capture:
			self.queue(resource_type)
			capture.assert_not_called()
			frappe.db.after_commit.run()

		return capture

	def test_a_trial_request_is_sent_once_after_commit_under_the_customer_team(self):
		capture = self.captured("Site")

		capture.assert_called_once()
		self.assertEqual(capture.call_args.args[0], "trial_requested")
		self.assertEqual(capture.call_args.kwargs["team"], self.team.name)
		self.assertEqual(capture.call_args.kwargs["properties"]["product"], "raven")

	def test_a_trial_event_names_the_user_by_email_not_by_id(self):
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": f"funnel.{frappe.generate_hash(length=8)}@example.com",
				"first_name": "Funnel",
			}
		).insert(ignore_permissions=True)
		email = f"moved.{frappe.generate_hash(length=8)}@example.com"
		frappe.db.set_value("User", user.name, "email", email)

		with patch("central.signups.funnel.capture") as capture:
			capture_trial_event("trial_claimed", self.team.name, "raven", user=user.name)
			frappe.db.after_commit.run()

		self.assertEqual(capture.call_args.kwargs["user"], email)

	def test_a_trial_request_carries_how_the_team_first_found_us(self):
		self.team.db_set(
			{
				"utm_source": "linkedin",
				"utm_campaign": "erp-launch",
				"utm_content": "https://www.linkedin.com/posts/123",
				"referrer": None,
			}
		)

		properties = self.captured("Site").call_args.kwargs["properties"]

		self.assertEqual(properties["utm_source"], "linkedin")
		self.assertEqual(properties["utm_campaign"], "erp-launch")
		self.assertEqual(properties["utm_content"], "https://www.linkedin.com/posts/123")
		self.assertIsNone(properties["referrer"])
		self.assertIsNone(properties["affiliate"])

	def test_a_server_request_sends_no_trial_event(self):
		self.captured("Server").assert_not_called()


class TestTrialSignIn(SiteOnAMachine):
	"""A member of the team signs in to their trial site as themselves."""

	def setUp(self):
		super().setUp()
		frappe.get_doc(
			{
				"doctype": "Resource Action",
				"action": "create",
				"team": self.team.name,
				"region": self.region.name,
				"title": self.server.name,
				"server": self.server.name,
				"resource_type": "Site",
				"request_key": "request-" + frappe.generate_hash(length=8),
				"request_payload": {"image_tags": {"purpose": "pilot"}, "site": {"product": None}},
			}
		).insert(ignore_permissions=True)
		self.enroll()
		observe_server(self.server)

	def test_a_team_member_signs_in_as_themselves_and_an_outsider_as_administrator(self):
		site = self.site()

		self.assertEqual(site.get_login_user("Administrator")[0], "Administrator")
		self.assertEqual(site.get_login_user("outsider@example.test"), (None, None))

	def test_a_site_that_is_not_a_trial_keeps_administrator(self):
		frappe.db.delete("Resource Action", {"server": self.server.name})

		self.assertEqual(self.site().get_login_user("Administrator"), (None, None))
