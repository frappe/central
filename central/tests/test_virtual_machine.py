from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from central.billing.tests.utils import make_plan
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.infrastructure.doctype.user_mail_account.user_mail_account import UserMailAccount
from central.tests.test_iam import ensure_user
from central.tests.test_server_overview import make_public_key
from central.tests.utils import ensure_atlas_instance


class TestVirtualMachine(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.owner = ensure_user("server.owner@example.test")
		self.team = frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": "VM Team",
				"owner_user": self.owner,
				"members": [{"user": self.owner, "role": "Owner", "status": "Active"}],
			}
		).insert()
		self.cluster = "blr-server"
		ensure_atlas_instance(self.cluster)

	def test_server_named_by_resource_id_and_links(self):
		server = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": "vm-xyz",
				"team": self.team.name,
				"region": self.cluster,
				"status": "Running",
				"gateway_url": "http://localhost:3030",
			}
		).insert()
		self.assertEqual(server.name, "vm-xyz")
		self.assertEqual(server.team, self.team.name)
		self.assertEqual(server.region, self.cluster)

	def test_operator_can_queue_route_removal_for_a_terminated_server(self):
		server = self._server("vm-routes-gone", "Terminated")

		with patch("frappe.enqueue") as enqueue:
			server.remove_routes()

		enqueue.assert_called_once()
		self.assertEqual(enqueue.call_args.kwargs["server"], server.name)

	def test_termination_revokes_the_pilot_and_removes_the_mailbox(self):
		server = self._server("vm-ends", "Running")
		credential = "pcred-vm-ends"
		PilotCredential.mint(
			team=self.team.name, pilot_credential_id=credential, server=server.name, audience_id=credential
		)

		with patch.object(UserMailAccount, "queue_removal") as queue_removal, patch("frappe.enqueue"):
			server.status = "Terminated"
			server.save()

		self.assertEqual(frappe.db.get_value("Pilot Credential", credential, "status"), "Revoked")
		queue_removal.assert_called_once_with(server=server.name)

	def test_an_operator_revokes_a_servers_pilot_access(self):
		server = self._server("vm-revoke", "Running")
		credential = "pcred-vm-revoke"
		PilotCredential.mint(
			team=self.team.name, pilot_credential_id=credential, server=server.name, audience_id=credential
		)

		frappe.set_user(self.owner)
		with self.assertRaises(frappe.PermissionError):
			server.revoke_pilot_access()
		frappe.set_user("Administrator")
		server.revoke_pilot_access()

		self.assertEqual(frappe.db.get_value("Pilot Credential", credential, "status"), "Revoked")
		self.assertTrue(
			frappe.db.exists("Comment", {"reference_name": server.name, "content": ("like", "%revoked%")})
		)

	def test_an_operator_revokes_one_credential(self):
		credential = "pcred-one"
		PilotCredential.mint(team=self.team.name, pilot_credential_id=credential, audience_id=credential)
		doc = frappe.get_doc("Pilot Credential", credential)

		frappe.set_user(self.owner)
		with self.assertRaises(frappe.PermissionError):
			doc.revoke_from_desk()
		frappe.set_user("Administrator")
		doc.revoke_from_desk()

		self.assertEqual(frappe.db.get_value("Pilot Credential", credential, "status"), "Revoked")

	def test_admin_domain_retry_needs_a_failure_and_asks_pilot_again(self):
		server = self._server("vm-admin-domain", "Running")
		with self.assertRaisesRegex(frappe.ValidationError, "no failure to retry"):
			server.retry_admin_domain()

		server.db_set("admin_domain_error", "Pilot did not accept the admin hostname change.")
		with patch.object(type(server), "claim_admin_hostname") as claim:
			server.retry_admin_domain()
		claim.assert_called_once()

	def test_an_operator_retries_a_failed_ssh_key_sync(self):
		key = frappe.get_doc(
			{
				"doctype": "Team SSH Key",
				"team": self.team.name,
				"title": "Ops",
				"public_key": make_public_key(),
			}
		).insert()
		with patch.object(type(key), "queue_sync") as queue_sync:
			key.retry_sync()
		queue_sync.assert_called_once()

	def test_route_removal_is_refused_for_a_live_server(self):
		server = self._server("vm-routes-live", "Running")

		with patch("frappe.enqueue") as enqueue, self.assertRaises(frappe.ValidationError):
			server.remove_routes()

		enqueue.assert_not_called()

	def test_a_team_member_cannot_queue_route_removal(self):
		server = self._server("vm-routes-member", "Terminated")

		frappe.set_user(self.owner)
		try:
			with patch("frappe.enqueue") as enqueue, self.assertRaises(frappe.PermissionError):
				server.remove_routes()
		finally:
			frappe.set_user("Administrator")

		enqueue.assert_not_called()

	def test_failed_and_terminated_states_queue_notifications(self):
		server = self._server("vm-state-events", "Pending")

		with (
			patch.object(server, "sync_subscription_on_status_change"),
			patch("central.notification.engine.queue_event") as queue_event,
			patch.object(server, "enqueue_route_removal"),
		):
			server.status = "Failed"
			server.save()
			server.status = "Terminated"
			server.save()

		self.assertEqual(
			[call.args[1] for call in queue_event.call_args_list],
			["server_failed", "server_terminated"],
		)

	def _compute(self, **changes) -> dict:
		return {
			"sleep_after_idle_seconds": 0,
			"deep_sleep_after_idle_seconds": 0,
			"coma_after_idle_seconds": 0,
			"is_burstable": False,
			"baseline_cpu_millicores": 0,
			"sliding_window_minutes": 0,
			**changes,
		}

	def _set_compute_settings(self, server, remote_compute: dict, **settings):
		with (
			patch("central.integrations.servers.get_remote_server", return_value={"compute": remote_compute}),
			patch("central.integrations.servers.get_client") as get_client,
		):
			server.set_compute_settings({**self._compute(), **settings})
		return get_client.return_value.set_compute_settings

	def test_an_operator_makes_a_server_sleepy(self):
		server = self._server("vm-sleepy", "Running")

		frappe.set_user(self.owner)
		with self.assertRaises(frappe.PermissionError):
			self._set_compute_settings(server, self._compute(), sleep_after_idle_seconds=3600)
		frappe.set_user("Administrator")
		client_call = self._set_compute_settings(server, self._compute(), sleep_after_idle_seconds=3600)

		client_call.assert_called_once_with(server.atlas_vm_id, {"sleep_after_idle_seconds": 3600})
		self.assertTrue(
			frappe.db.exists(
				"Comment", {"reference_name": server.name, "content": ("like", "%compute settings%")}
			)
		)

	def test_a_negative_compute_setting_is_refused(self):
		server = self._server("vm-negative", "Running")

		with self.assertRaises(frappe.ValidationError):
			self._set_compute_settings(server, self._compute(), sleep_after_idle_seconds=-5)

	def test_unchanged_compute_settings_reach_no_region(self):
		server = self._server("vm-unchanged", "Running")

		client_call = self._set_compute_settings(
			server, self._compute(sleep_after_idle_seconds=600), sleep_after_idle_seconds=600
		)

		client_call.assert_not_called()

	def test_an_incomplete_compute_answer_fails_loudly(self):
		from central.errors import AtlasConnectionError
		from central.integrations.servers import get_compute_settings

		server = self._server("vm-partial", "Running")
		with patch(
			"central.integrations.servers.get_remote_server",
			return_value={"compute": {"sleep_after_idle_seconds": 0}},
		):
			with self.assertRaises(AtlasConnectionError):
				get_compute_settings(server)

	def test_an_operator_queues_the_plan_burst_only_where_it_is_missing(self):
		server = self._burst_plan_server("vm-burst-queue")

		with (
			patch(
				"central.integrations.servers.get_remote_server", return_value={"compute": self._compute()}
			),
			patch("frappe.enqueue_doc") as enqueue_doc,
		):
			frappe.set_user(self.owner)
			with self.assertRaises(frappe.PermissionError):
				server.apply_plan_cpu_burst()
			frappe.set_user("Administrator")
			server.apply_plan_cpu_burst()

		self.assertEqual(enqueue_doc.call_args.args[2], "run_plan_cpu_burst")

		with patch(
			"central.integrations.servers.get_remote_server",
			return_value={"compute": self._compute(is_burstable=True)},
		):
			with self.assertRaises(frappe.ValidationError):
				server.apply_plan_cpu_burst()

		frappe.db.set_value("Plan", server.plan, "burst_vcpus", 0)
		with self.assertRaises(frappe.ValidationError):
			server.apply_plan_cpu_burst()

	def test_the_plan_burst_resizes_the_server_to_its_own_shape_and_plan(self):
		from central.errors import AtlasRejected

		server = self._burst_plan_server("vm-burst-run")

		with patch("central.integrations.servers.resize_server") as resize_server:
			server.run_plan_cpu_burst()
		resize_server.assert_called_once_with(
			server, {"vcpus": 0.5, "memory_megabytes": 2048, "disk_gigabytes": 25}, server.plan
		)

		with patch("central.integrations.servers.resize_server", side_effect=AtlasRejected("refused")):
			server.run_plan_cpu_burst()
		self.assertTrue(
			frappe.db.exists(
				"Comment", {"reference_name": server.name, "content": ("like", "%burst failed%")}
			)
		)

	def _burst_plan_server(self, resource_id: str):
		plan = make_plan("vm-burst-test")
		frappe.db.set_value("Plan", plan, {"burst_vcpus": 1, "burst_window_minutes": 15})
		server = self._server(resource_id, "Running")
		server.db_set(
			{
				"plan": plan,
				"vcpus": 0.5,
				"memory_megabytes": 2048,
				"disk_gigabytes": 25,
				"atlas_vm_id": resource_id,
			}
		)
		return server

	def _server(self, resource_id: str, status: str):
		return frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": resource_id,
				"team": self.team.name,
				"region": self.cluster,
				"status": status,
			}
		).insert()


