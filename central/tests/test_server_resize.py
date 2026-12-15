from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import frappe
from frappe.tests import UnitTestCase

from central.errors import AtlasConnectionError, AtlasRejected, AtlasResourceGone
from central.integrations.atlas import OFFLOAD_OFF_SETTINGS
from central.integrations.servers import (
	BURST_OFF_SETTINGS,
	TRIAL_END_SETTINGS,
	convert_trial_server,
	resize_server,
)

SHAPE = {"vcpus": 2, "memory_megabytes": 4096, "disk_gigabytes": 50}


class TestServerResize(UnitTestCase):
	def setUp(self):
		self.server = SimpleNamespace(atlas_vm_id="vm-00001", plan="paid-plan")
		self.is_idle_sleep_plan = self.enterContext(
			patch("central.billing.catalog.trials.is_idle_sleep_plan", return_value=False)
		)
		self.client = MagicMock()
		self.enterContext(patch("central.integrations.servers.get_client", return_value=self.client))
		self.observe = self.enterContext(patch("central.integrations.servers.observe_server"))
		self.enterContext(patch("central.integrations.servers.time.sleep"))

	def remote(
		self,
		state: str,
		cpu_millicores: int = 1000,
		memory_mib: int = 2048,
		disk_mib: int = 25600,
		sleep_after_idle_seconds: int = 0,
		deep_sleep_after_idle_seconds: int = 0,
		desired_state: str | None = None,
		is_burstable: bool = False,
		sleep_state: str | None = None,
	):
		return {
			"current_state": state,
			"desired_state": desired_state or ("stopped" if state == "stopped" else "running"),
			"sleep_state": sleep_state,
			"compute": {
				"cpu_millicores": cpu_millicores,
				"memory_mib": memory_mib,
				"sleep_after_idle_seconds": sleep_after_idle_seconds,
				"deep_sleep_after_idle_seconds": deep_sleep_after_idle_seconds,
				"is_burstable": is_burstable,
			},
			"disk": {"size_mib": disk_mib},
		}

	def test_compute_change_stops_resizes_and_starts(self):
		"""A CPU or memory change stops the VM, resizes CPU, memory and disk in one call, then
		starts it again."""
		self.client.get_vm.side_effect = [
			self.remote("running"),
			self.remote("running"),
			self.remote("stopped"),
			self.remote("stopped"),
			self.remote("running"),
		]

		resize_server(self.server, SHAPE)

		self.assertEqual(
			self.client.vm_action.call_args_list, [call("vm-00001", "stop"), call("vm-00001", "start")]
		)
		self.client.resize.assert_called_once_with("vm-00001", 2000, 4096, 51200)
		self.client.update_disk.assert_not_called()
		self.observe.assert_called_once_with(self.server, None)

	def test_a_sleeping_server_wakes_before_it_stops_for_a_resize(self):
		"""Atlas refuses to stop a sleeping VM, so a compute change starts it first."""
		self.client.get_vm.side_effect = [
			self.remote("paused"),
			self.remote("paused"),
			self.remote("running"),
			self.remote("running"),
			self.remote("stopped"),
			self.remote("stopped"),
			self.remote("running"),
		]

		resize_server(self.server, SHAPE)

		self.assertEqual(
			self.client.vm_action.call_args_list,
			[call("vm-00001", "start"), call("vm-00001", "stop"), call("vm-00001", "start")],
		)

	def test_disk_only_grow_is_online_and_keeps_the_server_up(self):
		"""Disk grows through the online disk API, so the server is neither stopped nor resized."""
		self.client.get_vm.return_value = self.remote("running", 2000, 4096)

		resize_server(self.server, SHAPE)

		self.client.vm_action.assert_not_called()
		self.client.resize.assert_not_called()
		self.client.update_disk.assert_called_once_with("vm-00001", 51200)

	def test_a_resize_keeps_idle_sleep(self):
		"""Atlas keeps every sleep field a resize omits, so the owner's choice stays."""
		self.client.get_vm.return_value = self.remote("running", 2000, 4096, sleep_after_idle_seconds=1800)

		resize_server(self.server, SHAPE)

		self.client.set_compute_settings.assert_not_called()
		self.client.update_disk.assert_called_once_with("vm-00001", 51200)

	def test_a_server_leaving_a_plan_that_sleeps_when_idle_stops_sleeping_and_bursting(self):
		self.is_idle_sleep_plan.return_value = True
		for trial_settings in ({"sleep_after_idle_seconds": 600}, {"is_burstable": True}):
			with self.subTest(**trial_settings):
				self.client.reset_mock()
				self.client.get_vm.return_value = self.remote("running", 2000, 4096, **trial_settings)

				resize_server(self.server, SHAPE)

				self.client.set_compute_settings.assert_called_once_with("vm-00001", TRIAL_END_SETTINGS)

	def test_a_trial_server_in_coma_is_stopped_before_its_resize(self):
		"""A sleeping VM reports stopped. Central sends a real stop and waits until the VM is no
		longer asleep, so the resize never lands while a coma VM wakes."""
		self.is_idle_sleep_plan.return_value = True
		asleep = {"desired_state": "running", "sleep_state": "coma"}
		self.client.get_vm.side_effect = [
			self.remote(
				"stopped", sleep_after_idle_seconds=600, deep_sleep_after_idle_seconds=3600, **asleep
			),
			self.remote("stopped", **asleep),
			self.remote("stopped", **asleep),
			self.remote("stopped"),
			self.remote("stopped"),
			self.remote("running"),
		]

		resize_server(self.server, SHAPE)

		self.assertEqual(
			[entry[0] for entry in self.client.method_calls if entry[0] != "get_vm"],
			["set_compute_settings", "vm_action", "resize", "vm_action"],
		)
		self.client.set_compute_settings.assert_called_once_with("vm-00001", TRIAL_END_SETTINGS)
		self.assertEqual(
			self.client.vm_action.call_args_list, [call("vm-00001", "stop"), call("vm-00001", "start")]
		)

	def test_a_server_moving_to_a_burst_plan_gets_the_burst_on_atlas(self):
		"""The VM grows to the burst, and the plan's own vCPU becomes its baseline."""
		burst = {"is_burstable": True, "baseline_cpu_millicores": 500, "sliding_window_minutes": 15}
		plan = MagicMock(server_cpu_millicores=1000, **{"get_cpu_burst.return_value": burst})
		self.enterContext(patch("central.integrations.servers.frappe.get_cached_doc", return_value=plan))
		self.client.get_vm.side_effect = [
			self.remote("stopped", 500, 1024),
			self.remote("stopped", 500, 1024),
			self.remote("running", 1000, 1024),
		]

		resize_server(
			self.server, {"vcpus": 0.5, "memory_megabytes": 1024, "disk_gigabytes": 25}, "burst-plan"
		)

		self.client.resize.assert_called_once_with("vm-00001", 1000, 1024, 25600)
		self.client.set_compute_settings.assert_called_once_with("vm-00001", burst)
		self.observe.assert_called_once_with(self.server, "burst-plan")

	def test_a_burst_plan_resize_sets_the_burst_after_a_move_to_another_host(self):
		"""Atlas refuses a burst change while it moves the VM, so the server starts first. A
		refused burst then leaves it running."""
		burst = {"is_burstable": True, "baseline_cpu_millicores": 500, "sliding_window_minutes": 15}
		plan = MagicMock(server_cpu_millicores=1000, **{"get_cpu_burst.return_value": burst})
		self.enterContext(patch("central.integrations.servers.frappe.get_cached_doc", return_value=plan))
		self.client.get_vm.side_effect = [
			self.remote("stopped", 500, 1024),
			self.remote("stopped", 500, 1024),
			self.remote("migrating", 500, 1024),
			self.remote("stopped", 1000, 2048),
			self.remote("running", 1000, 2048),
		]
		self.client.set_compute_settings.side_effect = AtlasRejected("locked by an internal operation")

		with self.assertRaises(AtlasRejected):
			resize_server(
				self.server, {"vcpus": 0.5, "memory_megabytes": 2048, "disk_gigabytes": 25}, "burst-plan"
			)

		self.assertEqual(
			[
				entry[0]
				for entry in self.client.method_calls
				if entry[0] in ("vm_action", "set_compute_settings")
			],
			["vm_action", "set_compute_settings"],
		)
		self.client.vm_action.assert_called_once_with("vm-00001", "start")

	def test_a_server_leaving_a_burst_plan_stops_bursting(self):
		self.client.get_vm.side_effect = [
			self.remote("stopped", 1000, 1024, is_burstable=True),
			self.remote("stopped", 1000, 1024),
			self.remote("running"),
		]

		resize_server(self.server, SHAPE)

		self.client.resize.assert_called_once_with("vm-00001", 2000, 4096, 51200)
		self.client.set_compute_settings.assert_called_once_with("vm-00001", BURST_OFF_SETTINGS)

	def test_a_converted_trial_server_stops_sleeping_and_gets_its_paid_plan_burst(self):
		burst = {"is_burstable": True, "baseline_cpu_millicores": 500, "sliding_window_minutes": 15}
		self.enterContext(patch("central.integrations.servers.frappe.get_doc", return_value=self.server))
		for plan_burst, settings in (({}, TRIAL_END_SETTINGS), (burst, {**TRIAL_END_SETTINGS, **burst})):
			with self.subTest(burst=plan_burst):
				plan = MagicMock(**{"get_cpu_burst.return_value": plan_burst})
				self.client.set_compute_settings.reset_mock()
				with patch("central.integrations.servers.frappe.get_cached_doc", return_value=plan):
					convert_trial_server("server-1", start=False)

				self.client.set_compute_settings.assert_called_once_with("vm-00001", settings)
				plan.get_cpu_burst.assert_called_once_with()

		self.client.vm_action.assert_not_called()

	def test_a_sleeping_server_wakes_before_its_disk_grows(self):
		"""A sleeping VM reports stopped while Atlas still wants it running."""
		self.client.get_vm.side_effect = [
			self.remote("stopped", 2000, 4096, sleep_after_idle_seconds=1800, desired_state="running"),
			self.remote("stopped", 2000, 4096, desired_state="running"),
			self.remote("running", 2000, 4096),
			self.remote("running", 2000, 4096),
		]

		resize_server(self.server, SHAPE)

		self.client.vm_action.assert_called_once_with("vm-00001", "start")
		self.client.update_disk.assert_called_once_with("vm-00001", 51200)

	def test_deep_sleep_stays_within_the_offload_limit(self):
		self.client.get_vm.return_value = self.remote(
			"running", 2000, 4096, deep_sleep_after_idle_seconds=3600
		)

		resize_server(self.server, SHAPE)

		self.client.set_compute_settings.assert_not_called()

	def test_a_grow_past_the_offload_limit_turns_deep_sleep_off_first(self):
		"""Atlas refuses a size past the offload limit while deep sleep is set. Idle sleep stays."""
		self.client.get_vm.return_value = self.remote(
			"running", 2000, 4096, sleep_after_idle_seconds=1800, deep_sleep_after_idle_seconds=3600
		)

		resize_server(self.server, {**SHAPE, "disk_gigabytes": 100})

		self.assertEqual(
			[
				entry[0]
				for entry in self.client.method_calls
				if entry[0] in ("set_compute_settings", "update_disk")
			],
			["set_compute_settings", "update_disk"],
		)
		self.client.set_compute_settings.assert_called_once_with("vm-00001", OFFLOAD_OFF_SETTINGS)

	def test_stopped_server_is_resized_then_started(self):
		self.client.get_vm.side_effect = [
			self.remote("stopped"),
			self.remote("stopped"),
			self.remote("stopped"),
			self.remote("running"),
		]

		resize_server(self.server, SHAPE)

		self.client.vm_action.assert_called_once_with("vm-00001", "start")
		self.client.resize.assert_called_once_with("vm-00001", 2000, 4096, 51200)

	def test_a_migrating_server_is_not_told_to_change_power(self):
		"""Atlas may move the VM to another host during a resize. Central waits it out and
		never sends a power action while it is migrating."""
		self.client.get_vm.side_effect = [
			self.remote("running"),
			self.remote("running"),
			self.remote("stopped"),
			self.remote("migrating"),
			self.remote("stopped"),
			self.remote("running"),
		]

		resize_server(self.server, SHAPE)

		self.assertEqual(
			self.client.vm_action.call_args_list, [call("vm-00001", "stop"), call("vm-00001", "start")]
		)
		self.client.resize.assert_called_once_with("vm-00001", 2000, 4096, 51200)

	def test_a_fractional_vcpu_is_sent_as_whole_millicores(self):
		"""Atlas accepts only integer millicores, and 1/8 vCPU is 125."""
		self.client.get_vm.side_effect = [
			self.remote("stopped"),
			self.remote("stopped"),
			self.remote("running"),
		]

		resize_server(self.server, {"vcpus": 0.125, "memory_megabytes": 512, "disk_gigabytes": 10})

		self.client.resize.assert_called_once_with("vm-00001", 125, 512, 10240)
		self.assertIsInstance(self.client.resize.call_args.args[1], int)

	def test_a_refused_resize_starts_a_running_server_again(self):
		"""Atlas keeps the old shape when no host has room, so the server must not stay stopped."""
		self.client.get_vm.side_effect = [
			self.remote("running"),
			self.remote("running"),
			self.remote("stopped"),
			self.remote("stopped"),
			self.remote("running"),
		]
		self.client.resize.side_effect = AtlasRejected("No host has capacity.", "out_of_capacity")

		with self.assertRaises(AtlasRejected):
			resize_server(self.server, SHAPE)

		self.assertEqual(
			self.client.vm_action.call_args_list, [call("vm-00001", "stop"), call("vm-00001", "start")]
		)
		self.observe.assert_not_called()

	def test_a_refused_resize_leaves_a_stopped_server_stopped(self):
		self.client.get_vm.side_effect = [self.remote("stopped"), self.remote("stopped")]
		self.client.resize.side_effect = AtlasRejected("No host has capacity.", "out_of_capacity")

		with self.assertRaises(AtlasRejected):
			resize_server(self.server, SHAPE)

		self.client.vm_action.assert_not_called()

	def test_server_that_never_stops_times_out(self):
		self.client.get_vm.return_value = self.remote("running")

		with (
			patch("central.integrations.servers.time.monotonic", side_effect=[0, 1000]),
			self.assertRaises(AtlasConnectionError),
		):
			resize_server(self.server, SHAPE)

		self.client.resize.assert_not_called()
		self.client.update_disk.assert_not_called()

	def test_a_refused_read_is_tried_again(self):
		"""Atlas refuses about 1 read in 200. One refusal must not end the resize."""
		refused = AtlasConnectionError("Atlas rejected Central authentication.")
		self.client.get_vm.side_effect = [
			self.remote("running"),
			refused,
			self.remote("running"),
			self.remote("stopped"),
			refused,
			refused,
			self.remote("stopped"),
			self.remote("running"),
		]

		resize_server(self.server, SHAPE)

		self.client.resize.assert_called_once_with("vm-00001", 2000, 4096, 51200)
		self.assertEqual(
			self.client.vm_action.call_args_list, [call("vm-00001", "stop"), call("vm-00001", "start")]
		)

	def test_reads_refused_past_the_retries_end_the_wait(self):
		self.client.get_vm.side_effect = [
			self.remote("running"),
			*[AtlasConnectionError("Atlas rejected Central authentication.")] * 4,
		]

		with self.assertRaises(AtlasConnectionError):
			resize_server(self.server, SHAPE)

		self.assertEqual(self.client.get_vm.call_count, 5)
		self.client.vm_action.assert_not_called()

	def test_a_server_that_is_gone_ends_the_wait_at_once(self):
		self.client.get_vm.side_effect = [self.remote("running"), AtlasResourceGone("Gone.")]

		with self.assertRaises(AtlasResourceGone):
			resize_server(self.server, SHAPE)

		self.assertEqual(self.client.get_vm.call_count, 2)

	def test_rescue_compute_resize_fails_before_power_changes(self):
		for selected, active in ((True, False), (True, True), (False, True)):
			with self.subTest(selected=selected, active=active):
				self.client.get_vm.return_value = {
					**self.remote("running"),
					"is_rescue_mode_enabled": selected,
					"is_in_rescue_mode": active,
				}
				with self.assertRaises(AtlasRejected):
					resize_server(self.server, SHAPE)
		self.client.vm_action.assert_not_called()
		self.client.resize.assert_not_called()
		self.client.update_disk.assert_not_called()

	def test_rescue_disk_growth_rejects_idle_change_before_growing(self):
		self.client.get_vm.return_value = {
			**self.remote("running", sleep_after_idle_seconds=60),
			"is_in_rescue_mode": True,
		}
		with self.assertRaises(AtlasRejected):
			resize_server(self.server, {"vcpus": 1, "memory_megabytes": 2048, "disk_gigabytes": 50})
		self.client.update_disk.assert_not_called()
		self.client.vm_action.assert_not_called()

	def test_rescue_disk_growth_without_idle_change_stays_supported(self):
		self.client.get_vm.return_value = {**self.remote("running"), "is_in_rescue_mode": True}
		resize_server(self.server, {"vcpus": 1, "memory_megabytes": 2048, "disk_gigabytes": 50})
		self.client.update_disk.assert_called_once_with("vm-00001", 51200)
		self.client.set_compute_settings.assert_not_called()
		self.client.vm_action.assert_not_called()


