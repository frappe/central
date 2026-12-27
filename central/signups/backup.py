import frappe
import requests
from frappe import _
from frappe.utils import add_days, getdate, now_datetime, nowdate

from central.integrations.object_storage import BucketInteractions, ObjectStorageNotFound
from central.services.doctype.team_service.team_service import (
	get_server_bucket_name,
	get_storage_endpoint_url,
)


class TrialBackup:
	"""The backup of an ended trial's site in the server's backup bucket. Pilot uploads it there itself,
	as it does a paid plan's offsite backups. The bucket outlives the server, so the team can download
	the data from the Backups tab of the terminated server until Backup Deletes On."""

	def __init__(self, trial):
		self.trial = trial
		self.site = trial.site

	@property
	def is_kept(self) -> bool:
		"""Whether the server has its bucket and Pilot was asked for the backup."""
		return bool(self.site.trial_backup_taken_on)

	def keep(self) -> None:
		"""Give the server its backup bucket through Pilot's settings, as a paid plan does, then ask Pilot
		for a backup, which Pilot uploads to that bucket."""
		from central.integrations.pilot import create_bundled_bucket, write_pilot_when_awake
		from central.integrations.servers import start_server

		if self.is_kept:
			return

		# An earlier attempt can fail after Pilot uploaded the backup, and Cargo refuses to replace a
		# bucket that holds objects, so that backup counts as kept.
		if self.has_backup():
			self.site.db_set({"trial_backup_taken_on": now_datetime(), "trial_error": None})
			return

		# A stopped server does not wake for a request, so it starts first.
		if self.trial.is_server_held_stopped():
			start_server(self.site.server)

		server = frappe.db.get_value("Virtual Machine", self.site.server, ["team", "region"], as_dict=True)
		bucket = create_bundled_bucket(server.team, server.region, self.site.server)
		write_pilot_when_awake(self.site.server, "PATCH", "/api/v1/settings", {"s3": bucket})
		self.trial.take_backup()
		self.site.db_set({"trial_backup_taken_on": now_datetime(), "trial_error": None})

	def has_backup(self) -> bool:
		"""Whether Pilot uploaded a backup to the bucket."""
		try:
			return bool(self.get_bucket().fetch_objects("sites/", limit=1)["folders"])
		except ObjectStorageNotFound:
			return False

	def open_file(
		self,
		timestamp: str,
		file_id: str,
		resume: dict[str, str] | None = None,
		maximum_bytes: int | None = None,
	) -> requests.Response:
		"""One file of a backup in the bucket. `resume` and `maximum_bytes` work as in
		`BucketInteractions.open_object`."""
		bucket = self.get_bucket()
		# Pilot files a backup under the name its site has, which a rename changes.
		for site_name in self.site.get_pilot_site_names():
			key = f"sites/{site_name}/backups/{timestamp.replace('_', '/')}/{file_id}"
			try:
				return bucket.open_object(key, resume, maximum_bytes)
			except ObjectStorageNotFound:
				continue

		frappe.throw(_("This backup is not available. Take a new backup."), frappe.DoesNotExistError)

	def get_bucket(self) -> BucketInteractions:
		"""The server's backup bucket."""
		server = frappe.db.get_value("Virtual Machine", self.site.server, ["team", "region"], as_dict=True)
		name = get_server_bucket_name(server.team, server.region, self.site.server)
		return BucketInteractions(server.region, name, get_storage_endpoint_url(server.region))

	def delete(self) -> None:
		"""Delete the kept backup and its bucket. Safe to repeat."""
		self.get_bucket().delete_bucket()
		self.site.db_set("trial_backup_taken_on", None)

	def discard_on_conversion(self) -> None:
		"""A kept site needs no trial backup, and its paid plan may bundle a bucket of the same name, so
		Central deletes the bucket and takes it out of Pilot's settings. A failure must not stop the
		conversion, so it stays on the Site for the operator."""
		from central.integrations.pilot import write_pilot_when_awake

		if not self.is_kept:
			return

		try:
			self.delete()
			write_pilot_when_awake(
				self.site.server, "PATCH", "/api/v1/settings", {"s3": {"disconnect": True}}
			)
		# The conversion goes on: the paid plan's bucket attach reports its own failure.
		except Exception:
			self.site.log_error(title="Trial backup delete failed")

	def keep_longer(self, days: int) -> None:
		"""Operator action: keep the backup `days` more from today or from Backup Deletes On,
		whichever is later."""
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
	"""Background job: see `TrialBackup.keep`. A failure stays on the Site as Trial Error and in an
	Error Log titled "Trial backup keep failed", and the daily job tries again while the trial is Ended."""
	from central.signups.trial import Trial

	trial = Trial.load(site)
	try:
		TrialBackup(trial).keep()
	# This worker boundary keeps the reason where the operator looks.
	except Exception:
		frappe.db.rollback()
		trial.record_error(
			_("Central could not keep this trial's backup. It retries tomorrow."), "Trial backup keep failed"
		)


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
