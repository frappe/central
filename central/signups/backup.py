import json
import tempfile

import frappe
import requests
from frappe import _
from frappe.utils import add_days, getdate, now_datetime, nowdate

from central.integrations.object_storage import BucketInteractions, ObjectStorageClient, ObjectStorageNotFound
from central.services.doctype.team_service.team_service import (
	get_server_bucket_name,
	get_storage_endpoint_url,
)


class TrialBackup:
	"""The backup of an ended trial's site that Central keeps in the server's backup bucket. The bucket
	outlives the server, so the team can download the data from the Backups tab of the terminated
	server until Backup Deletes On. Central copies the files from Pilot, so Pilot's own backup
	settings do not change."""

	def __init__(self, trial):
		self.trial = trial
		self.site = trial.site

	@property
	def is_kept(self) -> bool:
		return bool(self.site.trial_backup_taken_on)

	def keep(self) -> None:
		"""Copy the newest backup taken since the trial ended into the bucket. When there is none, ask
		Pilot for one, and the daily job copies it on its next run."""
		if self.is_kept:
			return

		# A stopped server answers nothing, so the backup asked for here also starts it.
		if self.trial.is_server_held_stopped():
			self.trial.take_backup()
			return

		backup = self.trial.get_latest_backup()
		if not backup or getdate(backup["created_at"]) < getdate(self.site.trial_ends_on):
			self.trial.take_backup()
			return

		bucket = self.get_bucket(create=True)
		for file in backup["files"]:
			self.copy_file(bucket, backup["timestamp"], file)
		self.site.db_set("trial_backup_taken_on", now_datetime())

	def copy_file(self, bucket: BucketInteractions, timestamp: str, file: dict) -> None:
		"""Copy one file through a spool file, because a signed upload needs the length up front. The
		site config keeps only the keys that a restore needs, as the console download does."""
		from central.signups.trial import get_encryption_keys

		_file, upstream = self.trial.open_backup_file(timestamp, file["file_id"])
		with upstream, tempfile.TemporaryFile() as spool:
			upstream.raise_for_status()
			if file["kind"] == "site_config":
				spool.write(json.dumps(get_encryption_keys(upstream.json()), indent=1).encode())
			else:
				for chunk in upstream.iter_content(1024 * 1024):
					spool.write(chunk)
			spool.seek(0)

			# The same layout as the offsite backups that the Backups tab describes.
			key = f"sites/{self.trial.address}/backups/{timestamp}/{file['file_id']}"
			content_type = "application/octet-stream"
			response = requests.put(
				bucket.get_upload_url(key, content_type),
				data=spool,
				headers={"Content-Type": content_type},
				timeout=(5, 300),
			)
			response.raise_for_status()

	def get_bucket(self, create: bool = False) -> BucketInteractions:
		"""The server's backup bucket. With `create`, Central creates it when it does not exist."""
		server = frappe.db.get_value("Virtual Machine", self.site.server, ["team", "region"], as_dict=True)
		name = get_server_bucket_name(server.team, server.region, self.site.server)
		if create:
			client = ObjectStorageClient.from_region(server.region)
			try:
				client.get_usage(name)
			except ObjectStorageNotFound:
				client.create_bucket(
					name, tags={"team": server.team, "server": self.site.server, "trial": "1"}
				)

		return BucketInteractions(server.region, name, get_storage_endpoint_url(server.region))

	def delete(self) -> None:
		"""Delete the kept backup and its bucket. Safe to repeat."""
		self.get_bucket().delete_bucket()
		self.site.db_set("trial_backup_taken_on", None)

	def discard_on_conversion(self) -> None:
		"""A kept site needs no trial backup, and its paid plan may bundle a bucket of the same name.
		A failure must not stop the conversion, so it stays on the Site for the operator."""
		if not self.is_kept:
			return

		try:
			self.delete()
		# The conversion goes on: the paid plan's bucket attach reports its own failure.
		except Exception:
			self.site.log_error(title="Trial backup delete failed")

	def keep_longer(self, days: int) -> None:
		"""Operator action: keep the backup, and the held address, `days` more from today or from
		Backup Deletes On, whichever is later."""
		if days <= 0:
			frappe.throw(_("Enter a positive number of days."))
		if not self.site.trial_backup_deletes_on:
			frappe.throw(_("This site has no kept backup."))

		start = max(getdate(self.site.trial_backup_deletes_on), getdate(nowdate()))
		self.site.db_set("trial_backup_deletes_on", add_days(start, days))

	def delete_now(self) -> None:
		"""Operator action, for a customer who asks: delete the kept backup today and free the address."""
		from central.infrastructure.doctype.site_domain.site_domain import SiteDomain

		if self.site.trial_state != "Deleted":
			frappe.throw(_("Only a deleted trial's kept backup can be deleted here."))

		self.site.db_set("trial_backup_deletes_on", nowdate())
		if self.is_kept:
			self.delete()
		SiteDomain.apply_site_routes(self.site.name)


def keep_backup(site: str) -> None:
	"""Background job: see `TrialBackup.keep`. A failure stays on the Site, and the daily job tries
	again while the trial is Ended."""
	from central.signups.trial import Trial

	trial = Trial.load(site)
	try:
		TrialBackup(trial).keep()
	# This worker boundary keeps the reason where the operator looks.
	except Exception:
		frappe.db.rollback()
		trial.site.log_error(title="Trial backup keep failed")


def delete_expired_backups() -> None:
	"""Daily: delete the kept backup of each deleted trial on its Backup Deletes On."""
	from central.signups.trial import Trial

	for name in frappe.get_all(
		"Site",
		filters={
			"trial_state": "Deleted",
			"trial_backup_taken_on": ["is", "set"],
			"trial_backup_deletes_on": ["<=", nowdate()],
		},
		pluck="name",
	):
		try:
			TrialBackup(Trial.load(name)).delete()
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep each site's delete if a later one fails
		except Exception:
			frappe.db.rollback()
			frappe.get_doc("Site", name).log_error(title="Trial backup delete failed")
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- leave the reason where the operator looks
