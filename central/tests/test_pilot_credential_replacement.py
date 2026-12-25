import json
from copy import deepcopy
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.password import get_decrypted_password

from central.errors import AtlasRejected, AtlasRequestUncertain
from central.infrastructure.doctype.pilot_credential.pilot_credential import (
	PilotCredential,
	replace_credentials,
)
from central.integrations.pilot_credential import push_replacements
from central.tests.test_iam import ensure_user
from central.tests.utils import ensure_server

DOCTYPE = "Pilot Credential"


def get_metadata(token: str, audience: str) -> dict[str, str]:
	return {
		"central_action_id": "action-1",
		"pilot-central": json.dumps(
			{
				"central_endpoint": "https://central.example.test",
				"central_auth_token": token,
				"jwks_url": "https://central.example.test/jwks",
				"jwks_audience_id": audience,
				"initial_jwks_cache": {"keys": [{"kid": "one"}]},
			}
		),
		"pilot-config": json.dumps({"s3": {"secret_key": "bucket-secret"}}),
		"environment": "production",
	}


class FakeAtlas:
	"""Holds one server's metadata as Atlas does: each write replaces the whole map."""

	def __init__(self, metadata: dict):
		self.metadata = metadata
		self.writes = 0
		self.error = None
		self.before_write = None
		self.state = "running"

	def get_remote_server(self, server) -> dict:
		return {
			"id": server.atlas_vm_id,
			"current_state": self.state,
			"guest": {"metadata": deepcopy(self.metadata)},
		}

	def replace_vm_metadata(self, name: str, metadata: dict) -> dict:
		if self.before_write:
			self.before_write()
		if self.error:
			raise self.error
		self.metadata = deepcopy(metadata)
		self.writes += 1
		return {}

	@property
	def token(self) -> str:
		return json.loads(self.metadata["pilot-central"])["central_auth_token"]


