from unittest import TestCase
from unittest.mock import MagicMock, Mock, patch

import frappe
from frappe.utils import add_days, getdate, now_datetime, nowdate

from central.integrations.object_storage import BucketInteractions
from central.signups import backup, trial
from central.tests.test_trial_lifecycle import TrialOnAMachine


class TestTrialBackup(TrialOnAMachine):
	def setUp(self):
		super().setUp()
		self.bucket = Mock()
		self.enterContext(patch.object(backup.TrialBackup, "get_bucket", return_value=self.bucket))

	def ended(self, **values):
		self.site().db_set(
			{"trial_state": "Ended", "trial_ends_on": nowdate(), "trial_site_closed": 1, **values}
		)
		return backup.TrialBackup(trial.Trial(self.site()))

	def deleted(self, backup_deletes_on, taken=True):
		self.site().db_set(
			{
				"trial_state": "Deleted",
				"trial_backup_deletes_on": backup_deletes_on,
				"trial_backup_taken_on": now_datetime() if taken else None,
			}
		)

	def test_keep_copies_the_newest_backup_and_only_the_keys_of_the_site_config(self):
		latest = {
			"timestamp": "20261212_010000",
			"created_at": now_datetime().isoformat(),
			"files": [
				{"file_id": "database.sql.gz", "kind": "database"},
				{"file_id": "site_config.json", "kind": "site_config"},
			],
		}
		database = MagicMock(iter_content=Mock(return_value=[b"rows"]))
		config = MagicMock(json=Mock(return_value={"encryption_key": "key", "db_password": "secret"}))
		uploaded = {}

		def put(url, data, **kwargs):
			uploaded[url] = data.read()
			return Mock()

		self.bucket.get_upload_url.side_effect = lambda key, content_type: key
		with (
			patch.object(trial.Trial, "get_latest_backup", return_value=latest),
			patch.object(trial.Trial, "open_backup_file", side_effect=[({}, database), ({}, config)]),
			patch("central.signups.backup.requests.put", side_effect=put),
		):
			self.ended().keep()

		folder = f"sites/{trial.Trial(self.site()).address}/backups/20261212_010000"
		self.assertEqual(uploaded[f"{folder}/database.sql.gz"], b"rows")
		self.assertNotIn(b"secret", uploaded[f"{folder}/site_config.json"])
		self.assertIn(b"encryption_key", uploaded[f"{folder}/site_config.json"])
		self.assertIsNotNone(self.site().trial_backup_taken_on)

	def test_keep_asks_pilot_for_a_backup_when_none_is_newer_than_the_trial_end(self):
		old = {"timestamp": "old", "created_at": add_days(nowdate(), -3), "files": []}
		with (
			patch.object(trial.Trial, "get_latest_backup", return_value=old),
			patch.object(trial.Trial, "take_backup") as take_backup,
		):
			self.ended().keep()

		take_backup.assert_called_once()
		self.assertIsNone(self.site().trial_backup_taken_on)

	def test_a_trial_the_customer_deleted_frees_its_backup_today(self):
		self.ended(trial_deletes_on=add_days(nowdate(), 5), trial_backup_taken_on=now_datetime())
		self.server.db_set("status", "Terminated")

		frappe.get_doc("Virtual Machine", self.server.name).close_trial()

		self.assertEqual(getdate(self.site().trial_backup_deletes_on), getdate(nowdate()))

	def test_the_daily_job_deletes_only_expired_backups(self):
		self.deleted(nowdate())
		backup.delete_expired_backups()
		self.bucket.delete_bucket.assert_called_once()
		self.assertIsNone(self.site().trial_backup_taken_on)

		self.bucket.reset_mock()
		self.deleted(add_days(nowdate(), 1))
		backup.delete_expired_backups()
		self.bucket.delete_bucket.assert_not_called()

	def test_keep_longer_extends_from_the_later_date(self):
		self.deleted(add_days(nowdate(), 10))

		self.site().keep_trial_backup_longer(5)

		self.assertEqual(getdate(self.site().trial_backup_deletes_on), getdate(add_days(nowdate(), 15)))

	def test_delete_now_frees_the_address_and_deletes_the_bucket(self):
		self.deleted(add_days(nowdate(), 10))

		with patch(
			"central.infrastructure.doctype.site_domain.site_domain.SiteDomain.apply_site_routes"
		) as apply:
			self.site().delete_trial_backup()

		self.bucket.delete_bucket.assert_called_once()
		apply.assert_called_once()
		self.assertEqual(getdate(self.site().trial_backup_deletes_on), getdate(nowdate()))

	def test_delete_now_refuses_a_trial_that_is_not_deleted(self):
		self.ended()
		with self.assertRaises(frappe.ValidationError):
			self.site().delete_trial_backup()


class TestBucketDelete(TestCase):
	def test_delete_bucket_empties_it_a_page_at_a_time_first(self):
		with patch("central.integrations.object_storage.ObjectStorageClient.from_region") as from_region:
			bucket = BucketInteractions("region", "bucket", "https://storage")
		pages = [{"Contents": [{"Key": "a"}, {"Key": "b"}]}, {"Contents": [{"Key": "c"}]}, {}]

		with (
			patch.object(bucket, "_list", side_effect=pages),
			patch.object(bucket, "delete_objects") as delete_objects,
		):
			bucket.delete_bucket()

		self.assertEqual([call.args[0] for call in delete_objects.call_args_list], [["a", "b"], ["c"]])
		from_region.return_value.delete_bucket.assert_called_once_with("bucket")