class TestVirtualMachineSubscriptionSync(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.owner = ensure_user("server.sub.owner@example.test")
		self.team = (
			frappe.get_doc(
				{
					"doctype": "Team",
					"team_name": "VM Sub Team",
					"owner_user": self.owner,
					"members": [{"user": self.owner, "role": "Owner", "status": "Active"}],
				}
			)
			.insert()
			.name
		)
		self.cluster = "blr-server-sub"
		ensure_atlas_instance(self.cluster)
		self.plan_a = make_plan("plan-server-sub-a")
		self.plan_b = make_plan("plan-server-sub-b")
		self._assets = []

	def tearDown(self):
		for resource_id in self._assets:
			for change in frappe.get_all(
				"Subscription Change",
				filters={
					"subscription": [
						"in",
						frappe.get_all(
							"Subscription",
							filters={"team": self.team, "server_id": resource_id},
							pluck="name",
						),
					]
				},
				pluck="name",
			):
				frappe.delete_doc("Subscription Change", change, force=True)
			for sub in frappe.get_all(
				"Subscription", filters={"team": self.team, "server_id": resource_id}, pluck="name"
			):
				frappe.delete_doc("Subscription", sub, force=True)
			frappe.delete_doc("Virtual Machine", resource_id, force=True)

	def _make_server(self, resource_id, status="Pending", plan=None):
		self._assets.append(resource_id)
		return frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": resource_id,
				"team": self.team,
				"region": self.cluster,
				"status": status,
				"plan": plan or self.plan_a,
			}
		).insert()

	def _subscription_for(self, resource_id):
		return frappe.db.get_value("Subscription", {"team": self.team, "server_id": resource_id}, "name")

	def test_running_status_creates_subscription_when_missing(self):
		server = self._make_server("vm-sub-create", status="Pending")
		server.status = "Running"
		server.save()

		sub_name = self._subscription_for(server.name)
		self.assertTrue(sub_name)
		self.assertEqual(frappe.db.get_value("Subscription", sub_name, "enabled"), 1)
		self.assertEqual(frappe.db.get_value("Subscription", sub_name, "plan"), self.plan_a)

	def test_running_status_enables_existing_disabled_subscription(self):
		server = self._make_server("vm-sub-enable", status="Running")
		sub_name = self._subscription_for(server.name)
		frappe.db.set_value("Subscription", sub_name, "enabled", 0)

		# Cycle status away and back to Running to re-trigger the sync.
		server.reload()
		server.status = "Stopped"
		server.save()
		server.status = "Running"
		server.save()

		self.assertEqual(frappe.db.get_value("Subscription", sub_name, "enabled"), 1)

	def test_terminated_status_disables_active_subscription(self):
		server = self._make_server("vm-sub-terminate", status="Running")
		sub_name = self._subscription_for(server.name)

		server.status = "Terminated"
		server.save()

		self.assertEqual(frappe.db.get_value("Subscription", sub_name, "enabled"), 0)

	def test_plan_change_while_running_updates_subscription_plan(self):
		server = self._make_server("vm-sub-plan", status="Running", plan=self.plan_a)
		sub_name = self._subscription_for(server.name)

		server.plan = self.plan_b
		server.save()

		self.assertEqual(frappe.db.get_value("Subscription", sub_name, "plan"), self.plan_b)
		changes = frappe.get_all(
			"Subscription Change",
			filters={"subscription": sub_name, "change_type": "Plan Changed"},
			fields=["old_value", "new_value"],
		)
		self.assertEqual(len(changes), 1)
		self.assertEqual(changes[0].old_value, self.plan_a)
		self.assertEqual(changes[0].new_value, self.plan_b)
