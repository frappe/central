import base64
import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.password import remove_encrypted_password

from central.api.state_delivery import REGION_HEADER, SOURCE_HEADER, receive
from central.errors import AtlasConnectionError, AtlasResourceGone
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine
from central.integrations.atlas import AtlasClient
from central.integrations.state_delivery import (
	accept_atlas_report,
	accept_cargo_report,
	apply_atlas_report,
)

SECRET = "delivery-test-secret"


class TestStateDelivery(IntegrationTestCase):
	"""One region reports what it sees. Central takes the report only from a delivery it
	can authenticate, and only when the report says something new."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		# A request always has a caller IP, and the code under test reads it.
		self.addCleanup(setattr, frappe.local, "request_ip", getattr(frappe.local, "request_ip", None))
		frappe.local.request_ip = "203.0.113.9"
		self.addCleanup(frappe.db.rollback)
		self.enterContext(patch.object(VirtualMachine, "ensure_subscription_enabled"))
		self.enterContext(patch.object(VirtualMachine, "disable_active_subscription"))
		self.team = frappe.get_doc(
			{"doctype": "Team", "team_name": "Delivery", "owner_user": "Administrator"}
		).insert()
		self.cluster = frappe.get_doc(
			{
				"doctype": "Region",
				"region": "delivery-" + frappe.generate_hash(length=8),
				"base_url": "https://atlas.example.test",
				"status": "Active",
			}
		)
		self.cluster.webhook_secret = SECRET
		self.cluster.insert()
		self.server = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": "server-" + frappe.generate_hash(length=8),
				"team": self.team.name,
				"region": self.cluster.name,
				"atlas_vm_id": "vm-00007",
				"status": "Stopped",
			}
		).insert()
		self.queued = self.enterContext(patch("central.integrations.state_delivery.frappe.enqueue"))

	# — Helpers

	def deliver(self, report: dict, *, secret: str = SECRET, region: str | None = None) -> dict:
		"""Sign a report the way Frappe's Webhook does, then hand it to the receiver."""
		body = json.dumps(report).encode()
		signature = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
		return accept_atlas_report(
			raw_body=body,
			region=self.cluster.name if region is None else region,
			signature=signature,
		)

	def state_report(self, status: str = "running", **overrides) -> dict:
		report = {
			"event": "vm.state",
			"virtual_machine": "vm-00007",
			"status": status,
			"observed_at": str(frappe.utils.now_datetime()),
		}
		report.update(overrides)
		return report

	def apply(self, report: dict) -> None:
		apply_atlas_report(self.cluster.name, report)

	def apply_deletion(self, **answer) -> None:
		"""Apply a deletion report while Atlas gives `answer` to the read of the server. The job
		runs as Guest, because a region signs its report and has no session."""
		answer = answer or {"side_effect": AtlasResourceGone("gone")}
		with self.set_user("Guest"), patch.object(AtlasClient, "get_vm", **answer):
			self.apply(self.state_report(event="vm.state.deleted"))

	# — Authentication

	def test_a_wrong_signature_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.deliver(self.state_report(), secret="not-the-secret")

	def test_a_missing_header_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			accept_atlas_report(raw_body=b"{}", region=self.cluster.name, signature=None)
		with self.assertRaises(frappe.PermissionError):
			accept_atlas_report(raw_body=b"{}", region=None, signature="signature")

	def test_an_unknown_region_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.deliver(self.state_report(), region="no-such-region")

	def test_a_disabled_region_is_refused(self):
		self.cluster.db_set("status", "Disabled")
		with self.assertRaises(frappe.PermissionError):
			self.deliver(self.state_report())

	def test_a_region_without_a_secret_is_refused(self):
		self.cluster.webhook_secret = None
		self.cluster.save()
		with self.assertRaises(frappe.PermissionError):
			self.deliver(self.state_report())

	def test_both_secrets_sign_until_the_alternate_one_expires(self):
		self.cluster.alternate_webhook_secret = "alternate-secret"
		for expires_in_minutes, is_accepted in ((None, True), (1, True), (-1, False)):
			with self.subTest(expires_in_minutes=expires_in_minutes):
				self.cluster.alternate_webhook_secret_expires_at = (
					frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=expires_in_minutes)
					if expires_in_minutes
					else None
				)
				self.cluster.save()

				self.assertTrue(self.deliver(self.state_report())["queued"])
				if is_accepted:
					self.assertTrue(self.deliver(self.state_report(), secret="alternate-secret")["queued"])
				else:
					with self.assertRaises(frappe.PermissionError):
						self.deliver(self.state_report(), secret="alternate-secret")

	def test_a_refusal_never_says_which_check_failed(self):
		with self.assertRaises(frappe.PermissionError) as wrong_secret:
			self.deliver(self.state_report(), secret="not-the-secret")
		with self.assertRaises(frappe.PermissionError) as unknown_region:
			self.deliver(self.state_report(), region="no-such-region")
		self.assertEqual(str(wrong_secret.exception), str(unknown_region.exception))

	def test_repeated_refusals_from_one_caller_are_logged_once(self):
		ip = f"test-{frappe.generate_hash(length=8)}"
		before = len(
			frappe.get_all("Error Log", filters={"method": "Rejected regional state report"}, pluck="name")
		)

		frappe.local.request_ip = ip
		for _ in range(3):
			with self.assertRaises(frappe.PermissionError):
				self.deliver(self.state_report(), region="x" * 5000)

		logged = frappe.get_all(
			"Error Log", filters={"method": "Rejected regional state report"}, pluck="error", limit=0
		)
		self.assertEqual(len(logged), before + 1)
		self.assertLessEqual(
			len(frappe.get_last_doc("Error Log", filters={"method": "Rejected regional state report"}).error),
			200,
		)

	# — What Central does with an authenticated report

	def test_a_new_state_is_queued_and_applied(self):
		report = self.state_report()
		self.assertEqual(self.deliver(report), {"queued": True, "resource_id": self.server.name})
		self.queued.assert_called_once()

		self.apply(report)
		self.assertEqual(self.server.reload().status, "Running")
		self.queued.assert_any_call(
			"central.integrations.servers.refresh_server",
			name=self.server.name,
			enqueue_after_commit=True,
			job_id=f"server-refresh:{self.server.name}",
			deduplicate=True,
		)

	def test_a_repeated_delivery_is_ignored(self):
		"""Frappe retries a failed delivery, so the same report can arrive twice. The
		second one carries a state Central already recorded, which is the dedupe."""
		report = self.state_report()
		self.deliver(report)
		self.apply(report)

		self.assertEqual(self.deliver(report), {"queued": False, "ignored": "no change"})
		self.assertEqual(self.server.reload().status, "Running")

	def test_a_newer_unchanged_report_advances_the_ordering_watermark(self):
		"""Running at T3 makes a delayed Stopped at T2 stale, even though T3 did not
		change the visible state."""
		self.apply(self.state_report(status="running", observed_at="2026-06-01 00:00:00"))

		unchanged = self.state_report(status="running", observed_at="2026-06-03 00:00:00")
		self.assertEqual(self.deliver(unchanged), {"queued": False, "ignored": "no change"})
		self.assertEqual(
			frappe.utils.get_datetime(self.server.reload().last_reported_at),
			frappe.utils.get_datetime("2026-06-03 00:00:00"),
		)

		delayed = self.state_report(status="stopped", observed_at="2026-06-02 00:00:00")
		self.assertEqual(self.deliver(delayed), {"queued": False, "ignored": "stale report"})
		self.assertEqual(self.server.reload().status, "Running")

	def test_a_report_requires_a_valid_source_timestamp(self):
		self.assertEqual(
			self.deliver(self.state_report(observed_at="not-a-time")),
			{"queued": False, "ignored": "invalid observed_at"},
		)
		self.queued.assert_not_called()

	def test_a_report_from_the_future_is_refused_beyond_a_small_clock_difference(self):
		def ahead(minutes: int) -> str:
			return str(frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=minutes))

		self.assertEqual(
			self.deliver(self.state_report(observed_at=ahead(10))),
			{"queued": False, "ignored": "invalid observed_at"},
		)
		self.apply(self.state_report(observed_at=ahead(10)))
		self.assertEqual(self.server.reload().status, "Stopped")

		self.assertTrue(self.deliver(self.state_report(observed_at=ahead(2)))["queued"])

	def test_a_report_older_than_the_last_is_dropped(self):
		"""An older observed_at is a reorder or replay and must not overwrite a newer state."""
		self.apply(self.state_report(status="running", observed_at="2026-06-02 00:00:00"))
		self.assertEqual(self.server.reload().status, "Running")

		self.apply(self.state_report(status="stopped", observed_at="2026-06-01 00:00:00"))
		self.assertEqual(self.server.reload().status, "Running")

	def test_a_newer_report_overwrites_an_earlier_one(self):
		"""A newer observed_at is applied, so a genuine later change still lands."""
		self.apply(self.state_report(status="running", observed_at="2026-06-01 00:00:00"))
		self.assertEqual(self.server.reload().status, "Running")

		self.apply(self.state_report(status="stopped", observed_at="2026-06-02 00:00:00"))
		self.assertEqual(self.server.reload().status, "Stopped")

	def test_the_reported_host_is_recorded(self):
		self.apply(self.state_report(server="host-1"))
		self.assertEqual(self.server.reload().atlas_host_id, "host-1")

	def test_a_report_without_a_host_keeps_the_known_host(self):
		self.server.db_set("atlas_host_id", "host-1")
		self.apply(self.state_report())
		self.assertEqual(self.server.reload().atlas_host_id, "host-1")

	def test_a_host_move_is_applied_when_the_state_is_unchanged(self):
		self.server.db_set({"status": "Running", "atlas_host_id": "host-1"})

		report = self.state_report(server="host-2")
		self.assertEqual(self.deliver(report), {"queued": True, "resource_id": self.server.name})
		self.apply(report)
		self.assertEqual(self.server.reload().atlas_host_id, "host-2")

	def test_a_sleep_state_change_is_applied_when_the_status_is_unchanged(self):
		self.server.db_set("sleep_state", "Sleeping")

		report = self.state_report(status="stopped", sleep_state="deep-sleeping")
		self.assertEqual(self.deliver(report), {"queued": True, "resource_id": self.server.name})
		self.apply(report)
		self.assertEqual(self.server.reload().sleep_state, "Deep Sleeping")

	def test_a_wake_clears_the_sleep_state(self):
		self.server.db_set("sleep_state", "Sleeping")

		self.apply(self.state_report(status="running", sleep_state=""))
		self.server.reload()
		self.assertEqual((self.server.status, self.server.sleep_state), ("Running", ""))

	def test_an_unchanged_state_is_ignored(self):
		self.server.db_set("status", "Running")

		self.assertEqual(self.deliver(self.state_report()), {"queued": False, "ignored": "no change"})
		self.queued.assert_not_called()

	def test_the_recorded_time_is_Central_own_clock(self):
		"""A report carries the region's clock and a scoped read carries Central's, so
		ordering by the report would let skew between them suppress events."""
		behind = str(frappe.utils.add_to_date(frappe.utils.now_datetime(), days=-1))

		self.apply(self.state_report(observed_at=behind))
		self.server.reload()
		self.assertEqual(self.server.status, "Running")
		self.assertGreater(
			frappe.utils.get_datetime(self.server.state_observed_at), frappe.utils.get_datetime(behind)
		)

	def test_one_region_cannot_report_on_another_region_server(self):
		"""A VM id is only unique inside its region, so a signed report from the wrong
		region must not reach a server of the same id somewhere else."""
		other_cluster = frappe.get_doc(
			{
				"doctype": "Region",
				"region": "delivery-" + frappe.generate_hash(length=8),
				"base_url": "https://atlas.neighbour.test",
				"status": "Active",
			}
		)
		other_cluster.webhook_secret = SECRET
		other_cluster.insert()

		reply = self.deliver(self.state_report(status="stopped"), region=other_cluster.name)
		self.assertEqual(reply, {"queued": False, "ignored": "unknown server"})
		self.assertEqual(self.server.reload().status, "Stopped")

	def test_an_unknown_server_is_ignored(self):
		report = self.state_report(virtual_machine="vm-99999")

		self.assertEqual(self.deliver(report), {"queued": False, "ignored": "unknown server"})

	def test_an_unsupported_event_or_status_is_ignored(self):
		self.assertEqual(
			self.deliver(self.state_report(event="vm.resized")),
			{"queued": False, "ignored": "unsupported event 'vm.resized'"},
		)
		self.assertEqual(
			self.deliver(self.state_report(status="melting")),
			{"queued": False, "ignored": "unsupported status 'melting'"},
		)

	def test_a_body_that_is_not_an_object_is_ignored(self):
		self.assertEqual(self.deliver(["vm-00007"]), {"queued": False, "ignored": "unreadable body"})

	# — A deleted server

	def test_a_deletion_ignores_the_ordering_watermark(self):
		"""The body repeats the last cached report, so its observed_at is never newer
		than the one Central already holds."""
		observed_at = "2026-06-01 00:00:00"
		self.apply(self.state_report(status="running", observed_at=observed_at))

		report = self.state_report(event="vm.state.deleted", status="running", observed_at=observed_at)
		self.assertEqual(self.deliver(report), {"queued": True, "resource_id": self.server.name})
		with patch.object(AtlasClient, "get_vm", side_effect=AtlasResourceGone("gone")):
			self.apply(report)
		self.assertEqual(self.server.reload().status, "Terminated")

	def test_a_deletion_of_a_server_that_atlas_still_has_records_its_real_state(self):
		remote = {
			"id": self.server.atlas_vm_id,
			"tenant_id": self.team.tenant_id,
			"current_state": "running",
			"compute": {"cpu_millicores": 1000, "memory_mib": 2048},
			"disk": {"size_mib": 10240},
			"network": {},
		}

		self.apply_deletion(return_value=remote)
		self.assertEqual(self.server.reload().status, "Running")

	def test_a_deletion_changes_nothing_while_atlas_cannot_answer(self):
		with self.assertRaises(AtlasConnectionError):
			self.apply_deletion(side_effect=AtlasConnectionError("timeout"))

		self.assertEqual(self.server.reload().status, "Stopped")

	def test_a_deletion_of_a_terminated_server_is_ignored(self):
		self.server.db_set("status", "Terminated")

		report = self.state_report(event="vm.state.deleted")
		self.assertEqual(self.deliver(report), {"queued": False, "ignored": "no change"})
		self.queued.assert_not_called()

	def test_a_deletion_revokes_the_server_pilot_credential(self):
		credential = "credential-" + frappe.generate_hash(length=8)
		token = PilotCredential.mint(
			self.team.name, credential, server=self.server.name, audience_id=credential
		)

		self.apply_deletion()
		self.assertIsNone(PilotCredential.verify(token))

	def test_a_deletion_completes_a_waiting_terminate(self):
		action = self._action("terminate")

		self.apply_deletion()
		self.assertEqual(frappe.db.get_value("Resource Action", action, "status"), "Succeeded")

	# — The action waiting on the report

	def test_the_waiting_action_succeeds_on_its_goal_state(self):
		action = self._action("start")

		self.apply(self.state_report())
		self.assertEqual(frappe.db.get_value("Resource Action", action, "status"), "Succeeded")

	def test_the_waiting_action_is_left_alone_on_any_other_state(self):
		action = self._action("stop")

		self.apply(self.state_report())
		self.assertEqual(frappe.db.get_value("Resource Action", action, "status"), "Sent")

	def _action(self, verb: str) -> str:
		"""A dispatched action waiting for this server to reach its goal state."""
		action = frappe.get_doc(
			{
				"doctype": "Resource Action",
				"resource_type": "Server",
				"action": verb,
				"team": self.team.name,
				"region": self.cluster.name,
				"resource_id": self.server.name,
				"server": self.server.name,
				"remote_vm_id": self.server.atlas_vm_id,
				"requested_by": "Administrator",
				"correlation_id": frappe.generate_hash(length=32),
				"status": "Sent",
			}
		).insert(ignore_permissions=True)
		return action.name


