from __future__ import annotations

from typing import TYPE_CHECKING

import frappe

from central.integrations.object_storage import ObjectStorageClient, ObjectStorageNotFound
from central.services.doctype.service.service import STORAGE_SERVICE
from central.services.doctype.team_service.team_service import (
	get_server_bucket_name,
	get_storage_endpoint_url,
)

if TYPE_CHECKING:
	from central.infrastructure.doctype.virtual_machine.virtual_machine import VirtualMachine

SERVERS_PER_RUN = 100


class BackupKey:
	"""The key that a server's Pilot uploads offsite backups with. It works only while the server is
	live, its billing is not paused and its team is Active. Cargo cannot pause a key, so a new one
	that stays in Cargo replaces it. The bucket and its backups stay."""

	def __init__(self, server: VirtualMachine):
		self.server = server

	@classmethod
	def queue_replacement(cls, **filters) -> None:
		"""Mark the matching servers Replacing and queue a job for each. The mark stays until Cargo
		answers, so the scheduler repeats a lost or failed job."""
		for name in frappe.get_all("Virtual Machine", filters=filters, pluck="name"):
			frappe.db.set_value(
				"Virtual Machine", name, "backup_key_state", "Replacing", update_modified=False
			)
			enqueue_settle(name)

	def settle(self) -> None:
		"""One try at the change the key waits for. Safe to repeat: each try replaces the key the
		bucket has at that time."""
		try:
			if self.is_withheld():
				self.withhold()
			elif self.server.backup_key_state and self.server.status == "Running":
				self.restore()
		# This job is the worker boundary, so the failure stays on the server for the operator.
		except Exception as error:
			self.record_failure(str(error) or type(error).__name__)

	def is_withheld(self, for_update: bool = False) -> bool:
		"""Whether nobody outside Cargo may hold a working key."""
		team_status = frappe.db.get_value("Team", self.server.team, "status", for_update=for_update)

		return (
			self.server.status == "Terminated"
			or team_status != "Active"
			or self.is_billing_paused(for_update)
		)

	def is_billing_paused(self, for_update: bool = False) -> bool:
		"""Whether the server's billing is paused. Nothing then bills what its bucket holds."""
		from central.billing.catalog.subscriptions import latest_segment_by_subscription

		subscription = frappe.db.get_value(
			"Subscription",
			{"team": self.server.team, "server_id": self.server.name},
			"name",
			order_by="creation desc",
		)
		latest = latest_segment_by_subscription([subscription], for_update).get(subscription)

		return bool(latest) and latest.change_type == "Paused"

	def withhold(self) -> None:
		"""Replace the key and keep the new one from everyone. A server without a bucket has no key."""
		if self.server.backup_key_state != "Replacing":
			return

		access_key = self.get_access_key()
		if access_key:
			self.rotate(access_key)
		self.server.db_set({"backup_key_state": "Replaced" if access_key else "", "backup_key_error": None})

	def restore(self) -> None:
		"""Give the running server a new key through Pilot's settings, now that its team is Active."""
		access_key = self.get_access_key()
		if access_key and self.is_bucket_in_pilot():
			self.replace_in_pilot(access_key)

		# The team or the server can end during the calls. Its own mark then asks for another key.
		self.server.reload_for_update()
		if not self.is_withheld(for_update=True):
			self.server.db_set({"backup_key_state": "", "backup_key_error": None})

	def repair(self) -> None:
		"""Replace the key when Pilot holds one that is not the bucket's key now, so Pilot can use the
		bucket again. A sleeping server wakes. A key that waits for `settle` is left to it."""
		from central.integrations.pilot import call_when_awake, read_pilot

		if self.server.backup_key_state or self.is_withheld():
			return

		access_key = self.get_access_key()
		if not access_key:
			return

		storage = call_when_awake(lambda: read_pilot(self.server.name, "/api/v1/settings"))["s3"]
		if storage["bucket"] == self.bucket_name and storage["access_key"] != access_key:
			self.replace_in_pilot(access_key)

	def replace_in_pilot(self, access_key: str) -> None:
		"""Replace `access_key` at Cargo and give the new key to Pilot."""
		from central.integrations.pilot import write_pilot

		credentials = self.rotate(access_key)
		keys = {"access_key": credentials["access_key"], "secret_key": credentials["secret_access_key"]}
		write_pilot(self.server.name, "PATCH", "/api/v1/settings", {"s3": keys})

	def is_bucket_in_pilot(self) -> bool:
		"""Whether Pilot still uploads to this bucket. A customer can set another one in Pilot."""
		from central.integrations.pilot import read_pilot

		return read_pilot(self.server.name, "/api/v1/settings")["s3"]["bucket"] == self.bucket_name

	def get_access_key(self) -> str | None:
		"""The ID of the bucket's key now, or None for a server without a bucket."""
		if not frappe.db.exists("Service Detail", {"region": self.server.region, "service": STORAGE_SERVICE}):
			return None

		try:
			return ObjectStorageClient.from_region(self.server.region).get_access_key(
				self.bucket_name, get_storage_endpoint_url(self.server.region)
			)
		except ObjectStorageNotFound:
			return None

	def rotate(self, access_key: str) -> dict:
		client = ObjectStorageClient.from_region(self.server.region)
		return client.rotate_credentials(self.bucket_name, access_key)["credentials"]

	@property
	def bucket_name(self) -> str:
		return get_server_bucket_name(self.server.team, self.server.region, self.server.name)

	def record_failure(self, reason: str) -> None:
		"""Keep the reason on the server. The same reason is logged once, not at every retry."""
		if reason != self.server.backup_key_error:
			self.server.log_error(title=f"Backup key change failed: {self.server.name}")
		self.server.db_set("backup_key_error", reason)


def enqueue_settle(server: str) -> None:
	frappe.enqueue(
		"central.infrastructure.doctype.virtual_machine.backup_key.settle_backup_key",
		server=server,
		queue="long",
		enqueue_after_commit=True,
		job_id=f"backup-key:{server}",
		deduplicate=True,
	)


def settle_backup_key(server: str) -> None:
	BackupKey(frappe.get_doc("Virtual Machine", server)).settle()


def settle_pending_backup_keys() -> None:
	"""Scheduler: queue the servers whose key Cargo has not replaced yet, and the running servers of an
	Active team that wait for a new key. The server tried longest ago goes first."""
	server, team = frappe.qb.DocType("Virtual Machine"), frappe.qb.DocType("Team")
	is_waiting_for_a_key = (
		(server.backup_key_state == "Replaced") & (server.status == "Running") & (team.status == "Active")
	)
	names = (
		frappe.qb.from_(server)
		.join(team)
		.on(team.name == server.team)
		.select(server.name)
		.where((server.backup_key_state == "Replacing") | is_waiting_for_a_key)
		.orderby(server.modified)
		.limit(SERVERS_PER_RUN)
		.run(pluck=True)
	)
	for name in names:
		enqueue_settle(name)
