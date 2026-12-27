from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from central.errors import AtlasConnectionError
from central.infrastructure.doctype.pilot_credential import token_lifetime
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.integrations import pilot_credential as integration
from central.tests.test_pilot_credential_replacement import DOCTYPE, FakeAtlas, get_metadata
from central.tests.utils import ensure_server

LIFETIME_DAYS = 2


class TestPilotTokenLifetime(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.local.flags.pop, "commit", None)
		frappe.db.delete(DOCTYPE)
		self.team = (
			frappe.get_doc({"doctype": "Team", "team_name": "Lifetime", "owner_user": "Administrator"})
			.insert()
			.name
		)
		self.set_lifetime(LIFETIME_DAYS)
		self.atlas = {}
		self.enqueue = self.start_patch("frappe.enqueue")
		self.start_patch("frappe.db.commit")
		self.notify = self.start_patch(
			"central.infrastructure.doctype.pilot_credential.token_lifetime.notify_operators"
		)
		self.start_patch(
			"central.integrations.pilot_credential.get_client",
			side_effect=lambda server: self.atlas[server.name],
		)
		self.start_patch(
			"central.integrations.pilot_credential.get_remote_server",
			side_effect=lambda server: self.atlas[server.name].get_remote_server(server),
		)
		self.old = self.add("one", age_days=3)

	def start_patch(self, target: str, **options):
		patcher = patch(target, **options)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def set_lifetime(self, days: int) -> None:
		frappe.db.set_single_value("Central Settings", "pilot_token_lifetime_days", days)

	def add(self, name: str, age_days: int, server_status: str = "Running") -> str:
		"""Create a server and its credential, and return the token that the server holds."""
		server = ensure_server(f"lifetime-{name}", self.team, atlas_vm_id=f"vm-{name}")
		token = PilotCredential.mint(self.team, name, server=server, audience_id=name)
		self.update(name, creation=add_to_date(now_datetime(), days=-age_days))
		self.atlas[server] = FakeAtlas(get_metadata(token, name))
		self.set_server_status(name, server_status)
		return token

	def update(self, name: str, **values) -> None:
		frappe.db.set_value(DOCTYPE, name, values)

	def set_server_status(self, name: str, status: str) -> None:
		frappe.db.set_value("Virtual Machine", f"lifetime-{name}", "status", status)
		self.atlas[f"lifetime-{name}"].state = status.lower()

	def server_token(self, name: str = "one") -> str:
		return self.atlas[f"lifetime-{name}"].token

	def get(self, field: str, name: str = "one"):
		return frappe.db.get_value(DOCTYPE, name, field)

	def pass_days(self, days: int, name: str = "one") -> None:
		"""Move every time on the credential back."""
		fields = ("creation", "replaced_at", "waiting_since", "last_attempt_at", "operators_alerted_at")
		for field in fields:
			if value := self.get(field, name):
				self.update(name, **{field: add_to_date(value, days=-days)})

	def sweep(self) -> dict[str, list[str]]:
		"""Run the hourly job, and return the credentials that it queued for each job."""
		self.enqueue.reset_mock()
		token_lifetime.enforce_token_lifetime()
		queued = {}
		for call in self.enqueue.call_args_list:
			queued.setdefault(call.args[0].rpartition(".")[2], []).extend(call.kwargs["credentials"])
		return queued

	def sweep_and_work(self) -> dict[str, list[str]]:
		queued = self.sweep()
		for job, credentials in queued.items():
			getattr(integration, job)(credentials)
		return queued

	def test_the_setting_is_off_by_default(self):
		self.assertEqual(
			frappe.get_meta("Central Settings").get_field("pilot_token_lifetime_days").default, "0"
		)
		self.set_lifetime(0)
		self.assertEqual(self.sweep(), {})
		self.assertIsNone(self.get("last_attempt_at"))

	def test_only_a_token_older_than_the_lifetime_is_queued(self):
		self.add("young", age_days=1)
		self.add("replaced", age_days=30)
		self.update("replaced", replaced_at=add_to_date(now_datetime(), days=-1))
		self.add("revoked", age_days=30)
		self.update("revoked", status="Revoked")
		self.add("terminated", age_days=30, server_status="Terminated")
		self.assertEqual(self.sweep(), {"push_replacements": ["one"]})

	def test_a_run_takes_the_oldest_first_up_to_the_cap(self):
		self.add("older", age_days=9)
		self.add("oldest", age_days=20)
		with patch.object(token_lifetime, "CREDENTIALS_PER_RUN", 2):
			self.assertEqual(self.sweep(), {"push_replacements": ["oldest", "older"]})
			self.assertEqual(self.sweep(), {"push_replacements": ["one"]})

	def test_a_running_server_switches_and_is_replaced_again_after_the_lifetime(self):
		self.sweep_and_work()
		first = self.server_token()
		self.assertIsNotNone(PilotCredential.verify(first))
		self.assertIsNone(PilotCredential.verify(self.old))
		self.assertEqual(self.sweep(), {})

		self.pass_days(3)
		self.sweep_and_work()
		self.assertNotEqual(self.server_token(), first)

	def test_the_old_token_of_a_stopped_server_ends_after_the_wait(self):
		self.set_server_status("one", "Stopped")
		self.sweep_and_work()
		new = self.server_token()
		self.pass_days(1)
		self.assertEqual(self.sweep_and_work(), {})
		self.assertIsNotNone(PilotCredential.verify(self.old))

		self.pass_days(2)
		self.assertEqual(self.sweep_and_work(), {"end_old_tokens": ["one"]})
		self.assertIsNone(PilotCredential.verify(self.old))
		self.assertEqual(self.get("replacement_status"), "Old Token Ended")

		# The server starts and reads the token that Atlas holds.
		self.set_server_status("one", "Running")
		self.assertEqual(self.server_token(), new)
		self.assertIsNotNone(PilotCredential.verify(new))
		self.assertTrue(frappe.local.flags.commit)
		self.assertEqual(self.get("replacement_status"), "Replaced")

	def test_an_unused_token_on_a_stopped_server_is_not_replaced_again(self):
		self.set_server_status("one", "Stopped")
		self.sweep_and_work()
		self.pass_days(3)
		self.sweep_and_work()
		self.pass_days(300)
		self.assertEqual(self.sweep(), {})

		# After one use, the token is exposed again, also when the server already stopped.
		PilotCredential.verify(self.server_token())
		self.assertEqual(self.sweep(), {"push_replacements": ["one"]})

	def test_a_waiting_token_is_not_replaced_again(self):
		self.sweep_and_work()
		self.pass_days(300)
		self.assertNotIn("push_replacements", self.sweep())

	def test_the_old_token_of_a_running_server_never_ends_and_operators_hear_once(self):
		frappe.db.set_single_value("Central Settings", "pilot_token_lifetime_days", 1)
		self.sweep_and_work()
		self.pass_days(1)
		self.assertEqual(self.sweep_and_work(), {})
		# A healthy Pilot can be quiet for a day.
		self.notify.assert_not_called()

		self.pass_days(300)
		self.assertEqual(self.sweep_and_work(), {})
		self.assertEqual(self.sweep_and_work(), {})
		self.notify.assert_called_once()
		self.assertEqual(self.notify.call_args.args[1][0]["subject"], "one")
		self.assertIn("has not used", self.get("replacement_error"))
		self.assertIsNotNone(PilotCredential.verify(self.old))

	def test_a_server_that_atlas_reports_as_running_keeps_its_old_token(self):
		self.set_server_status("one", "Stopped")
		self.sweep_and_work()
		self.pass_days(3)
		self.atlas["lifetime-one"].state = "running"
		self.assertEqual(self.sweep_and_work(), {"end_old_tokens": ["one"]})
		self.assertIsNotNone(PilotCredential.verify(self.old))

	def test_the_old_token_stays_when_atlas_does_not_hold_the_new_one(self):
		self.set_server_status("one", "Stopped")
		self.sweep_and_work()
		self.pass_days(3)
		self.atlas["lifetime-one"].metadata = get_metadata(self.old, "one")
		self.sweep_and_work()
		self.assertIsNotNone(PilotCredential.verify(self.old))
		self.assertTrue(self.get("replacement_error"))

	def test_a_failure_waits_for_the_pause_and_then_runs_again(self):
		self.atlas["lifetime-one"].error = AtlasConnectionError("Atlas is down")
		self.sweep_and_work()
		self.assertEqual(self.get("replacement_status"), "Failed")
		self.assertIsNotNone(PilotCredential.verify(self.old))
		self.assertEqual(self.sweep(), {})

		self.atlas["lifetime-one"].error = None
		self.pass_days(1)
		self.assertEqual(self.sweep_and_work(), {"push_replacements": ["one"]})
		self.assertEqual(self.get("replacement_status"), "Waiting for Server")

	def test_a_failed_credential_goes_behind_the_others(self):
		self.update("one", creation=add_to_date(now_datetime(), days=-90), last_attempt_at=now_datetime())
		self.pass_days(1)
		self.add("next", age_days=5)
		with patch.object(token_lifetime, "CREDENTIALS_PER_RUN", 1):
			self.assertEqual(self.sweep(), {"push_replacements": ["next"]})

	def test_two_runs_at_once_replace_the_token_once(self):
		self.assertEqual(self.sweep(), {"push_replacements": ["one"]})
		self.assertEqual(self.sweep(), {})

		# Both runs queued the credential, and the server used its new token between the two jobs.
		integration.push_replacements(["one"])
		PilotCredential.verify(self.server_token())
		integration.push_replacements(["one"])
		self.assertEqual(self.atlas["lifetime-one"].writes, 1)
		self.assertEqual(self.get("replacement_status"), "Replaced")

	def test_a_late_end_after_the_server_used_the_token_does_nothing(self):
		self.set_server_status("one", "Stopped")
		self.sweep_and_work()
		PilotCredential.verify(self.server_token())
		frappe.get_doc(DOCTYPE, "one").end_old_token(self.server_token())
		self.assertEqual(self.get("replacement_status"), "Replaced")
