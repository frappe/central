import datetime
import json
import os
import time
from copy import deepcopy
from unittest.mock import patch

import frappe
from frappe.handler import run_doc_method
from frappe.tests import IntegrationTestCase

from central.api.jwks import jwks_document
from central.billing.tests.utils import make_plan
from central.central.doctype.central_sso_settings.central_sso_settings import CentralSSOSettings
from central.errors import AtlasConnectionError, AtlasRequestUncertain, RequestKeyReusedError, build_envelope
from central.infrastructure.doctype.resource_action.resource_action import (
	get_open_creations,
	get_pending_labels,
)
from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine
from central.integrations.object_storage import ObjectStorageRejected
from central.integrations.pilot import delete_bundled_bucket
from central.integrations.resource_actions import SERVER_PAGE_SIZE, _process_locked
from central.resource_actions import get_status, server_count, submit_request, validate_trial
from central.server_models import SiteCreation
from central.services.doctype.ai_trial_key.ai_trial_key import AITrialKey, credits_cache_key
from central.tests.test_iam import ensure_user
from central.tests.test_sso_keys import reset_signing_key
from central.tests.utils import central_limit

COMPOSITION = [
	{"resource_type": "Compute", "quantity": 1, "unit": "vCPU"},
	{"resource_type": "Memory", "quantity": 1, "unit": "GB"},
	{"resource_type": "Disk", "quantity": 20, "unit": "GB"},
]


