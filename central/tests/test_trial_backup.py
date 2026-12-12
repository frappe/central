from unittest import TestCase
from unittest.mock import Mock, patch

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

	def test_keep_gives_the_server_its_bucket_and_asks_pilot_for_a_backup(self):
		bucket = {"bucket": "name", "access_key": "key"}
		with (
			patch.object(backup.TrialBackup, "has_backup", return_value=False),
			patch("central.integrations.pilot.create_bundled_bucket", return_value=bucket) as create,
			patch("central.integrations.pilot.write_pilot_when_awake") as write,
			patch.object(trial.Trial, "take_backup") as take_backup,
		):
			self.ended().keep()
			self.ended().keep()

		create.assert_called_once_with(self.server.team, self.server.region, self.server.name)
		write.assert_called_once_with(self.server.name, "PATCH", "/api/v1/settings", {"s3": bucket})
		take_backup.assert_called_once()
		self.assertIsNotNone(self.site().trial_backup_taken_on)

	def test_a_retry_counts_a_backup_that_pilot_uploaded_after_an_earlier_failure(self):
		with (
			patch.object(backup.TrialBackup, "has_backup", return_value=True),
			patch("central.integrations.pilot.create_bundled_bucket") as create,
			patch.object(trial.Trial, "take_backup") as take_backup,
		):
			self.ended().keep()

		create.assert_not_called()
		take_backup.assert_not_called()
		self.assertIsNotNone(self.site().trial_backup_taken_on)

	def test_a_failed_keep_leaves_the_reason_on_the_site_and_an_error_log(self):
		self.ended()
		with (
			patch.object(backup.TrialBackup, "has_backup", return_value=False),
			patch("central.integrations.pilot.create_bundled_bucket", side_effect=RuntimeError("cargo down")),
			patch.object(frappe.db, "rollback"),
			patch.object(frappe, "log_error") as log_error,
		):
			backup.keep_backup(self.site().name)

		self.assertIn("could not keep", self.site().trial_error)
		self.assertIsNone(self.site().trial_backup_taken_on)
		log_error.assert_called_once_with(
			title="Trial backup keep failed", reference_doctype="Site", reference_name=self.site().name
		)

	def test_keep_backup_now_queues_the_job(self):
		self.ended()
		with patch.object(trial.Trial, "enqueue_job") as enqueue_job:
			self.site().keep_trial_backup()

		enqueue_job.assert_called_once_with(backup.keep_backup, "trial-keep-backup")

	def test_conversion_deletes_the_bucket_and_takes_it_out_of_pilot_once(self):
		kept = self.ended(trial_backup_taken_on=now_datetime())
		with patch("central.integrations.pilot.write_pilot_when_awake") as write:
			kept.discard_on_conversion()
			backup.TrialBackup(trial.Trial(self.site())).discard_on_conversion()

		self.bucket.delete_bucket.assert_called_once()
		write.assert_called_once_with(
			self.server.name, "PATCH", "/api/v1/settings", {"s3": {"disconnect": True}}
		)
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