class TestConsoleResize(UnitTestCase):
	def test_resize_is_gated_and_handed_to_billing(self):
		from central.api.servers import resize_server

		begin = self.enterContext(
			patch(
				"central.billing.catalog.subscriptions.begin_resize",
				return_value={"queued": True, "resized": True},
			)
		)
		self.enterContext(patch("central.utils.guards.resolve_team", return_value="TEAM-1"))
		self.enterContext(patch("central.utils.guards.can", return_value=True))
		self.enterContext(patch("central.utils.guards.frappe.session", user="user@example.com"))

		machine = MagicMock()
		machine.name = "server-1"
		self.enterContext(patch("central.api.servers.get_team_server", return_value=machine))
		self.enterContext(patch("central.api.servers.frappe.db.get_value", return_value="SUB-1"))

		result = resize_server(team="TEAM-1", resource_id="server-1", plan="plan-2vcpu", disk_gigabytes="20")

		self.assertEqual(result["queued"], True)
		machine.require_live.assert_called_once_with()
		begin.assert_called_once_with(
			"SUB-1", plan="plan-2vcpu", includes=None, sub_category=None, disk_gigabytes=20
		)

	def test_resize_without_the_capability_is_refused(self):
		from central.api.servers import resize_server

		self.enterContext(patch("central.utils.guards.resolve_team", return_value="TEAM-1"))
		self.enterContext(patch("central.utils.guards.can", return_value=False))
		self.enterContext(patch("central.utils.guards.frappe.session", user="user@example.com"))

		with self.assertRaises(frappe.PermissionError):
			resize_server(team="TEAM-1", resource_id="server-1", plan="plan-2vcpu", disk_gigabytes=20)