class TestResourceActions(IntegrationTestCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.db.rollback)
		self.enterContext(patch("frappe.enqueue"))
		self.enterContext(patch("frappe.db.commit"))
		self.enterContext(patch.object(VirtualMachine, "ensure_subscription_enabled"))
		self.subscribe = self.enterContext(
			patch("central.billing.catalog.subscriptions.create_server_subscription")
		)
		self.enterContext(
			patch(
				"central.integrations.pilot.central_url",
				return_value="https://central.example.test",
			)
		)
		self.enterContext(
			patch(
				"central.integrations.pilot.jwks_url",
				return_value="https://central.example.test/jwks",
			)
		)
		self.client = self.enterContext(patch("central.integrations.resource_actions.AtlasClient"))
		self.observation = self.enterContext(
			patch("central.integrations.servers.observe_server", return_value="Running")
		)
		self.region = frappe.get_doc(
			{
				"doctype": "Region",
				"region": "action-" + frappe.generate_hash(length=8),
				"base_url": "https://atlas.example.test",
				"status": "Active",
			}
		).insert()
		self.team = frappe.get_doc(
			{"doctype": "Team", "team_name": "Actions", "owner_user": "Administrator"}
		).insert()
		self.plan = "action-plan-" + frappe.generate_hash(length=8)
		make_plan(
			self.plan, includes=deepcopy(COMPOSITION), rates=[{"cluster": "", "currency": "INR", "rate": 100}]
		)
		self.image = {
			"id": "pilot-image",
			"rootfs_size_mib": 8192,
			"tags": {"purpose": "pilot"},
		}
		self.enterContext(patch("central.resource_actions.selected_image", return_value=self.image))
		self.purchase = self.enterContext(
			patch("central.resource_actions.validate_purchase", return_value=(COMPOSITION, 100))
		)
		self.client.return_value.tenant_id = self.team.tenant_id
		self.client.return_value.create_vm.return_value = {"id": "vm-00001", "tenant_id": self.team.tenant_id}
		CentralSSOSettings.instance().initialize_signing_key("pilot")

	def trial_site(self) -> SiteCreation:
		"""The site part of a product signup, which a free trial needs."""
		if not frappe.db.exists("Product", "raven-trial"):
			frappe.get_doc(
				{"doctype": "Product", "product_key": "raven-trial", "title": "Raven", "signup_app": "raven"}
			).insert()
		return SiteCreation(product="raven-trial")

	def submit(self, **changes):
		values = dict(
			team=self.team.name,
			region=self.region.name,
			title="My server",
			offering="pilot",
			image_id="pilot-image",
			request_key="request-key-00000001",
			plan=self.plan,
		)
		return submit_request(**{**values, **changes})

	def test_submission_is_durable_intent_without_remote_create(self):
		result = self.submit()
		self.assertEqual(result["status"], "Queued")
		self.client.return_value.create_vm.assert_not_called()
		action = frappe.get_doc("Resource Action", result["action"])
		self.assertEqual(action.get_configuration().cpu_millicores, 1000)
		self.assertNotIn("central_auth_token", action.request_payload)

	def test_only_an_action_that_waits_on_power_dispatches_on_the_long_queue(self):
		name = self.submit()["action"]
		self.assertEqual(self.dispatch_queue(name), "short")

		action = frappe.get_doc("Resource Action", name)
		for command, take_snapshot, queue in (
			("stop", 0, "short"),
			("terminate", 0, "short"),
			("terminate", 1, "long"),
			("resize", 0, "long"),
		):
			action.action, action.take_snapshot = command, take_snapshot
			frappe.enqueue.reset_mock()
			action.enqueue()
			self.assertEqual(self.dispatch_queue(name), queue, command)

	def test_cancel_request_fails_a_queued_action_and_its_job_sends_nothing(self):
		name = self.submit()["action"]
		frappe.get_doc("Resource Action", name).cancel_request()

		self.assertEqual(get_status(name)["error"]["code"], "ACTION_CANCELLED")
		_process_locked(name)
		self.client.return_value.create_vm.assert_not_called()

	def test_cancel_request_is_refused_once_the_action_left_the_queue_or_stopped_for_a_snapshot(self):
		action = frappe.get_doc("Resource Action", self.submit()["action"])
		frappe.db.set_value("Resource Action", action.name, "vm_snapshot", "snapshot-1")
		with self.assertRaises(frappe.ValidationError):
			action.cancel_request()

		action.reload()
		action.vm_snapshot = None
		action.set_status("Dispatching")
		with self.assertRaises(frappe.ValidationError):
			action.cancel_request()

	def test_a_team_member_cannot_cancel_an_action(self):
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": f"cancel-{frappe.generate_hash(length=8)}@example.test",
				"first_name": "Cancel",
				"send_welcome_email": 0,
				"roles": [{"role": "Central User"}],
			}
		).insert()
		team = frappe.get_doc({"doctype": "Team", "team_name": "Mine", "owner_user": user.name}).insert()
		name = self.submit(team=team.name)["action"]

		frappe.set_user(user.name)
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc("Resource Action", name).cancel_request()

	def dispatch_queue(self, name: str) -> str:
		calls = [
			call
			for call in frappe.enqueue.call_args_list
			if call.args[0] == "central.integrations.resource_actions.process_request"
		]
		self.assertEqual([call.kwargs["job_id"] for call in calls], [f"resource-action:{name}"])
		return calls[0].kwargs["queue"]

	def test_user_data_is_encrypted_and_only_dispatch_reads_it(self):
		user_data = "#cloud-config\nwrite_files:\n- content: MARIADB_PASSWORD='typed-secret'\n"
		action = frappe.get_doc("Resource Action", self.submit(user_data=user_data)["action"])

		self.assertNotIn("typed-secret", action.request_payload)
		self.assertNotIn("typed-secret", action.user_data)
		self.assertEqual(action.get_configuration().user_data, user_data)

	def test_a_trial_records_its_product_before_a_site_exists(self):
		product = frappe.get_doc(
			{"doctype": "Product", "product_key": "raven-action", "title": "Raven", "signup_app": "raven"}
		).insert()

		result = self.submit(resource_type="Site", subdomain="raven", site=SiteCreation(product=product.name))
		action = frappe.get_doc("Resource Action", result["action"])

		self.assertEqual(action.product, product.name)
		self.assertEqual(action.get_site_creation().product, product.name)
		self.assertIsNone(action.server)

	def test_duplicate_key_returns_one_action_and_rejects_changed_input(self):
		first = self.submit()
		self.assertEqual(first["action"], self.submit()["action"])
		with self.assertRaises(frappe.ValidationError):
			self.submit(title="Different")
		self.purchase.assert_called_once()

	def test_a_paid_server_never_sleeps_and_carries_the_signing_keys(self):
		name = self.submit()["action"]
		_process_locked(name)

		payload = self.client.return_value.create_vm.call_args.args[0]
		self.assertEqual(payload["sleep_after_idle_seconds"], 0)
		credentials = json.loads(payload["metadata"]["pilot-central"])
		self.assertEqual(credentials["initial_jwks_cache"], jwks_document())
		self.assertTrue(credentials["initial_jwks_cache"]["keys"])

	def test_a_pilot_server_without_the_pilot_key_fails_before_dispatch(self):
		reset_signing_key("pilot")
		name = self.submit()["action"]
		_process_locked(name)

		action = frappe.get_doc("Resource Action", name)
		self.assertEqual(action.status, "Failed")
		self.assertIn("Pilot signing key", action.error_message)
		self.assertFalse(action.credential)
		self.client.return_value.create_vm.assert_not_called()

	def test_a_trial_server_sleeps_after_the_configured_idle_time(self):
		frappe.db.set_value("Team", self.team.name, "is_staging_trial", 1)
		frappe.db.set_single_value("Central Settings", "trial_idle_shutdown_minutes", 45)
		frappe.clear_cache(doctype="Central Settings")
		name = self.submit()["action"]
		_process_locked(name)

		payload = self.client.return_value.create_vm.call_args.args[0]
		self.assertEqual(payload["sleep_after_idle_seconds"], 45 * 60)

	def test_a_trial_server_gets_the_configured_deep_sleep_and_coma(self):
		frappe.db.set_value("Team", self.team.name, "is_staging_trial", 1)
		for fieldname, minutes in (
			("trial_idle_shutdown_minutes", 10),
			("trial_deep_sleep_after_idle_minutes", 60),
			("trial_coma_after_idle_minutes", 1440),
		):
			frappe.db.set_single_value("Central Settings", fieldname, minutes)
		frappe.clear_cache(doctype="Central Settings")
		_process_locked(self.submit()["action"])

		payload = self.client.return_value.create_vm.call_args.args[0]
		self.assertEqual(
			(payload["deep_sleep_after_idle_seconds"], payload["coma_after_idle_seconds"]), (3600, 86400)
		)

	def test_trial_offload_delays_must_follow_idle_shutdown(self):
		settings = frappe.get_single("Central Settings")
		settings.trial_idle_shutdown_minutes = 10
		for deep_sleep, coma in ((10, 0), (60, 60), (0, 60)):
			with self.subTest(deep_sleep=deep_sleep, coma=coma):
				settings.trial_deep_sleep_after_idle_minutes = deep_sleep
				settings.trial_coma_after_idle_minutes = coma
				with self.assertRaises(frappe.ValidationError):
					settings.validate_trial_sleep_times()

	def test_a_site_without_a_product_is_not_a_free_trial(self):
		name = self.submit(resource_type="Site", subdomain="plain", site=SiteCreation())["action"]

		self.assertFalse(frappe.db.get_value("Resource Action", name, "is_free_trial"))

	def test_a_free_trial_site_sleeps_in_production(self):
		frappe.db.set_single_value("Central Settings", "trial_idle_shutdown_minutes", 10)
		frappe.clear_cache(doctype="Central Settings")
		name = self.submit(resource_type="Site", subdomain="sleepy", site=self.trial_site())["action"]
		_process_locked(name)

		self.assertEqual(
			self.client.return_value.create_vm.call_args.args[0]["sleep_after_idle_seconds"], 600
		)

	def test_a_site_for_a_team_that_pays_never_sleeps(self):
		frappe.db.set_single_value("Central Settings", "trial_idle_shutdown_minutes", 10)
		frappe.clear_cache(doctype="Central Settings")
		with patch("central.signups.eligibility.has_active_payment_method", return_value=True):
			name = self.submit(resource_type="Site", subdomain="awake", site=self.trial_site())["action"]
			_process_locked(name)

		self.assertEqual(self.client.return_value.create_vm.call_args.args[0]["sleep_after_idle_seconds"], 0)

	def test_a_zero_idle_time_keeps_a_trial_server_awake(self):
		frappe.db.set_value("Team", self.team.name, "is_staging_trial", 1)
		frappe.db.set_single_value("Central Settings", "trial_idle_shutdown_minutes", 0)
		frappe.clear_cache(doctype="Central Settings")
		name = self.submit()["action"]
		_process_locked(name)

		self.assertEqual(self.client.return_value.create_vm.call_args.args[0]["sleep_after_idle_seconds"], 0)

	def test_a_repeated_request_under_a_new_key_returns_the_saved_one(self):
		first = self.submit()
		self.assertEqual(self.submit(request_key="lost-reply-key-000001")["action"], first["action"])
		self.assertEqual(frappe.db.count("Resource Action", {"team": self.team.name}), 1)

	def test_a_request_key_reused_for_other_settings_is_refused_by_its_own_error(self):
		self.submit()

		with self.assertRaises(RequestKeyReusedError):
			self.submit(title="Second server")

	def test_a_different_server_is_its_own_request_while_one_is_pending(self):
		first = self.submit()
		second = self.submit(request_key="second-request-key-001", title="Second server")
		self.assertNotEqual(first["action"], second["action"])

	def test_site_name_and_resource_type_are_part_of_the_request_identity(self):
		first = self.submit(resource_type="Site", subdomain="alpha")
		second = self.submit(
			request_key="second-request-key-001",
			resource_type="Site",
			subdomain="beta",
		)
		server = self.submit(request_key="third-request-key-0001")

		self.assertNotEqual(first["action"], second["action"])
		self.assertNotEqual(first["action"], server["action"])

	def test_an_answered_request_does_not_absorb_a_later_one(self):
		first = self.submit()["action"]
		_process_locked(first)
		second = self.submit(request_key="second-request-key-001")["action"]
		self.assertNotEqual(first, second)

	def test_open_creations_carry_a_request_that_has_no_server_yet(self):
		name = self.submit()["action"]
		[creation] = get_open_creations(self.team.name)
		self.assertEqual(creation["action"], name)
		self.assertIsNone(creation["resource_id"])
		self.assertEqual(creation["requested_by"], "Administrator")
		self.assertEqual(get_pending_labels(self.team.name), {})

	def test_open_creations_drop_a_request_that_finished(self):
		name = self.submit()["action"]
		_process_locked(name)
		self.assertEqual(get_open_creations(self.team.name), [])

	def test_each_status_change_is_versioned_for_the_timeline(self):
		action = frappe.get_doc("Resource Action", self.submit()["action"])

		# Frappe skips Versions under tests unless a save asks for them.
		with patch.object(frappe, "in_test", False):
			action.set_status("Dispatching")
			action.set_status("Failed", envelope=build_envelope("UNEXPECTED"))

		statuses = [
			json.loads(version.data)["changed"]
			for version in frappe.get_all(
				"Version",
				filters={"ref_doctype": "Resource Action", "docname": action.name},
				fields=["data"],
				order_by="creation asc",
			)
		]
		self.assertEqual(
			[next(row[1:] for row in changed if row[0] == "status") for changed in statuses],
			[["Queued", "Dispatching"], ["Dispatching", "Failed"]],
		)
		self.assertTrue(action.dispatched_at)
		self.assertTrue(action.completed_at)

	def test_a_status_write_does_not_depend_on_links_that_were_removed(self):
		action = frappe.get_doc("Resource Action", self.submit()["action"])
		action.db_set("region", "region-that-was-deleted")

		action.set_status("Failed", envelope=build_envelope("UNEXPECTED"))

		self.assertEqual(frappe.db.get_value("Resource Action", action.name, "status"), "Failed")

	def test_a_finished_action_cannot_change_its_status(self):
		action = frappe.get_doc("Resource Action", self.submit()["action"])
		action.set_status("Succeeded")

		with self.assertRaises(frappe.ValidationError):
			action.set_status("In Progress")

	def test_retry_redrives_the_same_record_without_a_second_create(self):
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasConnectionError("region refused")
		_process_locked(name)
		self.assertEqual(get_status(name)["status"], "Failed")

		self.client.return_value.create_vm.side_effect = None
		self.assertEqual(frappe.get_doc("Resource Action", name).retry()["status"], "Queued")
		_process_locked(name)
		action = frappe.get_doc("Resource Action", name)
		self.assertEqual(action.status, "Succeeded")
		self.assertIsNone(action.error_code)
		self.assertEqual(action.remote_vm_id, "vm-00001")
		# One record and one accepted machine. The first dispatch never reached a region,
		# so sending it again is the retry, not a second server.
		self.assertEqual(frappe.db.count("Resource Action", {"team": self.team.name}), 1)
		self.assertEqual(frappe.db.count("Virtual Machine", {"team": self.team.name}), 1)
		self.assertEqual(self.client.return_value.create_vm.call_count, 2)

	def test_a_refused_creation_revokes_its_credential_and_retry_resets_dispatch(self):
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasConnectionError("region refused")
		_process_locked(name)

		action = frappe.get_doc("Resource Action", name)
		self.assertEqual(frappe.db.get_value("Pilot Credential", action.credential, "status"), "Revoked")
		self.assertIsNotNone(action.dispatched_at)

		action.retry()
		self.assertIsNone(frappe.db.get_value("Resource Action", name, "dispatched_at"))

	def test_a_crash_while_sending_keeps_the_credential_for_recovery(self):
		"""The region may have built the machine, so only a completed search can revoke it."""
		from central.integrations.resource_actions import process_request

		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = RuntimeError("worker failure")
		with patch("frappe.db.rollback"):
			process_request(name)

		action = frappe.get_doc("Resource Action", name)
		self.assertEqual(action.status, "Uncertain")
		self.assertEqual(frappe.db.get_value("Pilot Credential", action.credential, "status"), "Active")

	def test_creation_failure_queues_one_notification_after_commit(self):
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasConnectionError("region refused")

		with patch("central.notification.engine.queue_event") as queue_event:
			_process_locked(name)

		queue_event.assert_called_once()
		self.assertEqual(queue_event.call_args.args, (self.team.name, "provision_failure"))
		self.assertEqual(queue_event.call_args.kwargs["reference_name"], name)
		action = frappe.get_doc("Resource Action", name)
		diagnostic = action.diagnostic
		self.assertIn("Traceback", diagnostic)
		self.assertIn("AtlasConnectionError: region refused", diagnostic)
		self.assertNotIn("region refused", action.customer_status()["error"]["message"])

	def bundle_bucket(self):
		"""Make the selected plan bundle storage and return its Cargo client."""
		self.enterContext(patch("central.integrations.pilot.plan_includes_storage", return_value=True))
		cargo = self.enterContext(patch("central.integrations.pilot.ObjectStorageClient")).from_region()
		cargo.create_bucket.return_value = {"credentials": {"access_key": "a", "secret_access_key": "s"}}
		self.enterContext(
			patch(
				"central.integrations.pilot.get_storage_endpoint_url", return_value="https://s3.example.test"
			)
		)
		return cargo

	def bundle_ai_credits(self):
		"""Make the selected plan bundle AI credits, with Central enrolled at Grove, and return Grove's client."""
		frappe.db.set_value("Plan", self.plan, "ai_credits", 25)
		frappe.db.set_single_value("AI Settings", "base_url", "https://grove.example.test")
		frappe.db.set_single_value("AI Settings", "control_api_key", "control")
		frappe.clear_document_cache("AI Settings", "AI Settings")
		self.addCleanup(frappe.clear_document_cache, "AI Settings", "AI Settings")
		self.enterContext(patch("central.services.ai.enable"))
		grove = self.enterContext(patch("central.services.ai.GroveClient")).from_settings.return_value
		grove.provision_key.return_value = {
			"name": "k1",
			"gateway_url": "https://eu.llm.frappe.cloud",
			"api_key": "gr_secret",
		}
		return grove

	def sent_site_config(self) -> dict:
		metadata = self.client.return_value.create_vm.call_args.args[0]["metadata"]
		return json.loads(metadata["pilot-common-site-config"])

	def test_a_paid_creation_boots_with_the_teams_key_capped_at_its_plans_ai_credits(self):
		grove = self.bundle_ai_credits()
		name = self.submit()["action"]
		_process_locked(name)

		team, title = grove.provision_key.call_args.args
		self.assertEqual(team, self.team.name)
		# A title is used once per team at Grove, so each mint carries its own suffix.
		self.assertRegex(title, r"^My server \(\w{6}\)$")
		self.assertEqual(grove.provision_key.call_args.kwargs["cap"], 25)
		self.assertEqual(
			self.sent_site_config()["ai_keys"],
			[{"gateway_url": "https://eu.llm.frappe.cloud", "api_key": "gr_secret"}],
		)
		self.assertEqual(frappe.db.get_value("Resource Action", name, "ai_key"), "k1")

	def test_a_bundled_key_that_grove_refuses_does_not_stop_the_creation(self):
		grove = self.bundle_ai_credits()
		grove.provision_key.side_effect = frappe.ValidationError("past the spend limit")
		name = self.submit()["action"]
		_process_locked(name)

		self.assertNotIn("ai_keys", self.sent_site_config())
		self.assertIsNone(frappe.db.get_value("Resource Action", name, "ai_key"))

	def test_a_failed_creation_revokes_its_bundled_key(self):
		self.bundle_ai_credits()
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasConnectionError("region refused")
		_process_locked(name)

		frappe.enqueue.assert_any_call(
			"central.services.ai.revoke_bundled_key",
			team=self.team.name,
			key="k1",
			enqueue_after_commit=True,
		)

	def test_the_in_app_billing_reads_a_bundled_keys_credit_from_the_teams_figures(self):
		self.bundle_ai_credits()
		name = self.submit()["action"]
		_process_locked(name)
		server = frappe.db.get_value("Resource Action", name, "server")
		# The credit is kept a minute by the key's name, which every run here shares.
		frappe.cache.delete_value(credits_cache_key("k1"))
		grove = self.enterContext(
			patch("central.services.doctype.ai_trial_key.ai_trial_key.GroveClient")
		).from_settings.return_value
		grove.get_figures.return_value = {"keys": [{"name": "k1", "cap": 25, "month_spent": 4}]}

		credits = AITrialKey.get_server_credits(server)

		grove.get_figures.assert_called_once_with(self.team.name, timeout=(3, 5))
		self.assertEqual(credits, {"state": "Active", "window": "Monthly", "cap": 25, "spent": 4})
		self.assertEqual(AITrialKey.get_team_key(server), "k1")

	def test_a_bucket_cargo_refuses_fails_the_creation_before_dispatch(self):
		cargo = self.bundle_bucket()
		cargo.create_bucket.side_effect = ObjectStorageRejected("taken")
		name = self.submit()["action"]
		_process_locked(name)

		self.assertEqual(frappe.db.get_value("Resource Action", name, "status"), "Failed")
		self.client.return_value.create_vm.assert_not_called()

	def test_a_failed_creation_queues_its_bucket_for_deletion(self):
		self.bundle_bucket()
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasConnectionError("region refused")
		_process_locked(name)

		frappe.enqueue.assert_any_call(
			"central.integrations.pilot.delete_bundled_bucket", action=name, enqueue_after_commit=True
		)

	def test_the_bucket_of_a_failed_creation_is_deleted_unless_it_was_retried(self):
		cargo = self.bundle_bucket()
		name = self.submit()["action"]
		bucket = f"{self.team.tenant_id}-{self.region.name.casefold()}-server-{name}"

		frappe.db.set_value("Resource Action", name, "status", "Queued")
		delete_bundled_bucket(name)
		cargo.delete_bucket.assert_not_called()

		frappe.db.set_value("Resource Action", name, "status", "Failed")
		delete_bundled_bucket(name)
		cargo.delete_bucket.assert_called_once_with(bucket)

	def test_a_failed_creation_without_storage_has_no_bucket_to_delete(self):
		cargo = self.enterContext(patch("central.integrations.pilot.ObjectStorageClient"))
		name = self.submit()["action"]
		frappe.db.set_value("Resource Action", name, "status", "Failed")

		with patch("central.integrations.pilot.plan_includes_storage", return_value=False):
			delete_bundled_bucket(name)

		cargo.from_region.assert_not_called()

	def test_a_creation_clears_a_leftover_bucket_before_it_creates_one(self):
		cargo = self.bundle_bucket()
		name = self.submit()["action"]
		_process_locked(name)

		bucket = cargo.create_bucket.call_args.args[0]
		cargo.delete_bucket.assert_called_once_with(bucket)
		self.assertEqual(cargo.method_calls[0][0], "delete_bucket")

	def test_retry_is_refused_without_a_saved_configuration(self):
		name = self.submit()["action"]
		frappe.db.set_value("Resource Action", name, {"status": "Failed", "request_payload": None})
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc("Resource Action", name).retry()

	def test_retry_is_refused_once_a_region_accepted_a_machine(self):
		name = self.submit()["action"]
		_process_locked(name)
		frappe.db.set_value("Resource Action", name, "status", "Failed")
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc("Resource Action", name).retry()

	def test_retry_is_refused_while_the_request_is_still_running(self):
		name = self.submit()["action"]
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc("Resource Action", name).retry()
		self.client.return_value.create_vm.assert_not_called()

	def test_retry_rechecks_the_budget_before_spending_again(self):
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasConnectionError("region refused")
		_process_locked(name)

		self.purchase.side_effect = frappe.ValidationError("Over the spending limit.")
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc("Resource Action", name).retry()
		self.assertEqual(get_status(name)["status"], "Failed")

	def test_retry_of_a_trial_site_checks_the_trial_limit_not_the_paid_policy(self):
		name = self.submit(resource_type="Site", subdomain="raven", site=self.trial_site())["action"]
		self.client.return_value.create_vm.side_effect = AtlasConnectionError("region refused")
		_process_locked(name)

		self.assertTrue(frappe.db.get_value("Resource Action", name, "is_free_trial"))
		with patch("central.signups.eligibility.has_active_payment_method", return_value=True):
			frappe.get_doc("Resource Action", name).retry()

		self.assertTrue(self.purchase.call_args.kwargs["is_free_trial"])

	def customer_team(self) -> tuple[str, str]:
		"""A signed-up customer and the team they own."""
		user = ensure_user("actions-customer@example.com")
		team = frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": "Customer actions",
				"owner_user": user,
				"members": [{"user": user, "role": "Owner", "status": "Active"}],
			}
		).insert()
		return user, team.name

	def test_a_posted_new_action_cannot_be_retried_into_a_record(self):
		user, team = self.customer_team()
		payload = frappe.db.get_value("Resource Action", self.submit()["action"], "request_payload")
		posted = {
			"doctype": "Resource Action",
			"__islocal": 1,
			"action": "create",
			"status": "Failed",
			"team": team,
			"region": self.region.name,
			"resource_type": "Server",
			"request_key": "posted-request-key",
			"request_payload": payload,
			"is_free_trial": 1,
		}
		frappe.enqueue.reset_mock()

		frappe.set_user(user)
		# A test has no HTTP request, and the method check reads it.
		with patch("frappe.handler.is_valid_http_method"), self.assertRaises(frappe.PermissionError):
			run_doc_method(method="retry", docs=frappe.as_json(posted))
		frappe.set_user("Administrator")

		self.assertFalse(frappe.db.exists("Resource Action", {"request_key": "posted-request-key"}))
		frappe.enqueue.assert_not_called()

	def test_retry_uses_the_stored_purchase_not_the_posted_one(self):
		user, team = self.customer_team()
		name = self.submit(team=team)["action"]
		frappe.db.set_value("Resource Action", name, "status", "Failed")
		action = frappe.get_doc("Resource Action", name)
		posted = action.as_dict() | {"is_free_trial": 1, "reserved_monthly_rate": 0}

		frappe.set_user(user)
		with patch("frappe.handler.is_valid_http_method"):
			run_doc_method(method="retry", docs=frappe.as_json(posted))
		frappe.set_user("Administrator")

		stored = frappe.db.get_value(
			"Resource Action", name, ["status", "is_free_trial", "reserved_monthly_rate"], as_dict=True
		)
		self.assertEqual(
			(stored.status, stored.is_free_trial, stored.reserved_monthly_rate), ("Queued", 0, 100)
		)
		self.assertFalse(self.purchase.call_args.kwargs["is_free_trial"])

	def test_a_new_record_cannot_be_saved_as_the_system(self):
		action = frappe.get_doc({"doctype": "Resource Action", "action": "create", "team": self.team.name})
		with self.assertRaises(frappe.PermissionError):
			action.save_as_system()

	def test_a_free_trial_site_gets_no_subscription_but_a_paid_server_does(self):
		_process_locked(
			self.submit(resource_type="Site", subdomain="raven", site=self.trial_site())["action"]
		)
		self.subscribe.assert_not_called()

		self.client.return_value.create_vm.return_value = {"id": "vm-00002", "tenant_id": self.team.tenant_id}
		_process_locked(self.submit(request_key="request-key-00000002")["action"])
		self.subscribe.assert_called_once()

	def test_success_bootstraps_pilot_without_saving_plaintext_token(self):
		name = self.submit()["action"]
		_process_locked(name)
		action = frappe.get_doc("Resource Action", name)
		self.assertEqual(action.status, "Succeeded")
		self.assertEqual(action.remote_vm_id, "vm-00001")
		self.assertTrue(action.server)
		payload = self.client.return_value.create_vm.call_args.args[0]
		self.assertEqual(payload["cpu_millicores"], 1000)
		self.assertFalse(payload["firewall"]["enabled"])
		credentials = json.loads(payload["metadata"]["pilot-central"])
		self.assertEqual(payload["metadata"]["central_action_id"], name)
		self.assertEqual(credentials["jwks_audience_id"], action.credential)
		self.assertNotIn(credentials["central_auth_token"], frappe.as_json(action.as_dict()))
		_process_locked(name)
		self.client.return_value.create_vm.assert_called_once()

	def test_the_server_records_whether_its_image_carries_a_site(self):
		for tag, expected in (("1", 1), ("0", 0)):
			self.image["tags"] = {"purpose": "pilot", "has_site": tag}
			self.client.return_value.create_vm.return_value = {
				"id": f"vm-0000{tag}",
				"tenant_id": self.team.tenant_id,
			}
			name = self.submit(request_key=f"request-key-has-site-{tag}", title=f"Server {tag}")["action"]
			_process_locked(name)

			server = frappe.get_doc("Resource Action", name).server
			self.assertEqual(frappe.db.get_value("Virtual Machine", server, "has_site"), expected)

	def test_the_patch_records_a_site_from_the_creation_request(self):
		from central.patches.v0_0.record_server_has_site import execute

		self.image["tags"] = {"purpose": "pilot", "has_site": "1"}
		name = self.submit()["action"]
		_process_locked(name)
		server = frappe.get_doc("Resource Action", name).server
		frappe.db.set_value("Virtual Machine", server, "has_site", 0)

		execute()

		self.assertEqual(frappe.db.get_value("Virtual Machine", server, "has_site"), 1)

	def lose_the_reply(self, built: list[dict] | None = None) -> str:
		"""Dispatch a creation whose reply never arrives, and say what the region holds."""
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasRequestUncertain("lost reply")
		self.client.return_value.list_vms.return_value = built or []
		_process_locked(name)
		return name

	def built_vm(self, name: str, **changes) -> dict:
		"""What the region reports for a machine this creation built."""
		self.client.return_value.get_vm.return_value = {
			"id": "vm-00009",
			"tenant_id": self.team.tenant_id,
			"image_id": "pilot-image",
			"guest": {"metadata": {"central_action_id": name}},
			**changes,
		}
		return {"id": "vm-00009", "created_at": int(time.time())}

	def test_a_lost_reply_finds_the_machine_it_built(self):
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasRequestUncertain("lost reply")
		self.client.return_value.list_vms.return_value = [self.built_vm(name)]
		_process_locked(name)

		action = frappe.get_doc("Resource Action", name)
		self.assertEqual(action.remote_vm_id, "vm-00009")
		self.assertEqual(action.status, "Succeeded")
		self.assertIn(
			"AtlasRequestUncertain: lost reply",
			action.diagnostic,
		)
		self.client.return_value.create_vm.assert_called_once()

	def test_the_trial_cap_follows_central_settings(self):
		with (
			patch("central.billing.revenue.credits.lock_team_wallet", return_value=10),
			patch("central.resource_actions.server_count", return_value=1),
			central_limit("trial_servers_per_team", 1),
			self.assertRaisesRegex(frappe.ValidationError, "at most 1 active or pending servers"),
		):
			validate_trial(self.team.name)

	def test_the_trial_cap_counts_with_locking_reads(self):
		with patch.object(frappe.db, "sql", wraps=frappe.db.sql) as sql:
			server_count(self.team.name)

		self.assertEqual(len(sql.call_args_list), 2)
		for call in sql.call_args_list:
			self.assertIn("FOR UPDATE", str(call.args[0]).upper())

	def test_a_lost_reply_skips_a_machine_with_no_guest_yet(self):
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasRequestUncertain("lost reply")
		self.client.return_value.list_vms.return_value = [self.built_vm(name, guest=None)]
		_process_locked(name)

		self.assertFalse(frappe.db.get_value("Resource Action", name, "remote_vm_id"))

	def test_a_lost_reply_finds_the_machine_on_a_later_page(self):
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasRequestUncertain("lost reply")
		built = self.built_vm(name)
		mine = self.client.return_value.get_vm.return_value
		newer = [
			{"id": f"vm-other-{index}", "created_at": built["created_at"]}
			for index in range(SERVER_PAGE_SIZE)
		]
		servers = [*newer, built]
		self.client.return_value.list_vms.side_effect = lambda limit, offset: servers[offset : offset + limit]
		self.client.return_value.get_vm.side_effect = lambda vm_id: (
			mine if vm_id == built["id"] else {"id": vm_id}
		)
		_process_locked(name)

		action = frappe.get_doc("Resource Action", name)
		self.assertEqual(action.remote_vm_id, "vm-00009")
		self.assertEqual(action.status, "Succeeded")
		self.assertEqual(self.client.return_value.list_vms.call_count, 2)
		self.client.return_value.create_vm.assert_called_once()

	def test_the_search_reads_dispatch_time_in_the_system_time_zone(self):
		"""A server process in UTC must not move an IST dispatch time 5.5 hours ahead, which
		would skip the machine the region built and fail the creation."""
		self.addCleanup(time.tzset)
		self.enterContext(patch.dict(os.environ, {"TZ": "UTC"}))
		time.tzset()
		self.enterContext(
			patch(
				"central.integrations.resource_actions.frappe.utils.get_system_timezone",
				return_value="Asia/Kolkata",
			)
		)
		self.enterContext(
			patch(
				"central.infrastructure.doctype.resource_action.resource_action.frappe.utils.now_datetime",
				return_value=frappe.utils.convert_utc_to_timezone(
					datetime.datetime.now(datetime.UTC), "Asia/Kolkata"
				).replace(tzinfo=None),
			)
		)

		self.test_a_lost_reply_finds_the_machine_it_built()

	def test_a_lost_reply_that_built_nothing_is_a_retriable_failure(self):
		name = self.lose_the_reply()

		action = frappe.get_doc("Resource Action", name)
		self.assertEqual(action.status, "Failed")
		self.assertEqual(action.error_code, "CREATE_NOT_ACCEPTED")
		self.assertTrue(action.retriable)
		self.assertFalse(action.remote_vm_id)
		self.client.return_value.create_vm.assert_called_once()

	def test_an_unreachable_region_never_calls_a_creation_failed(self):
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasRequestUncertain("lost reply")
		self.client.return_value.list_vms.side_effect = AtlasConnectionError("region down")
		_process_locked(name)

		action = frappe.get_doc("Resource Action", name)
		self.assertEqual(action.status, "Uncertain")
		self.assertEqual(action.error_code, "OUTCOME_UNKNOWN")
		self.assertFalse(action.retriable)

	def test_another_requests_machine_is_never_adopted(self):
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasRequestUncertain("lost reply")
		self.client.return_value.list_vms.return_value = [self.built_vm("another-action")]
		_process_locked(name)

		action = frappe.get_doc("Resource Action", name)
		self.assertFalse(action.remote_vm_id)
		self.assertEqual(action.status, "Failed")

	def test_a_machine_older_than_the_dispatch_is_not_searched(self):
		name = self.submit()["action"]
		self.client.return_value.create_vm.side_effect = AtlasRequestUncertain("lost reply")
		older = {"id": "vm-00001", "created_at": int(time.time()) - 3600}
		self.client.return_value.list_vms.return_value = [older]
		_process_locked(name)

		self.assertEqual(frappe.db.get_value("Resource Action", name, "status"), "Failed")
		self.client.return_value.get_vm.assert_not_called()

	def test_a_crash_after_the_dispatch_marker_settles_by_lookup(self):
		"""A replacement worker cannot know whether the first one reached the region, so it
		asks instead of sending again."""
		name = self.submit()["action"]
		frappe.db.set_value("Resource Action", name, "status", "Dispatching")
		self.client.return_value.list_vms.return_value = []
		_process_locked(name)

		self.assertEqual(get_status(name)["status"], "Failed")
		self.assertEqual(get_status(name)["error"]["code"], "CREATE_NOT_ACCEPTED")
		self.client.return_value.create_vm.assert_not_called()

	def test_lost_refresh_retains_acceptance_and_recovers_without_create(self):
		name = self.submit()["action"]
		self.observation.side_effect = AtlasConnectionError("read unavailable")
		_process_locked(name)
		self.assertEqual(get_status(name)["error"]["code"], "REFRESH_FAILED")
		self.observation.side_effect = None
		_process_locked(name)
		self.assertEqual(get_status(name)["status"], "Succeeded")
		self.client.return_value.create_vm.assert_called_once()

	def test_revoked_permission_fails_before_dispatch(self):
		name = self.submit()["action"]
		with patch("central.infrastructure.doctype.resource_action.resource_action.can", return_value=False):
			_process_locked(name)
		self.assertEqual(get_status(name)["error"]["code"], "PERMISSION_DENIED")
		self.client.return_value.create_vm.assert_not_called()

	def test_cross_team_read_and_create_are_denied(self):
		name = self.submit()["action"]
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": f"action-{frappe.generate_hash(length=8)}@example.test",
				"first_name": "Action",
				"send_welcome_email": 0,
				"roles": [{"role": "Central User"}],
			}
		).insert()
		own = frappe.get_doc({"doctype": "Team", "team_name": "Other", "owner_user": user.name}).insert()
		frappe.set_user(user.name)
		with self.assertRaises(frappe.PermissionError):
			get_status(name)
		with self.assertRaises(frappe.PermissionError):
			self.submit()
		self.assertEqual(frappe.get_list("Resource Action", filters={"team": self.team.name}), [])
		with self.assertRaises(frappe.PermissionError):
			frappe.get_doc(
				{
					"doctype": "Resource Action",
					"team": own.name,
					"resource_type": "Server",
					"action": "create",
					"correlation_id": frappe.generate_hash(),
				}
			).insert()

	def test_the_recovery_sweep_picks_up_an_unanswered_creation(self):
		"""An unanswered creation settles itself now, so the sweep must reach it."""
		from central.integrations.resource_actions import recover_requests

		unanswered = self.submit()["action"]
		queued = self.submit(request_key="second-request-key-001", title="Second server")["action"]
		old = frappe.utils.add_to_date(frappe.utils.now_datetime(), minutes=-5)
		frappe.db.set_value(
			"Resource Action", unanswered, {"status": "Uncertain", "modified": old}, update_modified=False
		)
		frappe.db.set_value("Resource Action", queued, "modified", old, update_modified=False)
		with patch(
			"central.infrastructure.doctype.resource_action.resource_action.ResourceAction.enqueue",
			autospec=True,
		) as enqueue:
			recover_requests()
			names = [call.args[0].name for call in enqueue.call_args_list]
		self.assertIn(queued, names)
		self.assertIn(unanswered, names)

	def test_the_recovery_sweep_retries_a_failed_refresh_soon(self):
		"""A failed read is retried after seconds, while other recent requests wait for the stall cutoff."""
		from central.integrations.resource_actions import recover_requests

		failed_read = self.submit()["action"]
		recent = self.submit(request_key="second-request-key-002", title="Second server")["action"]
		moments_ago = frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=-30)
		frappe.db.set_value(
			"Resource Action",
			failed_read,
			{"status": "Sent", "error_code": "REFRESH_FAILED", "modified": moments_ago},
			update_modified=False,
		)
		frappe.db.set_value("Resource Action", recent, "modified", moments_ago, update_modified=False)
		with patch(
			"central.infrastructure.doctype.resource_action.resource_action.ResourceAction.enqueue",
			autospec=True,
		) as enqueue:
			recover_requests()
			names = [call.args[0].name for call in enqueue.call_args_list]
		self.assertIn(failed_read, names)
		self.assertNotIn(recent, names)

	def test_the_recovery_sweep_retries_a_pending_resize_soon(self):
		"""A lost report must not leave a stopped server waiting for the stall cutoff."""
		from central.integrations.resource_actions import recover_requests

		resize = self.submit()["action"]
		recent = self.submit(request_key="second-request-key-003", title="Second server")["action"]
		moments_ago = frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=-30)
		frappe.db.set_value(
			"Resource Action",
			resize,
			{"action": "resize", "status": "Uncertain", "modified": moments_ago},
			update_modified=False,
		)
		frappe.db.set_value("Resource Action", recent, "modified", moments_ago, update_modified=False)
		with patch(
			"central.infrastructure.doctype.resource_action.resource_action.ResourceAction.enqueue",
			autospec=True,
		) as enqueue:
			recover_requests()
			names = [call.args[0].name for call in enqueue.call_args_list]
		self.assertIn(resize, names)
		self.assertNotIn(recent, names)

	def test_unexpected_worker_failure_is_recorded_without_redispatch(self):
		from central.integrations.resource_actions import process_request

		name = self.submit()["action"]
		with (
			patch(
				"central.integrations.resource_actions._process_locked",
				side_effect=RuntimeError("worker failure"),
			),
			patch("frappe.db.rollback"),
		):
			process_request(name)
		action = frappe.get_doc("Resource Action", name)
		self.assertEqual(action.status, "Failed")
		self.assertEqual(action.error_code, "UNEXPECTED")
		self.assertIn("RuntimeError: worker failure", action.diagnostic)
		self.client.return_value.create_vm.assert_not_called()