class TestDeliveryRouting(IntegrationTestCase):
	"""One endpoint serves every plane, so the source header picks the handler."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		# A request always has a caller IP, and the code under test reads it.
		self.addCleanup(setattr, frappe.local, "request_ip", getattr(frappe.local, "request_ip", None))
		frappe.local.request_ip = "203.0.113.9"
		self.accepted = self.enterContext(
			patch("central.api.state_delivery.state_delivery.accept_atlas_report")
		)
		self.accepted_cargo = self.enterContext(
			patch("central.api.state_delivery.state_delivery.accept_cargo_report")
		)
		frappe.local.request = SimpleNamespace(get_data=lambda: b"{}")
		self.addCleanup(delattr, frappe.local, "request")

	def deliver(self, source: str | None) -> dict:
		headers = {SOURCE_HEADER: source, REGION_HEADER: "region", "X-Frappe-Webhook-Signature": "s"}
		with patch("central.api.state_delivery.frappe.get_request_header", headers.get):
			return receive()

	def test_the_header_is_read_whatever_its_case(self):
		self.deliver("Atlas")

		self.assertTrue(self.accepted.called)

	def test_a_cargo_delivery_reaches_the_service_handler(self):
		self.deliver("cargo")

		self.assertTrue(self.accepted_cargo.called)
		self.assertFalse(self.accepted.called)

	def test_a_delivery_that_names_no_sender_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.deliver(None)

		self.assertFalse(self.accepted.called)

	def test_an_unknown_sender_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.deliver("pilot")

		self.assertFalse(self.accepted.called)


class TestCargoServiceDelivery(IntegrationTestCase):
	"""A region reports what it serves. Central records it only from a delivery its own
	Cargo secret signed, and only for a service and a state Central knows."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		# A request always has a caller IP, and the code under test reads it.
		self.addCleanup(setattr, frappe.local, "request_ip", getattr(frappe.local, "request_ip", None))
		frappe.local.request_ip = "203.0.113.9"
		self.addCleanup(frappe.db.rollback)
		self.region = frappe.get_doc(
			{
				"doctype": "Region",
				"region": "service-" + frappe.generate_hash(length=8),
				"cargo_base_url": "https://cargo.example.test",
				"cargo_status": "Registered",
				"proxy_domain": "par-9.example.test",
			}
		)
		self.region.cargo_webhook_secret = SECRET
		self.region.insert()

	# — Helpers

	def deliver(self, report: dict, *, secret: str = SECRET, region: str | None = None) -> dict:
		body = json.dumps(report).encode()
		signature = base64.b64encode(hmac.new(secret.encode(), body, hashlib.sha256).digest()).decode()
		return accept_cargo_report(
			raw_body=body,
			region=self.region.name if region is None else region,
			signature=signature,
		)

	def service_report(self, **overrides) -> dict:
		report = {
			"region": self.region.name,
			"service": "storage",
			"status": "Available",
			"service_endpoint": "https://s3-svc.par-9.example.test",
		}
		report.update(overrides)
		return report

	def detail(self, service: str = "storage"):
		return frappe.get_doc("Service Detail", f"{self.region.name}-{service}")

	# — Authentication

	def test_a_wrong_signature_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.deliver(self.service_report(), secret="not-the-secret")

	def test_a_missing_header_is_refused(self):
		with self.assertRaises(frappe.PermissionError):
			self.deliver(self.service_report(), region="")

	def test_an_unregistered_region_is_refused(self):
		self.region.db_set("cargo_status", "Outstanding")

		with self.assertRaises(frappe.PermissionError):
			self.deliver(self.service_report())

	def test_a_region_without_a_secret_is_refused(self):
		remove_encrypted_password("Region", self.region.name, "cargo_webhook_secret")
		frappe.clear_document_cache("Region", self.region.name)

		with self.assertRaises(frappe.PermissionError):
			self.deliver(self.service_report())

	def test_one_region_cannot_report_for_another(self):
		other = frappe.get_doc(
			{"doctype": "Region", "region": "other-" + frappe.generate_hash(length=8)}
		).insert()

		with self.assertRaises(frappe.PermissionError):
			self.deliver(self.service_report(), region=other.name)

	# — What Central records

	def test_a_reported_service_is_recorded_against_its_region(self):
		self.deliver(self.service_report())
		detail = self.detail()

		self.assertEqual(detail.region, self.region.name)
		self.assertEqual(detail.service, "storage")
		self.assertEqual(detail.status, "Available")
		self.assertEqual(detail.service_endpoint, "https://s3-svc.par-9.example.test")

	def test_each_service_of_a_region_gets_its_own_row(self):
		mesh_address = "http://internal-telemetry-svc.par-9.example.test"
		self.deliver(self.service_report())
		self.deliver(self.service_report(service="telemetry", service_endpoint=mesh_address))

		self.assertEqual(self.detail("storage").service, "storage")
		self.assertEqual(self.detail("telemetry").service_endpoint, mesh_address)

	def test_reporting_again_rewrites_the_same_row(self):
		self.deliver(self.service_report())
		self.deliver(self.service_report(status="Not Available", service_endpoint=None))
		detail = self.detail()

		self.assertEqual(detail.status, "Not Available")
		self.assertEqual(frappe.db.count("Service Detail", {"region": self.region.name}), 1)

	def test_the_activation_time_is_the_first_one_reported(self):
		self.deliver(self.service_report())
		activated = self.detail().activated_on

		self.deliver(self.service_report())

		self.assertEqual(self.detail().activated_on, activated)

	def test_coming_back_after_an_outage_is_a_new_activation(self):
		self.deliver(self.service_report())
		activated = self.detail().activated_on
		self.deliver(self.service_report(status="Not Available"))

		self.deliver(self.service_report())

		self.assertGreaterEqual(self.detail().activated_on, activated)
		self.assertEqual(self.detail().status, "Available")

	# — What Central refuses to record

	def test_an_address_that_is_not_the_regions_own_is_ignored(self):
		self.deliver(self.service_report())

		for address in (
			"https://s3-svc.elsewhere.test",
			"https://customer.par-9.example.test",
			"http://s3-svc.par-9.example.test",
			"https://s3-svc.par-9.example.test@elsewhere.test",
			"http://internal-telemetry-svc.par-9.example.test",
			"http://10.0.0.5",
			["https://s3-svc.par-9.example.test"],
		):
			with self.subTest(address=address):
				reply = self.deliver(self.service_report(service_endpoint=address))
				self.assertIn("not an address of this region", reply["ignored"])

		self.assertEqual(self.detail().service_endpoint, "https://s3-svc.par-9.example.test")

	def test_an_address_below_the_wildcard_domain_is_recorded(self):
		self.region.db_set("proxy_domain", None)
		frappe.db.set_single_value("Central Settings", "wildcard_domain", "example.test")
		address = f"https://s3-svc.{self.region.name}.example.test"

		self.deliver(self.service_report(service_endpoint=address))
		self.assertEqual(self.detail().service_endpoint, address)

	def test_an_unknown_service_is_ignored(self):
		reply = self.deliver(self.service_report(service="database"))

		self.assertIn("unsupported service", reply["ignored"])
		self.assertFalse(frappe.db.exists("Service Detail", {"region": self.region.name}))

	def test_an_unknown_status_is_ignored(self):
		reply = self.deliver(self.service_report(status="Active"))

		self.assertIn("unsupported status", reply["ignored"])
		self.assertFalse(frappe.db.exists("Service Detail", {"region": self.region.name}))

	def test_a_body_that_is_not_an_object_is_ignored(self):
		body = b"[]"
		signature = base64.b64encode(hmac.new(SECRET.encode(), body, hashlib.sha256).digest()).decode()

		reply = accept_cargo_report(raw_body=body, region=self.region.name, signature=signature)

		self.assertEqual(reply["ignored"], "unreadable body")
