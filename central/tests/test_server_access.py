from unittest.mock import patch

import frappe
from frappe.handler import run_doc_method
from frappe.tests import IntegrationTestCase
from frappe.utils.user import is_website_user

from central.api.activity import server_activity
from central.api.identity import my_teams
from central.api.models.servers import KernelState, TeamSshKey
from central.api.servers import (
	change_kernel,
	get_idle_sleep,
	get_kernel_state,
	get_rescue_state,
	get_usage_alert_limits,
	rename_server,
	resize_server,
	server_overview,
	set_idle_sleep,
	set_in_app_billing,
	set_rescue_mode,
	set_termination_protection,
	set_usage_alert_limits,
)
from central.api.ssh_keys import (
	delete_team_ssh_key,
	list_team_ssh_keys,
	rotate_team_ssh_key,
	set_server_ssh_keys,
)
from central.api.teams import set_in_app_billing as set_team_in_app_billing
from central.billing.api import billing_api
from central.errors import AtlasConnectionError, AtlasRejected
from central.infrastructure.doctype.team_ssh_key.team_ssh_key import TeamSSHKey
from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine
from central.resource_actions import submit_command
from central.tests.test_iam import ensure_user
from central.tests.test_server_overview import make_public_key
from central.tests.utils import assert_matches_model, ensure_atlas_instance

PILOT = "central.integrations.pilot"
USAGE_ALERT_LIMITS = {"cpu_usage_limit": 90, "memory_usage_limit": 90, "disk_space_limit": 95}