class TestResizeSteps(UnitTestCase):
	def test_a_state_report_runs_a_pending_resize_again(self):
		"""A host move ends with a report. The resize must start the server then, not at the next sweep."""
		server = frappe.get_doc({"doctype": "Virtual Machine"})
		pending = MagicMock(action="resize")
		with patch.object(type(server), "get_pending_action", return_value=pending):
			server.settle_pending_action("Stopped")

		pending.enqueue.assert_called_once_with()
		pending.record_observed_status.assert_not_called()

	def test_a_later_run_frees_the_row_locks_before_it_calls_atlas(self):
		"""A state report saves the same server row. It must not wait for the power waits."""
		from central.integrations import resource_actions

		action = MagicMock(status="Uncertain")
		steps = MagicMock()
		with (
			patch.object(resource_actions, "get_allowed_server", return_value=MagicMock()),
			patch.object(resource_actions, "_needs_resize", return_value=True),
			patch.object(resource_actions, "_matches_shape", return_value=True),
			patch.object(resource_actions.frappe.db, "commit", steps.commit),
			patch.object(resource_actions.servers, "observe_server", steps.observe_server),
			patch.object(resource_actions.servers, "resize_server", steps.resize_server),
			patch("central.billing.catalog.subscriptions.apply_resize_billing"),
		):
			resource_actions.process_resize(action)

		self.assertEqual(
			[name for name, *_ in steps.mock_calls][:4],
			["commit", "observe_server", "commit", "resize_server"],
		)
		action.set_status.assert_called_with("Succeeded")

	def test_a_paid_resize_calls_atlas_only_while_its_server_is_not_done(self):
		"""A rerun starts a server an earlier run resized. A same-shape plan change and a resize
		that only waits for billing leave the server as it is."""
		from central.integrations import resource_actions

		cases = (
			("rerun of a resized, stopped server", "Uncertain", False, "Stopped", True),
			("rerun of a resized, running server", "Uncertain", False, "Running", False),
			("same-shape plan change on a stopped server", "Queued", True, "Stopped", False),
			("rerun after a billing failure", "Sent", False, "Stopped", False),
		)
		for case, action_status, keeps_shape, server_status, expects_resize in cases:
			action = MagicMock(status=action_status)
			configuration = action.get_resize_configuration.return_value
			configuration.subscription = "SUB-1"
			configuration.shape.model_dump.return_value = SHAPE
			configuration.from_shape = configuration.shape if keeps_shape else MagicMock()
			with (
				self.subTest(case),
				patch.object(
					resource_actions,
					"get_allowed_server",
					return_value=MagicMock(status=server_status, get=SHAPE.get),
				),
				patch.object(resource_actions.frappe.db, "commit"),
				patch.object(resource_actions.servers, "observe_server"),
				patch.object(resource_actions.servers, "resize_server") as resize,
				patch("central.billing.catalog.subscriptions.apply_resize_billing"),
			):
				resource_actions.process_resize(action)

				self.assertEqual(resize.called, expects_resize)

	def test_a_resize_of_a_server_atlas_no_longer_has_fails(self):
		"""Recovery must not run a resize again for a server that is gone."""
		from central.integrations import resource_actions

		action = MagicMock(status="Uncertain")
		gone = AtlasResourceGone("gone")
		with (
			patch.object(
				resource_actions,
				"get_allowed_server",
				return_value=MagicMock(status="Terminated"),
			),
			patch.object(resource_actions.frappe.db, "commit"),
			patch.object(resource_actions.servers, "observe_server"),
			patch.object(resource_actions.servers, "resize_server", side_effect=gone),
		):
			resource_actions.process_resize(action)

		action.fail.assert_called_once_with(gone, "Atlas resize was rejected")
		action.set_status.assert_not_called()


