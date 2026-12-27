from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase

from central.billing.catalog.subscriptions import pause_billing, reopen_paused_billing
from central.billing.tests.utils import DEFAULT_INCLUDES, make_plan, seed_running_resource
from central.infrastructure.doctype.virtual_machine import backup_key
from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine
from central.integrations.object_storage import ObjectStorageNotFound, ObjectStorageRequestUncertain
from central.patches.v0_0.replace_paused_backup_keys import execute as mark_paused_servers
from central.patches.v0_0.replace_withheld_backup_keys import execute as mark_withheld_servers
from central.tests.utils import ensure_atlas_instance, ensure_server

REGION = "test-backup-key"
NEW_KEY = {"access_key": "GK-new", "secret_access_key": "new-secret"}


class TestBackupKey(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)
		self.enterContext(patch.object(VirtualMachine, "sync_subscription_on_status_change"))
		self.enqueue = self.enterContext(patch.object(backup_key, "enqueue_settle"))

		self.team = frappe.get_doc(
			{"doctype": "Team", "team_name": "Backup Key", "owner_user": "Administrator"}
		).insert()
		ensure_atlas_instance(REGION)
		if not frappe.db.exists("Service Detail", {"region": REGION, "service": "storage"}):
			frappe.get_doc(
				{
					"doctype": "Service Detail",
					"region": REGION,
					"service": "storage",
					"status": "Available",
					"service_endpoint": "https://s3.example.test",
				}
			).insert()
		self.server = self.add_server()

		self.cargo = Mock()
		self.cargo.get_access_key.return_value = "GK-old"
		self.cargo.rotate_credentials.return_value = {"credentials": NEW_KEY}
		client = self.enterContext(patch.object(backup_key, "ObjectStorageClient"))
		client.from_region.return_value = self.cargo
		self.read_pilot = self.enterContext(patch("central.integrations.pilot.read_pilot"))
		self.read_pilot.return_value = {"s3": {"bucket": self.bucket}}
		self.write_pilot = self.enterContext(patch("central.integrations.pilot.write_pilot"))
		self.enterContext(patch("central.billing.catalog.subscriptions.enforce_headroom"))

	def add_server(self, status: str = "Running") -> str:
		name = f"backup-key-{frappe.generate_hash(length=8)}"
		return ensure_server(name, self.team.name, REGION, status=status)

	@property
	def bucket(self) -> str:
		return f"{self.team.tenant_id}-{REGION}-{self.server}"

	def state(self, server: str | None = None) -> str:
		return frappe.db.get_value("Virtual Machine", server or self.server, "backup_key_state") or ""

	def error(self) -> str | None:
		return frappe.db.get_value("Virtual Machine", self.server, "backup_key_error")

	def suspend(self) -> None:
		with (
			patch("central.resource_actions.submit_command"),
			patch("central.services.ai.set_team_suspended"),
			patch("central.notification.engine.dispatch"),
		):
			self.team.suspend("Abuse")

	def terminate(self) -> None:
		frappe.get_doc("Virtual Machine", self.server).record_terminated()

	def test_a_terminated_server_loses_its_key_and_keeps_its_bucket(self):
		self.terminate()

		self.enqueue.assert_called_once_with(self.server)
		self.assertEqual(self.state(), "Replacing")
		self.cargo.rotate_credentials.assert_not_called()

		backup_key.settle_backup_key(self.server)
		backup_key.settle_backup_key(self.server)

		self.cargo.rotate_credentials.assert_called_once_with(self.bucket, "GK-old")
		self.cargo.delete_bucket.assert_not_called()
		self.write_pilot.assert_not_called()
		self.assertEqual(self.state(), "Replaced")

	def test_a_failure_stays_on_the_server_until_a_retry_succeeds(self):
		self.terminate()
		self.cargo.rotate_credentials.side_effect = ObjectStorageRequestUncertain()
		with patch.object(VirtualMachine, "log_error") as log_error:
			backup_key.settle_backup_key(self.server)
			backup_key.settle_backup_key(self.server)

		log_error.assert_called_once()
		self.assertEqual(frappe.db.get_value("Virtual Machine", self.server, "status"), "Terminated")
		self.assertEqual(self.state(), "Replacing")
		self.assertIn("Could not confirm", self.error())

		self.cargo.rotate_credentials.side_effect = None
		backup_key.settle_backup_key(self.server)
		self.assertEqual((self.state(), self.error()), ("Replaced", None))

	def test_a_server_without_a_bucket_has_nothing_to_replace(self):
		self.terminate()
		self.cargo.get_access_key.side_effect = ObjectStorageNotFound()
		backup_key.settle_backup_key(self.server)

		self.cargo.rotate_credentials.assert_not_called()
		self.assertEqual((self.state(), self.error()), ("", None))

	def test_a_suspended_team_loses_the_key_of_each_live_server(self):
		terminated = self.add_server("Terminated")
		frappe.db.set_value("Virtual Machine", terminated, "backup_key_state", "Replaced")
		self.enqueue.reset_mock()
		self.suspend()

		self.enqueue.assert_called_once_with(self.server)
		backup_key.settle_backup_key(self.server)
		self.cargo.rotate_credentials.assert_called_once_with(self.bucket, "GK-old")
		self.write_pilot.assert_not_called()
		self.assertEqual(self.state(), "Replaced")

	def test_a_running_server_gets_a_new_key_after_the_suspension(self):
		self.replace_for_suspension()
		frappe.db.set_value("Virtual Machine", self.server, "status", "Stopped")
		backup_key.settle_backup_key(self.server)
		self.write_pilot.assert_not_called()

		frappe.db.set_value("Virtual Machine", self.server, "status", "Running")
		backup_key.settle_backup_key(self.server)

		keys = {"access_key": "GK-new", "secret_key": "new-secret"}
		self.write_pilot.assert_called_once_with(self.server, "PATCH", "/api/v1/settings", {"s3": keys})
		self.assertEqual(self.state(), "")

	def test_a_paused_server_loses_its_key_until_it_runs_again(self):
		subscription = self.add_subscription()
		with patch("central.billing.catalog.subscriptions._control_subscription_server"):
			pause_billing(subscription)
		self.enqueue.assert_called_once_with(self.server)

		backup_key.settle_backup_key(self.server)
		self.cargo.rotate_credentials.assert_called_once_with(self.bucket, "GK-old")
		self.assertEqual(self.state(), "Replaced")

		# The server still reports Running until its stop lands, and it must not get a key then.
		backup_key.settle_backup_key(self.server)
		self.write_pilot.assert_not_called()

		reopen_paused_billing(subscription)
		backup_key.settle_backup_key(self.server)
		self.write_pilot.assert_called_once()
		self.assertEqual(self.state(), "")

	def test_a_pause_during_the_restore_keeps_its_mark(self):
		subscription = self.add_subscription()
		self.replace_for_suspension()

		def pause(*args):
			with patch("central.billing.catalog.subscriptions._control_subscription_server"):
				pause_billing(subscription)

		self.write_pilot.side_effect = pause
		backup_key.settle_backup_key(self.server)
		self.assertEqual(self.state(), "Replacing")

	def test_the_patch_marks_only_paused_servers(self):
		self.add_subscription()
		mark_paused_servers()
		self.assertEqual(self.state(), "")

		with patch("central.billing.catalog.subscriptions._control_subscription_server"):
			pause_billing(frappe.db.get_value("Subscription", {"server_id": self.server}))
		frappe.db.set_value("Virtual Machine", self.server, "backup_key_state", "")
		mark_paused_servers()
		self.assertEqual(self.state(), "Replacing")

	def add_subscription(self) -> str:
		plan = make_plan(
			"backup-key-plan",
			includes=[*DEFAULT_INCLUDES, {"resource_type": "Storage", "quantity": 20, "unit": "GB"}],
		)
		return seed_running_resource(self.team.name, self.server, REGION, plan)

	def test_a_bucket_the_customer_chose_in_pilot_stays(self):
		self.replace_for_suspension()
		self.read_pilot.return_value = {"s3": {"bucket": "customer-bucket"}}
		backup_key.settle_backup_key(self.server)

		self.cargo.rotate_credentials.assert_not_called()
		self.write_pilot.assert_not_called()
		self.assertEqual(self.state(), "")

	def repair(self, bucket: str, access_key: str) -> None:
		self.read_pilot.return_value = {"s3": {"bucket": bucket, "access_key": access_key}}
		backup_key.BackupKey(frappe.get_doc("Virtual Machine", self.server)).repair()

	def test_a_repair_replaces_only_an_old_key_of_the_servers_own_bucket(self):
		self.repair(self.bucket, "GK-old")
		self.repair("customer-bucket", "GK-dead")
		self.cargo.rotate_credentials.assert_not_called()

		self.repair(self.bucket, "GK-dead")
		self.cargo.rotate_credentials.assert_called_once_with(self.bucket, "GK-old")
		keys = {"access_key": "GK-new", "secret_key": "new-secret"}
		self.write_pilot.assert_called_once_with(self.server, "PATCH", "/api/v1/settings", {"s3": keys})

	def test_a_repair_gives_no_key_to_a_suspended_team(self):
		frappe.db.set_value("Team", self.team.name, "status", "Suspended")
		self.repair(self.bucket, "GK-dead")

		self.cargo.rotate_credentials.assert_not_called()
		self.write_pilot.assert_not_called()

	def test_a_write_that_pilot_refuses_is_tried_again(self):
		self.replace_for_suspension()
		self.write_pilot.side_effect = RuntimeError("Pilot is starting")
		backup_key.settle_backup_key(self.server)
		self.assertEqual((self.state(), self.error()), ("Replaced", "Pilot is starting"))

		self.write_pilot.side_effect = None
		backup_key.settle_backup_key(self.server)
		self.assertEqual((self.state(), self.error()), ("", None))

	def test_a_server_that_ends_during_the_restore_keeps_its_mark(self):
		self.replace_for_suspension()
		self.write_pilot.side_effect = lambda *args: self.terminate()
		backup_key.settle_backup_key(self.server)

		self.assertEqual(self.state(), "Replacing")

	def test_a_live_server_of_an_active_team_keeps_its_key(self):
		backup_key.settle_backup_key(self.server)

		self.cargo.rotate_credentials.assert_not_called()

	def test_the_scheduler_repeats_only_what_can_be_done_now(self):
		def queued() -> set[str]:
			self.enqueue.reset_mock()
			backup_key.settle_pending_backup_keys()
			mine = {self.server, terminated, stopped, done}
			return {call.args[0] for call in self.enqueue.call_args_list} & mine

		terminated, stopped, done = (self.add_server(s) for s in ("Terminated", "Stopped", "Terminated"))
		for server, state in (
			(self.server, "Replaced"),
			(terminated, "Replacing"),
			(stopped, "Replaced"),
			(done, "Replaced"),
		):
			frappe.db.set_value("Virtual Machine", server, "backup_key_state", state)
		self.assertEqual(queued(), {self.server, terminated})

		frappe.db.set_value("Team", self.team.name, "status", "Suspended")
		self.assertEqual(queued(), {terminated})

	def test_the_patch_marks_terminated_servers_and_those_of_suspended_teams(self):
		terminated = self.add_server("Terminated")
		frappe.db.set_value("Virtual Machine", terminated, "backup_key_state", "")
		mark_withheld_servers()
		self.assertEqual((self.state(), self.state(terminated)), ("", "Replacing"))

		frappe.db.set_value("Team", self.team.name, "status", "Suspended")
		mark_withheld_servers()
		self.assertEqual(self.state(), "Replacing")

	def replace_for_suspension(self) -> None:
		"""A server whose key was replaced for a suspension that is over."""
		self.suspend()
		backup_key.settle_backup_key(self.server)
		self.cargo.rotate_credentials.reset_mock()
		frappe.db.set_value("Team", self.team.name, "status", "Active")