class TestServerAccess(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.db.rollback)
		self.enterContext(patch("frappe.db.commit"))
		self.enterContext(patch.object(VirtualMachine, "sync_subscription_on_status_change"))

		self.developer = ensure_user("access.developer@example.test")
		self.viewer = ensure_user("access.viewer@example.test")
		self.billing = ensure_user("access.billing@example.test")
		self.team = self._team(
			"Access A", {self.developer: "Developer", self.viewer: "Viewer", self.billing: "Billing"}
		)
		self.other_team = self._team("Access B", {})
		region = ensure_atlas_instance("test-access")
		self.server = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": "access-" + frappe.generate_hash(length=8),
				"team": self.team,
				"atlas_vm_id": "vm-access",
				"region": region,
				"status": "Running",
			}
		).insert()

		self.first_key = self._key(self.team, "Laptop", self.developer)
		self.second_key = self._key(self.team, "CI", self.developer)
		self.foreign_key = self._key(self.other_team, "Foreign")
		self.ssh_client = self.enterContext(patch("central.integrations.ssh_keys.get_client")).return_value
		self.server_client = self.enterContext(patch("central.integrations.servers.get_client")).return_value

	def _team(self, name: str, roles: dict[str, str]) -> str:
		members = [{"user": user, "role": role, "status": "Active"} for user, role in roles.items()]
		team = frappe.get_doc(
			{"doctype": "Team", "team_name": name, "owner_user": "Administrator", "members": members}
		)

		return team.insert().name

	def _key(self, team: str, title: str, owner: str = "Administrator"):
		frappe.set_user(owner)
		key = frappe.get_doc(
			{"doctype": "Team SSH Key", "team": team, "title": title, "public_key": make_public_key()}
		).insert()
		frappe.set_user("Administrator")

		return key

	def _saved_keys(self) -> list[str]:
		return [row.team_ssh_key for row in frappe.get_doc("Virtual Machine", self.server.name).ssh_keys]

	def test_keys_are_sent_to_the_region_then_saved_in_order(self):
		frappe.set_user(self.developer)
		set_server_ssh_keys(self.team, self.server.name, [self.second_key.name, self.first_key.name])

		self.ssh_client.replace_vm_ssh_keys.assert_called_once_with(
			"vm-access", [self.second_key.public_key, self.first_key.public_key]
		)
		self.assertEqual(self._saved_keys(), [self.second_key.name, self.first_key.name])

	def test_a_viewer_cannot_change_keys(self):
		frappe.set_user(self.viewer)
		with self.assertRaises(frappe.PermissionError):
			set_server_ssh_keys(self.team, self.server.name, [self.first_key.name])

		self.ssh_client.replace_vm_ssh_keys.assert_not_called()

	def test_a_developer_cannot_attach_a_key_another_member_added(self):
		admin_key = self._key(self.team, "Admin laptop")
		frappe.set_user(self.developer)
		with self.assertRaises(frappe.PermissionError):
			set_server_ssh_keys(self.team, self.server.name, [admin_key.name])

		self.ssh_client.replace_vm_ssh_keys.assert_not_called()

	def test_a_developer_cannot_rotate_or_delete_a_key_another_member_added(self):
		admin_key = self._key(self.team, "Admin laptop")
		frappe.set_user(self.developer)
		with self.assertRaises(frappe.PermissionError):
			rotate_team_ssh_key(self.team, admin_key.name, make_public_key())
		with self.assertRaises(frappe.PermissionError):
			delete_team_ssh_key(self.team, admin_key.name)

		rotate_team_ssh_key(self.team, self.first_key.name, make_public_key())

	def test_desk_retry_checks_the_stored_key_not_the_posted_one(self):
		posted = frappe.as_json(self.foreign_key.as_dict() | {"team": self.team, "owner": self.developer})

		frappe.set_user(self.developer)
		# A test has no HTTP request, and the method check reads it.
		with (
			patch("frappe.handler.is_valid_http_method"),
			patch.object(TeamSSHKey, "queue_sync") as queue_sync,
			self.assertRaises(frappe.PermissionError),
		):
			run_doc_method(method="retry_sync", docs=posted)

		queue_sync.assert_not_called()

	def test_the_key_list_says_which_keys_the_caller_can_change(self):
		admin_key = self._key(self.team, "Admin laptop")
		frappe.set_user(self.developer)
		keys = list_team_ssh_keys(self.team)
		for key in keys:
			assert_matches_model(self, key, TeamSshKey)
		can_change = {key["name"]: key["can_change"] for key in keys}

		self.assertEqual(can_change[self.first_key.name], True)
		self.assertEqual(can_change[admin_key.name], False)

	def test_a_key_of_another_team_is_refused(self):
		frappe.set_user(self.developer)
		with self.assertRaises(frappe.PermissionError):
			set_server_ssh_keys(self.team, self.server.name, [self.foreign_key.name])

		self.ssh_client.replace_vm_ssh_keys.assert_not_called()

	def test_a_region_failure_keeps_the_saved_keys(self):
		self.ssh_client.replace_vm_ssh_keys.side_effect = AtlasRejected("refused")
		frappe.set_user(self.developer)
		with self.assertRaises(AtlasConnectionError):
			set_server_ssh_keys(self.team, self.server.name, [self.first_key.name])

		self.assertEqual(self._saved_keys(), [])

	def test_a_terminated_server_keeps_its_keys(self):
		self.server.db_set("status", "Terminated")
		frappe.set_user(self.developer)
		with self.assertRaises(frappe.ValidationError):
			set_server_ssh_keys(self.team, self.server.name, [self.first_key.name])

		self.ssh_client.replace_vm_ssh_keys.assert_not_called()

	def test_protection_records_the_state_the_region_reports(self):
		self.server_client.set_termination_protection.return_value = {"is_termination_protected": True}
		frappe.set_user(self.developer)

		set_termination_protection(self.team, self.server.name, enabled=1)

		self.server_client.set_termination_protection.assert_called_once_with("vm-access", True)
		self.assertTrue(frappe.db.get_value("Virtual Machine", self.server.name, "is_termination_protected"))

	def test_a_billing_member_stops_billing_from_sites(self):
		frappe.set_user(self.billing)

		set_in_app_billing(self.team, self.server.name, enabled=0)

		self.assertFalse(frappe.db.get_value("Virtual Machine", self.server.name, "allow_in_app_billing"))

	def test_a_website_user_can_reach_the_in_app_billing_switch(self):
		frappe.set_user(self.billing)
		self.assertTrue(is_website_user())

		frappe.is_whitelisted(set_in_app_billing)

	def test_the_server_page_shows_whether_sites_may_change_billing(self):
		for is_allowed in (True, False):
			self.server.set_in_app_billing(is_allowed)
			with self.subTest(is_allowed=is_allowed):
				server = server_overview(self.team, self.server.resource_id)["server"]
				self.assertIs(server["allow_in_app_billing"], is_allowed)

	def test_the_team_switch_stops_billing_from_the_sites_of_every_server(self):
		frappe.local.pilot_credential = frappe._dict(team=self.team, server=self.server.name)
		self.addCleanup(setattr, frappe.local, "pilot_credential", None)
		frappe.set_user(self.billing)

		for team, server, is_allowed in ((1, 1, True), (0, 1, False), (1, 0, False), (0, 0, False)):
			with self.subTest(team=team, server=server):
				set_team_in_app_billing(self.team, enabled=team)
				set_in_app_billing(self.team, self.server.name, enabled=server)
				self.assertIs(billing_api.is_in_app_billing_allowed(), is_allowed)

	def test_members_see_the_team_switch(self):
		frappe.set_user(self.developer)
		[team] = [team for team in my_teams() if team["name"] == self.team]
		self.assertIs(team["allow_in_app_billing"], True)

	def test_only_a_team_wide_billing_grant_changes_the_team_switch(self):
		frappe.set_user(self.developer)
		with self.assertRaises(frappe.PermissionError):
			set_team_in_app_billing(self.team, enabled=0)

		# The endpoint's gate passes for a grant on one server, so the Team refuses it itself.
		with (
			patch("central.utils.guards.can_on_any_server", return_value=True),
			self.assertRaises(frappe.PermissionError),
		):
			set_team_in_app_billing(self.team, enabled=0)
		self.assertTrue(frappe.db.get_value("Team", self.team, "allow_in_app_billing"))

	def test_a_member_of_another_team_cannot_change_the_team_switch(self):
		frappe.set_user(self.billing)
		with self.assertRaises(frappe.PermissionError):
			set_team_in_app_billing(self.other_team, enabled=0)

	def test_a_member_without_billing_access_cannot_change_billing_from_sites(self):
		frappe.set_user(self.developer)

		with self.assertRaises(frappe.PermissionError):
			set_in_app_billing(self.team, self.server.name, enabled=0)

		self.assertTrue(frappe.db.get_value("Virtual Machine", self.server.name, "allow_in_app_billing"))

	def test_sites_see_who_manages_billing_and_cannot_reach_it(self):
		self.server.set_in_app_billing(False)
		frappe.local.pilot_credential = frappe._dict(team=self.team, server=self.server.name)
		self.addCleanup(setattr, frappe.local, "pilot_credential", None)

		# The Pilot token check is the endpoint's edge; the credential above stands in for it.
		self.enterContext(patch("central.api.pilot.frappe.get_request_header", return_value="token"))
		self.enterContext(
			patch("central.api.pilot.PilotCredential.verify", return_value=frappe.local.pilot_credential)
		)

		summary = billing_api.get_billing_summary()
		with self.assertRaises(frappe.PermissionError):
			billing_api.get_plan_options()

		self.assertEqual(summary, {"managed_by": "Access A"})

	def test_a_protection_change_shows_in_the_server_activity(self):
		self.server_client.set_termination_protection.return_value = {"is_termination_protected": True}
		frappe.set_user(self.developer)

		# Frappe skips Versions under tests unless a save asks for them.
		with patch.object(frappe, "in_test", False):
			set_termination_protection(self.team, self.server.name, enabled=1)

		events = server_activity(team=self.team, resource_id=self.server.resource_id)["events"]
		self.assertEqual(events[0]["event"], "server.updated")
		self.assertEqual(
			events[0]["details"], [{"label": "Termination protection", "from": "off", "to": "on"}]
		)

	def test_protection_refuses_an_unexpected_region_reply(self):
		self.server_client.set_termination_protection.return_value = {}
		frappe.set_user(self.developer)
		with self.assertRaises(AtlasConnectionError):
			set_termination_protection(self.team, self.server.name, enabled=1)

		self.assertFalse(frappe.db.get_value("Virtual Machine", self.server.name, "is_termination_protected"))

	def test_a_viewer_cannot_change_protection(self):
		frappe.set_user(self.viewer)
		with self.assertRaises(frappe.PermissionError):
			set_termination_protection(self.team, self.server.name, enabled=1)

		self.server_client.set_termination_protection.assert_not_called()

	@patch("frappe.enqueue")
	def test_a_protected_server_is_not_terminated(self, enqueue):
		self.server.db_set("is_termination_protected", 1)
		frappe.set_user(self.developer)
		with self.assertRaises(frappe.ValidationError):
			submit_command("terminate", self.team, self.server.name)

		enqueue.assert_not_called()
		self.assertFalse(frappe.db.exists("Resource Action", {"server": self.server.name}))

	@patch("frappe.enqueue")
	def test_a_terminated_server_refuses_every_action(self, enqueue):
		self.server.db_set("status", "Terminated")
		frappe.set_user(self.developer)
		actions = {
			action: lambda action=action: submit_command(action, self.team, self.server.name)
			for action in ("start", "stop", "restart", "terminate")
		}
		actions["rename"] = lambda: rename_server(self.team, self.server.name, title="Renamed")
		actions["resize"] = lambda: resize_server(self.team, self.server.name, plan="any")

		for name, action in actions.items():
			with self.subTest(name), self.assertRaisesRegex(frappe.ValidationError, "terminated"):
				action()

		enqueue.assert_not_called()
		self.assertFalse(frappe.db.exists("Resource Action", {"server": self.server.name}))

	def test_rescue_selection_does_not_restart_or_write_observed_state(self):
		frappe.set_user(self.developer)
		set_rescue_mode(enabled=True, team=self.team, resource_id=self.server.name)
		self.server_client.set_rescue_mode.assert_called_once_with("vm-access", True)
		self.server_client.vm_action.assert_not_called()
		self.server_client.get_vm.assert_not_called()
		self.assertEqual(self.server.reload().status, "Running")

	def test_rescue_read_preserves_unknown_mode(self):
		self.server_client.tenant_id = 42
		self.server_client.get_vm.return_value = {
			"id": "vm-access",
			"tenant_id": 42,
			"is_rescue_mode_enabled": True,
			"is_in_rescue_mode": None,
		}
		frappe.set_user(self.viewer)
		self.assertEqual(
			get_rescue_state(team=self.team, resource_id=self.server.name),
			{
				"is_rescue_mode_enabled": True,
				"is_in_rescue_mode": None,
			},
		)

	def test_rescue_selection_requires_both_capabilities(self):
		for missing in ("server:power", "server:console"):
			with (
				self.subTest(missing=missing),
				patch(
					"central.infrastructure.doctype.virtual_machine.virtual_machine.can",
					side_effect=lambda user, team, capability, **kwargs: capability != missing,
				),
				self.assertRaises(frappe.PermissionError),
			):
				self.server.set_rescue_mode(True)
		self.server_client.set_rescue_mode.assert_not_called()

	def test_rescue_read_rejects_another_tenant_and_malformed_state(self):
		from central.integrations.servers import get_rescue_state as read

		self.server_client.tenant_id = 42
		for changes in ({"tenant_id": 43}, {"id": "another-vm"}, {"is_in_rescue_mode": "false"}):
			self.server_client.get_vm.return_value = {
				"id": "vm-access",
				"tenant_id": 42,
				"is_rescue_mode_enabled": False,
				"is_in_rescue_mode": False,
				**changes,
			}
			with self.subTest(changes=changes), self.assertRaises(AtlasConnectionError):
				read(self.server)

	def test_rescue_rejects_cross_team_and_viewer_mutations(self):
		frappe.set_user(self.developer)
		with self.assertRaises(frappe.PermissionError):
			set_rescue_mode(enabled=True, team=self.other_team, resource_id=self.server.name)
		frappe.set_user(self.viewer)
		with self.assertRaises(frappe.PermissionError):
			set_rescue_mode(enabled=True, team=self.team, resource_id=self.server.name)
		self.server_client.set_rescue_mode.assert_not_called()

	def test_rescue_uncertain_reply_does_not_retry(self):
		from central.errors import AtlasRequestUncertain, ResourceActionError

		self.server_client.set_rescue_mode.side_effect = AtlasRequestUncertain("lost reply")
		with self.assertRaises(ResourceActionError) as caught:
			self.server.set_rescue_mode(True)
		self.assertEqual(caught.exception.envelope["code"], "OUTCOME_UNKNOWN")
		self.assertIn("Refresh rescue status", caught.exception.envelope["remediation"])
		self.server_client.set_rescue_mode.assert_called_once_with("vm-access", True)

	def test_rescue_selection_requires_an_explicit_boolean(self):
		for enabled in (None, "false", 2):
			with self.subTest(enabled=enabled), self.assertRaises(frappe.ValidationError):
				self.server.set_rescue_mode(enabled)
		self.server_client.set_rescue_mode.assert_not_called()

	def test_rescue_selection_rejects_terminated_servers(self):
		self.server.status = "Terminated"
		with self.assertRaises(frappe.ValidationError):
			self.server.set_rescue_mode(True)
		self.server_client.set_rescue_mode.assert_not_called()

	def test_kernel_change_reaches_the_region_and_records_activity(self):
		self._remote_kernels()
		frappe.set_user(self.developer)
		change_kernel(kernel_id="kernel-new", team=self.team, resource_id=self.server.name)

		self.server_client.change_kernel.assert_called_once_with("vm-access", "kernel-new")
		self.server_client.list_kernels.assert_called_with("amd64")
		self.assertTrue(
			frappe.db.exists("Activity Event", {"server": self.server.name, "event": "server.kernel_changed"})
		)
		self.assertEqual(self.server.reload().status, "Running")

	def test_kernel_state_lists_the_region_kernels(self):
		self._remote_kernels()
		frappe.set_user(self.viewer)
		state = get_kernel_state(team=self.team, resource_id=self.server.name)
		assert_matches_model(self, state, KernelState)
		self.assertEqual(
			state,
			{
				"kernel_id": "kernel-old",
				"kernels": [
					{"id": "kernel-old", "title": "6.8.0-100"},
					{"id": "kernel-new", "title": "kernel-new"},
				],
			},
		)

	def test_kernel_change_requires_both_capabilities_and_the_team(self):
		self._remote_kernels()
		for missing in ("server:power", "server:console"):
			with (
				self.subTest(missing=missing),
				patch(
					"central.infrastructure.doctype.virtual_machine.virtual_machine.can",
					side_effect=lambda user, team, capability, **kwargs: capability != missing,
				),
				self.assertRaises(frappe.PermissionError),
			):
				self.server.change_kernel("kernel-new")

		frappe.set_user(self.developer)
		with self.assertRaises(frappe.PermissionError):
			change_kernel(kernel_id="kernel-new", team=self.other_team, resource_id=self.server.name)
		frappe.set_user(self.viewer)
		with self.assertRaises(frappe.PermissionError):
			change_kernel(kernel_id="kernel-new", team=self.team, resource_id=self.server.name)
		self.server_client.change_kernel.assert_not_called()

	def test_kernel_change_refuses_an_unlisted_or_current_kernel(self):
		self._remote_kernels()
		for kernel_id in ("kernel-other", "kernel-old", " "):
			with self.subTest(kernel_id=kernel_id), self.assertRaises(frappe.ValidationError):
				self.server.change_kernel(kernel_id)
		self.server_client.change_kernel.assert_not_called()

	def test_kernel_uncertain_reply_does_not_retry_or_record(self):
		from central.errors import AtlasRequestUncertain, ResourceActionError

		self._remote_kernels()
		self.server_client.change_kernel.side_effect = AtlasRequestUncertain("lost reply")
		with self.assertRaises(ResourceActionError) as caught:
			self.server.change_kernel("kernel-new")

		self.assertEqual(caught.exception.envelope["code"], "OUTCOME_UNKNOWN")
		self.server_client.change_kernel.assert_called_once_with("vm-access", "kernel-new")
		self.assertFalse(
			frappe.db.exists("Activity Event", {"server": self.server.name, "event": "server.kernel_changed"})
		)

	def test_kernel_state_rejects_malformed_region_answers(self):
		from central.integrations.kernels import get_kernel_state as read

		cases = (
			({"architecture": None}, None),
			({"kernel_id": 7}, None),
			({}, [{"title": "no id"}]),
			({}, [{"id": "kernel-new", "title": 5}]),
		)
		for changes, kernels in cases:
			self._remote_kernels()
			self.server_client.get_vm.return_value |= changes
			if kernels:
				self.server_client.list_kernels.return_value = kernels
			with self.subTest(changes=changes, kernels=kernels), self.assertRaises(AtlasConnectionError):
				read(self.server)

	def _remote_kernels(self) -> None:
		self.enterContext(patch("central.integrations.kernels.get_client", return_value=self.server_client))
		self.server_client.tenant_id = 42
		self.server_client.get_vm.return_value = {
			"id": "vm-access",
			"tenant_id": 42,
			"architecture": "amd64",
			"kernel_id": "kernel-old",
		}
		self.server_client.list_kernels.return_value = [
			{"id": "kernel-old", "title": "6.8.0-100", "architecture": "amd64", "size_mib": 64},
			{"id": "kernel-new", "title": None, "architecture": "amd64", "size_mib": 64},
		]

	def _remote_compute(self, is_internal: bool = True, **changes) -> None:
		self.enterContext(patch.object(VirtualMachine, "is_idle_sleep_available", return_value=is_internal))
		self.server_client.tenant_id = 42
		self.server_client.get_vm.return_value = {
			"id": "vm-access",
			"tenant_id": 42,
			"compute": {
				"sleep_after_idle_seconds": 0,
				"deep_sleep_after_idle_seconds": 0,
				"coma_after_idle_seconds": 0,
				"is_burstable": False,
				"baseline_cpu_millicores": 0,
				"sliding_window_minutes": 0,
				**changes,
			},
		}

	def test_idle_sleep_sends_only_the_idle_time(self):
		self._remote_compute(deep_sleep_after_idle_seconds=7200)
		frappe.set_user(self.developer)

		set_idle_sleep(seconds=1800, team=self.team, resource_id=self.server.name)

		self.server_client.set_compute_settings.assert_called_once_with(
			"vm-access", {"sleep_after_idle_seconds": 1800}
		)
		self.server_client.vm_action.assert_not_called()

	def test_idle_sleep_off_also_turns_deep_sleep_and_coma_off(self):
		self._remote_compute(
			sleep_after_idle_seconds=1800, deep_sleep_after_idle_seconds=7200, coma_after_idle_seconds=86400
		)
		frappe.set_user(self.developer)

		set_idle_sleep(seconds=0, team=self.team, resource_id=self.server.name)

		self.server_client.set_compute_settings.assert_called_once_with(
			"vm-access",
			{"sleep_after_idle_seconds": 0, "deep_sleep_after_idle_seconds": 0, "coma_after_idle_seconds": 0},
		)

	def test_a_viewer_reads_idle_sleep_but_cannot_change_it(self):
		self._remote_compute(sleep_after_idle_seconds=3600)
		frappe.set_user(self.viewer)

		self.assertEqual(
			get_idle_sleep(team=self.team, resource_id=self.server.name), {"sleep_after_idle_seconds": 3600}
		)
		with self.assertRaises(frappe.PermissionError):
			set_idle_sleep(seconds=1800, team=self.team, resource_id=self.server.name)
		self.server_client.set_compute_settings.assert_not_called()

	def test_idle_sleep_refuses_another_team(self):
		frappe.set_user(self.developer)
		with self.assertRaises(frappe.PermissionError):
			set_idle_sleep(seconds=1800, team=self.other_team, resource_id=self.server.name)
		self.server_client.set_compute_settings.assert_not_called()

	def test_idle_sleep_refuses_a_time_outside_the_range(self):
		self._remote_compute()
		frappe.set_user(self.developer)
		for seconds in (60, 25 * 60 * 60, True):
			with self.subTest(seconds=seconds), self.assertRaises(frappe.ValidationError):
				set_idle_sleep(seconds=seconds, team=self.team, resource_id=self.server.name)
		self.server_client.set_compute_settings.assert_not_called()

	def test_idle_sleep_is_refused_outside_internal_teams(self):
		"""Customers get sleep when idle once a sleeping server costs them less."""
		self._remote_compute(is_internal=False)
		frappe.set_user(self.developer)
		for request in (
			lambda: get_idle_sleep(team=self.team, resource_id=self.server.name),
			lambda: set_idle_sleep(seconds=1800, team=self.team, resource_id=self.server.name),
		):
			with self.assertRaises(frappe.PermissionError):
				request()
		self.server_client.get_vm.assert_not_called()
		self.server_client.set_compute_settings.assert_not_called()

	def test_a_free_trial_owner_cannot_change_idle_sleep(self):
		"""A trial server's sleep belongs to the trial, and conversion turns it off."""
		self._remote_compute(sleep_after_idle_seconds=900)
		frappe.set_user(self.developer)
		with (
			patch.object(VirtualMachine, "is_access_locked", return_value=True),
			self.assertRaises(frappe.PermissionError),
		):
			set_idle_sleep(seconds=0, team=self.team, resource_id=self.server.name)
		self.server_client.set_compute_settings.assert_not_called()

	def test_a_viewer_reads_usage_alert_limits_but_cannot_change_them(self):
		"""Reading a server includes its alerts; changing them needs `server:resize`."""
		frappe.set_user(self.viewer)
		with patch(f"{PILOT}.read_pilot", return_value={"resource_limits": USAGE_ALERT_LIMITS}) as read:
			self.assertEqual(
				get_usage_alert_limits(team=self.team, resource_id=self.server.name), USAGE_ALERT_LIMITS
			)
		read.assert_called_once_with(self.server.name, "/api/v1/settings")

		with patch(f"{PILOT}.write_pilot") as write, self.assertRaises(frappe.PermissionError):
			set_usage_alert_limits(
				limits={"disk_space_limit": 80}, team=self.team, resource_id=self.server.name
			)
		write.assert_not_called()

	def test_a_member_with_server_resize_sets_only_the_changed_usage_alert(self):
		"""A save sends the changed percentages and leaves the others with Pilot."""
		frappe.set_user(self.developer)
		with patch(f"{PILOT}.write_pilot") as write:
			set_usage_alert_limits(
				limits='{"disk_space_limit": 95}', team=self.team, resource_id=self.server.name
			)
		write.assert_called_once_with(
			self.server.name,
			"PATCH",
			"/api/v1/settings",
			{"resource_limits": {"disk_space_limit": 95}},
		)

	def test_usage_alert_limits_refuse_another_team(self):
		"""A server's alerts belong to the team that owns it."""
		frappe.set_user(self.developer)
		with patch(f"{PILOT}.read_pilot") as read, patch(f"{PILOT}.write_pilot") as write:
			with self.assertRaises(frappe.PermissionError):
				get_usage_alert_limits(team=self.other_team, resource_id=self.server.name)
			with self.assertRaises(frappe.PermissionError):
				set_usage_alert_limits(
					limits={"disk_space_limit": 80}, team=self.other_team, resource_id=self.server.name
				)
		read.assert_not_called()
		write.assert_not_called()

	def test_usage_alert_limits_refuse_a_value_outside_the_rule(self):
		"""Each alert is a whole percentage from 0 to 100 and a known alert name."""
		frappe.set_user(self.developer)
		for limits in (
			{"disk_space_limit": 120},
			{"disk_space_limit": 100},
			{"disk_space_limit": 96},
			{"cpu_usage_limit": -1},
			{"cpu_usage_limit": True},
			{"site_uptime": 80},
			{},
		):
			with (
				patch(f"{PILOT}.write_pilot") as write,
				self.subTest(limits=limits),
				self.assertRaises(frappe.ValidationError),
			):
				set_usage_alert_limits(limits=limits, team=self.team, resource_id=self.server.name)
			write.assert_not_called()
