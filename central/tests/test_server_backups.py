from unittest.mock import Mock, patch

import frappe
from frappe.tests import IntegrationTestCase

from central.api.server_backups import delete_backups, get_backup_url, list_backups
from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine
from central.integrations.object_storage import ObjectStorageNotFound
from central.tests.test_iam import ensure_user
from central.tests.utils import ensure_atlas_instance

ENDPOINT = "https://s3.example.test"
LISTING = b"""<?xml version="1.0" encoding="UTF-8"?>
<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
  <Contents><Key>sites/a.test/backups/20261201/010000/db.sql.gz</Key><Size>2048</Size>
    <LastModified>2026-12-01T01:00:00.000Z</LastModified><ETag>"e1"</ETag></Contents>
  <CommonPrefixes><Prefix>sites/a.test/backups_metadata/</Prefix></CommonPrefixes>
  <IsTruncated>true</IsTruncated><NextContinuationToken>next</NextContinuationToken>
</ListBucketResult>"""
DELETED = b'<DeleteResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"/>'


def answer(content: bytes, status: int = 200) -> Mock:
	return Mock(status_code=status, headers={}, content=content)


class TestServerBackups(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.db.rollback)
		self.enterContext(patch("frappe.db.commit"))
		self.enterContext(patch.object(VirtualMachine, "sync_subscription_on_status_change"))

		self.developer = ensure_user("backups.developer@example.test")
		self.viewer = ensure_user("backups.viewer@example.test")
		self.team = self._team("Backups A", {self.developer: "Developer", self.viewer: "Viewer"})
		self.other_team = self._team("Backups B", {self.developer: "Developer"})
		self.server = frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": "backups-" + frappe.generate_hash(length=8),
				"team": self.team,
				"atlas_vm_id": "vm-backups",
				"region": ensure_atlas_instance("test-backups"),
				"status": "Terminated",
			}
		).insert()

		self.cargo = Mock()
		self.cargo.get_signed_url.side_effect = lambda name, endpoint, operation, params: (
			f"{endpoint}/{name}?{operation}"
		)
		client = self.enterContext(patch("central.integrations.object_storage.ObjectStorageClient"))
		client.from_region.return_value = self.cargo
		self.enterContext(
			patch(
				"central.infrastructure.doctype.virtual_machine.virtual_machine.get_storage_endpoint_url",
				return_value=ENDPOINT,
			)
		)
		self.s3 = self.enterContext(patch("central.integrations.object_storage.requests.request"))
		self.s3.return_value = answer(LISTING)

	def _team(self, name: str, roles: dict[str, str]) -> str:
		members = [{"user": user, "role": role, "status": "Active"} for user, role in roles.items()]
		team = frappe.get_doc(
			{"doctype": "Team", "team_name": name, "owner_user": "Administrator", "members": members}
		)

		return team.insert().name

	@property
	def bucket(self) -> str:
		tenant = frappe.db.get_value("Team", self.team, "tenant_id")
		return f"{tenant}-{self.server.region.casefold()}-{self.server.name}"

	def test_a_terminated_server_lists_its_backup_bucket(self):
		frappe.set_user(self.developer)

		page = list_backups(self.team, self.server.name, prefix="sites/a.test/").model_dump()

		self.assertTrue(page["has_bucket"])
		self.assertEqual(page["folders"], ["sites/a.test/backups_metadata/"])
		self.assertEqual(page["next_offset"], "next")
		(item,) = page["objects"]
		self.assertEqual(
			(item["key"], item["size_bytes"], item["etag"]),
			(
				"sites/a.test/backups/20261201/010000/db.sql.gz",
				2048,
				"e1",
			),
		)
		name, endpoint, operation, params = self.cargo.get_signed_url.call_args.args
		self.assertEqual((name, endpoint, operation), (self.bucket, ENDPOINT, "list_objects_v2"))
		self.assertEqual(params["Prefix"], "sites/a.test/")

	def test_a_server_without_a_backup_bucket_says_so(self):
		self.cargo.get_signed_url.side_effect = ObjectStorageNotFound("gone")
		frappe.set_user(self.developer)

		page = list_backups(self.team, self.server.name).model_dump()

		self.assertEqual((page["has_bucket"], page["objects"], page["folders"]), (False, [], []))

	def test_a_download_link_is_signed_for_a_backup_file(self):
		key = "sites/a.test/backups/20261201/010000/db.sql.gz"
		frappe.set_user(self.developer)

		link = get_backup_url(self.team, self.server.name, key=key).model_dump()

		self.assertEqual(link["url"], f"{ENDPOINT}/{self.bucket}?get_object")
		self.assertEqual(self.cargo.get_signed_url.call_args.args[3], {"Key": key})

	def test_deleting_backups_sends_one_batch(self):
		self.s3.return_value = answer(DELETED)
		frappe.set_user(self.developer)

		result = delete_backups(self.team, self.server.name, keys=["sites/a.test/db.sql.gz"]).model_dump()

		self.assertEqual(result, {"deleted": 1})
		self.assertEqual(self.s3.call_args.args, ("post", f"{ENDPOINT}/{self.bucket}?delete_objects"))

	def test_a_live_server_keeps_its_backups_out_of_reach(self):
		self.server.db_set("status", "Running")
		frappe.set_user(self.developer)

		with self.assertRaisesRegex(frappe.ValidationError, "once the server is terminated"):
			list_backups(self.team, self.server.name).model_dump()

		self.cargo.get_signed_url.assert_not_called()

	def test_backups_need_server_snapshot_on_the_servers_team(self):
		calls = {
			"viewer": lambda: (
				frappe.set_user(self.viewer),
				list_backups(self.team, self.server.name).model_dump(),
			),
			"other team": lambda: (
				frappe.set_user(self.developer),
				get_backup_url(self.other_team, self.server.name, key="a").model_dump(),
			),
		}
		for name, call in calls.items():
			with self.subTest(name), self.assertRaises((frappe.PermissionError, frappe.DoesNotExistError)):
				call()

		self.cargo.get_signed_url.assert_not_called()