class TestResizeJobTimeout(UnitTestCase):
	def test_a_resize_job_and_its_lock_outlive_a_stop_and_a_start(self):
		"""A worker killed mid-resize would leave the lock free for a second worker."""
		from central.integrations.resource_actions import process_request
		from central.integrations.servers import POWER_WAIT_SECONDS

		with patch("frappe.enqueue") as enqueue:
			frappe.get_doc({"doctype": "Resource Action", "action": "resize"}).enqueue()
		job_timeout = enqueue.call_args.kwargs["timeout"]

		with (
			patch("central.integrations.resource_actions.frappe.db.get_value", return_value="resize"),
			patch("central.integrations.resource_actions.frappe.cache.lock") as lock,
			patch("central.integrations.resource_actions._process_locked"),
		):
			process_request("resize-action")

		self.assertGreater(job_timeout, 2 * POWER_WAIT_SECONDS)
		self.assertEqual(lock.call_args.kwargs["timeout"], job_timeout)


class TestTrialUpgradeBucket(UnitTestCase):
	def succeed(self, from_plan: str, plan: str, bundles_storage: bool = True):
		action = frappe.get_doc(
			{
				"doctype": "Resource Action",
				"action": "resize",
				"status": "Sent",
				"server": "server-1",
				"request_payload": {"plan": plan, "from_plan": from_plan, "shape": SHAPE},
			}
		)
		resource_action = "central.infrastructure.doctype.resource_action.resource_action"
		with (
			patch(f"{resource_action}.is_trial_plan", side_effect=lambda name: name == "trial"),
			patch(
				"central.integrations.pilot.plan_includes_storage",
				return_value=bundles_storage,
			),
			patch(f"{resource_action}.frappe.enqueue") as enqueue,
		):
			action.handle_success()

		return enqueue

	def test_a_move_off_a_trial_plan_attaches_the_bucket(self):
		enqueue = self.succeed("trial", "paid")

		enqueue.assert_called_once_with(
			"central.integrations.pilot.attach_bundled_bucket",
			server="server-1",
			queue="long",
			enqueue_after_commit=True,
			job_id="bundled-bucket:server-1",
			deduplicate=True,
		)

	def test_a_move_between_paid_plans_attaches_nothing(self):
		self.succeed("paid", "bigger").assert_not_called()

	def test_a_trial_upgrade_without_storage_attaches_nothing(self):
		self.succeed("trial", "compute-only", bundles_storage=False).assert_not_called()