class TestPilotCredentialReplacement(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.db.rollback)
		self.addCleanup(frappe.local.flags.pop, "commit", None)
		self.team = (
			frappe.get_doc({"doctype": "Team", "team_name": "Replacement", "owner_user": "Administrator"})
			.insert()
			.name
		)
		self.server = ensure_server("replacement-vm", self.team, atlas_vm_id="vm-00009")
		self.name = "pilot-" + frappe.generate_hash(length=8)
		self.old = PilotCredential.mint(self.team, self.name, server=self.server, audience_id=self.name)
		self.atlas = FakeAtlas(get_metadata(self.old, self.name))
		self.start_patch("central.integrations.pilot_credential.get_client", return_value=self.atlas)
		self.start_patch(
			"central.integrations.pilot_credential.get_remote_server",
			side_effect=self.atlas.get_remote_server,
		)
		self.commit = self.start_patch("frappe.db.commit")

	def start_patch(self, target: str, **options):
		patcher = patch(target, **options)
		self.addCleanup(patcher.stop)
		return patcher.start()

	@property
	def credential(self) -> PilotCredential:
		return frappe.get_doc(DOCTYPE, self.name)

	def request(self) -> None:
		with patch("frappe.enqueue") as enqueue:
			self.credential.replace_from_desk()
		self.assertEqual(enqueue.call_args.kwargs["credentials"], [self.name])

	def replace(self) -> None:
		self.request()
		push_replacements([self.name])

	def test_both_tokens_work_until_the_server_uses_the_new_one(self):
		self.replace()
		new = self.atlas.token
		self.assertNotEqual(new, self.old)
		self.assertEqual(self.credential.replacement_status, "Waiting for Server")

		self.assertIsNotNone(PilotCredential.verify(self.old))
		self.assertEqual(self.credential.replacement_status, "Waiting for Server")

		self.assertEqual(PilotCredential.verify(new).name, self.name)
		self.assertTrue(frappe.local.flags.commit)
		self.assertIsNone(PilotCredential.verify(self.old))
		self.assertIsNotNone(PilotCredential.verify(new))
		self.assertEqual(self.credential.replacement_status, "Replaced")
		self.assertIsNotNone(self.credential.replaced_at)
		self.assertIsNone(self.stored_pending_token())

	def stored_pending_token(self) -> str | None:
		return get_decrypted_password(DOCTYPE, self.name, "pending_token", raise_exception=False)

	def test_only_the_token_changes_in_the_metadata(self):
		before = deepcopy(self.atlas.metadata)
		self.replace()

		before["pilot-central"] = before["pilot-central"].replace(self.old, self.atlas.token)
		self.assertEqual(self.atlas.metadata, before)

	def test_central_commits_the_new_token_before_the_server_gets_it(self):
		self.atlas.before_write = lambda: self.assertTrue(self.commit.called)
		self.replace()
		self.assertEqual(self.atlas.writes, 1)

	def test_a_refused_push_keeps_the_old_token_and_hides_tokens_in_the_error(self):
		self.atlas.error = AtlasRejected(f"The VM is migrating {self.old}")
		self.replace()

		self.assertEqual(self.credential.replacement_status, "Failed")
		self.assertIn("migrating", self.credential.replacement_error)
		self.assertNotIn(self.old, self.credential.replacement_error)
		self.assertIsNotNone(PilotCredential.verify(self.old))

	def test_an_unexpected_error_is_recorded_without_a_log(self):
		self.atlas.error = RuntimeError(self.old)
		with patch("frappe.log_error") as log_error:
			self.replace()

		log_error.assert_not_called()
		self.assertIn("RuntimeError", self.credential.replacement_error)
		self.assertNotIn(self.old, self.credential.replacement_error)

	def test_a_repeat_after_a_lost_reply_sends_the_same_token(self):
		self.atlas.error = AtlasRequestUncertain("No reply")
		self.replace()
		pending = self.credential.pending_token_hash

		self.atlas.error = None
		self.replace()
		self.assertEqual(PilotCredential._hash(self.atlas.token), pending)

		# The server already holds the pending token, so a third run writes nothing.
		self.replace()
		self.assertEqual(self.atlas.writes, 1)
		self.assertEqual(self.credential.replacement_status, "Waiting for Server")

	def test_two_runs_at_once_send_one_token(self):
		self.request()
		self.atlas.before_write = self.run_second_push
		push_replacements([self.name])

		self.assertEqual(self.second_token, self.atlas.token)
		self.assertIsNotNone(PilotCredential.verify(self.atlas.token))

	def run_second_push(self) -> None:
		self.atlas.before_write = None
		push_replacements([self.name])
		self.second_token = self.atlas.token

	def test_a_run_that_read_a_replaced_token_does_not_write(self):
		credential = self.credential
		self.replace()
		PilotCredential.verify(self.atlas.token)
		with self.assertRaises(frappe.ValidationError):
			credential.get_replacement_token(self.old)

	def test_the_second_first_use_finds_the_switch_done(self):
		self.replace()
		new = self.atlas.token
		stale = self.credential
		PilotCredential.verify(new)
		get_doc = frappe.get_doc
		documents = iter([stale])
		with patch("frappe.get_doc", side_effect=lambda *a, **k: next(documents, None) or get_doc(*a, **k)):
			self.assertIsNotNone(PilotCredential.verify(new))

	def test_a_server_that_switched_during_the_push_stays_replaced(self):
		self.request()
		credential = self.credential
		token = credential.get_replacement_token(self.old)
		PilotCredential.verify(token)
		credential.record_replacement_placed(token)
		credential.record_replacement_error("Late error")
		self.assertEqual(self.credential.replacement_status, "Replaced")
		self.assertIsNone(self.credential.replacement_error)

	def test_a_revoked_credential_gets_no_token_and_refuses_both(self):
		self.replace()
		new = self.atlas.token
		self.credential.revoke()
		self.assertIsNone(PilotCredential.verify(self.old))
		self.assertIsNone(PilotCredential.verify(new))
		self.assertRaises(frappe.ValidationError, self.credential.replace_from_desk)

	def test_a_credential_revoked_after_the_request_is_not_pushed(self):
		self.request()
		self.credential.revoke()
		push_replacements([self.name])
		self.assertEqual(self.atlas.writes, 0)
		self.assertEqual(self.credential.replacement_status, "Failed")

	def test_incomplete_metadata_is_never_written_back(self):
		complete = self.atlas.metadata
		cases = {
			"no metadata": {},
			"key names only": list(complete),
			"hidden value": complete | {"pilot-config": '{"s3": {"secret_key": "****"}}'},
			"masked value": complete | {"environment": "[REDACTED]"},
			"short value": complete | {"pilot-config": complete["pilot-config"][:-3]},
			"empty value": complete | {"pilot-config": ""},
			"short token": complete
			| {"pilot-central": complete["pilot-central"].replace(self.old, self.old[:20])},
			"unknown token": complete
			| {"pilot-central": complete["pilot-central"].replace(self.old, "a" * 48)},
		}
		for label, metadata in cases.items():
			with self.subTest(label):
				self.atlas.metadata = metadata
				self.replace()
				self.assertEqual(self.atlas.writes, 0)
				self.assertEqual(self.credential.replacement_status, "Failed")
				self.assertTrue(self.credential.replacement_error)
				self.assertIsNotNone(PilotCredential.verify(self.old))

	def test_an_operator_ends_the_old_token_only_when_the_new_one_is_in_place(self):
		self.assertRaises(frappe.ValidationError, self.credential.end_old_token_from_desk)
		self.replace()
		self.credential.end_old_token_from_desk()
		self.assertIsNone(PilotCredential.verify(self.old))
		self.assertIsNotNone(PilotCredential.verify(self.atlas.token))

	def test_a_new_enrolment_drops_the_pending_token(self):
		self.replace()
		pending = self.atlas.token
		enrolled = PilotCredential.issue_for(self.team, self.name, self.name)
		self.assertIsNone(PilotCredential.verify(pending))
		self.assertIsNotNone(PilotCredential.verify(enrolled))
		self.assertIsNone(self.stored_pending_token())

	def test_no_version_or_comment_holds_a_token(self):
		self.replace()
		new = self.atlas.token
		PilotCredential.verify(new)
		filters = {"ref_doctype": DOCTYPE, "docname": self.name}
		rows = frappe.get_all("Version", filters=filters, pluck="data")
		rows += frappe.get_all("Comment", filters={"reference_name": self.name}, pluck="content")
		self.assertTrue(rows)
		for row in rows:
			self.assertNotIn(self.old, row)
			self.assertNotIn(new, row)

	def test_a_team_is_replaced_in_batches_and_a_missing_server_is_named(self):
		module = "central.infrastructure.doctype.pilot_credential.pilot_credential"
		PilotCredential.mint(self.team, f"{self.name}-2", server=self.server)
		with patch("frappe.enqueue") as enqueue, patch(f"{module}.REPLACEMENT_BATCH_SIZE", 1):
			self.assertEqual(replace_credentials(team=self.team), {"queued": 2, "skipped": []})
			self.assertEqual(enqueue.call_count, 2)
			result = replace_credentials(servers=[self.server, "absent"])
		self.assertEqual(result, {"queued": 2, "skipped": ["absent"]})
		self.assertRaises(frappe.ValidationError, replace_credentials)

	def test_only_a_system_manager_replaces_a_token(self):
		credential = self.credential
		frappe.set_user(ensure_user("replacement.member@example.test"))
		self.assertRaises(frappe.PermissionError, credential.replace_from_desk)
		self.assertRaises(frappe.PermissionError, credential.end_old_token_from_desk)
		self.assertRaises(frappe.PermissionError, replace_credentials, team=self.team)
