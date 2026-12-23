# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import hashlib

import frappe
from frappe import _
from frappe.model.document import Document

TOKEN_LENGTH = 48  # hex chars of the opaque bearer token (~192 bits of entropy)
USE_STAMP_HOURS = 1  # how old last_used_at gets before a call writes it again


class PilotCredential(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		audience_id: DF.Data | None
		expires_at: DF.Datetime | None
		last_used_at: DF.Datetime | None
		pilot_credential_id: DF.Data
		server: DF.Link | None
		status: DF.Literal["Active", "Revoked"]
		team: DF.Link
		token_hash: DF.Data | None
	# end: auto-generated types

	_DOCTYPE_NAME = "Pilot Credential"

	@staticmethod
	def _hash(token: str) -> str:
		"""Deterministic, indexable one-way hash for lookup. The token is high-entropy,
		so plain SHA-256 suffices — no salted/slow password hash needed."""
		return hashlib.sha256(token.encode()).hexdigest()

	# `mint` (and `rotate`/`rotate_by_id` below) currently have no production caller —
	# provisioning uses reserve()/issue_for(); rotation is not wired from Atlas yet.
	# Kept as the credential-lifecycle API (exercised by tests) for when it is.
	@classmethod
	def mint(
		cls,
		team: str,
		pilot_credential_id: str,
		server: str | None = None,
		expires_at=None,
		audience_id: str | None = None,
	) -> str:
		"""Issue a pilot's credential and return the plaintext token once. Idempotent per
		pilot_credential_id: re-minting an existing pilot rotates its token in place."""
		name, pcid = cls._DOCTYPE_NAME, pilot_credential_id

		doc = frappe.get_doc(name, pcid) if frappe.db.exists(name, pcid) else frappe.new_doc(name)

		doc.pilot_credential_id = pcid
		doc.team = team
		doc.server = server
		doc.audience_id = audience_id
		doc.expires_at = expires_at

		return doc._issue_token()

	@classmethod
	def reserve(cls, team: str, pilot_credential_id: str, audience_id: str) -> None:
		"""Create the credential row at provision time WITHOUT issuing a token. The token is
		issued only at enrollment, so the durable secret is never injected during
		provisioning. Reserving early lets the `vm.*` events bind the Virtual Machine link (which
		billing reads) no matter when the pilot boots and enrols."""
		name = cls._DOCTYPE_NAME
		doc = (
			frappe.get_doc(name, pilot_credential_id)
			if frappe.db.exists(name, pilot_credential_id)
			else frappe.new_doc(name)
		)
		doc.pilot_credential_id = pilot_credential_id
		doc.team = team
		doc.audience_id = audience_id
		doc.status = "Active"
		# No token_hash: until enrollment issues one, no bearer token can resolve this row.
		doc.save(ignore_permissions=True)

	@classmethod
	def issue_for(cls, team: str, pilot_credential_id: str, audience_id: str) -> str:
		"""Issue (or re-issue) the token for a pilot at enrollment and return the plaintext
		once. Upserts identity fields but deliberately leaves `server` untouched — the VM
		events own that link, and enrollment may land after they do."""
		name = cls._DOCTYPE_NAME
		doc = (
			frappe.get_doc(name, pilot_credential_id)
			if frappe.db.exists(name, pilot_credential_id)
			else frappe.new_doc(name)
		)
		doc.pilot_credential_id = pilot_credential_id
		doc.team = team
		doc.audience_id = audience_id

		return doc._issue_token()

	@classmethod
	def verify(cls, token: str) -> "PilotCredential | None":
		"""Resolve a bearer token to its usable credential, recording its use. The
		auth surface turns a None here into a 401."""
		if not token:
			return None

		token_hash = cls._hash(token)
		name = frappe.db.get_value(cls._DOCTYPE_NAME, {"token_hash": token_hash})
		if not name:
			return None

		doc = frappe.get_doc(cls._DOCTYPE_NAME, name)

		# Re-check the hash against the freshly loaded row. The lookup and this load are two
		# reads; under READ COMMITTED a rotate() committing a new token_hash between them
		# would otherwise admit the superseded token once (the name still resolves, and
		# is_usable() only checks status/expiry). Reject if the row no longer holds it.
		if doc.token_hash != token_hash or not doc.is_usable():
			return None

		doc.stamp_use()

		return doc

	def stamp_use(self) -> None:
		"""Write last_used_at in a job, at most once an hour. All calls of a server share this row, so a write
		in the call would lock the row until the call ends, and the other calls would wait or fail."""
		stale_before = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-USE_STAMP_HOURS)
		if self.last_used_at and frappe.utils.get_datetime(self.last_used_at) > stale_before:
			return

		# nosemgrep: frappe-enqueue-without-after-commit -- the job needs no change of this call, and a GET call never commits.
		frappe.enqueue(
			save_last_used,
			queue="short",
			credential=self.name,
			job_id=f"pilot-credential-use:{self.name}",
			deduplicate=True,
		)

	def is_usable(self) -> bool:
		if self.status != "Active":
			return False

		if self.expires_at and frappe.utils.get_datetime(self.expires_at) < frappe.utils.now_datetime():
			return False

		return True

	def rotate(self) -> str:
		"""Replace the token, invalidating the old one. Returns the new plaintext once."""
		return self._issue_token()

	def revoke(self) -> None:
		if self.status != "Revoked":
			self.db_set("status", "Revoked")

	@frappe.whitelist(methods=["POST"])
	def revoke_from_desk(self) -> None:
		"""Operator action: stop this token from reaching Central, recorded on the credential."""
		frappe.only_for("System Manager")
		self.revoke()
		self.add_comment("Info", _("{0} revoked this credential.").format(frappe.session.user))

	# --- lifecycle joins: driven by the Atlas VM events once they echo the id back ---

	@classmethod
	def link_server(cls, pilot_credential_id: str | None, server: str | None) -> None:
		"""
		Bind a credential to the VM (Virtual Machine) it runs on. Called from the VM mirror once
		Atlas echoes the id back; idempotent and a no-op until both are known.
		"""
		if pilot_credential_id and server and frappe.db.exists(cls._DOCTYPE_NAME, pilot_credential_id):
			frappe.db.set_value(cls._DOCTYPE_NAME, pilot_credential_id, "server", server)

	@classmethod
	def revoke_by_id(cls, pilot_credential_id: str | None) -> None:
		"""Revoke a pilot's credential when its VM is gone. No-op if unknown/absent."""
		if pilot_credential_id and frappe.db.exists(cls._DOCTYPE_NAME, pilot_credential_id):
			frappe.get_doc(cls._DOCTYPE_NAME, pilot_credential_id).revoke()

	@classmethod
	def rotate_by_id(cls, pilot_credential_id: str) -> str:
		"""Re-issue a live pilot's token (entry point for Atlas-driven rotation). Returns
		the new plaintext once, for Atlas to push into the bench's bench.toml."""
		return frappe.get_doc(cls._DOCTYPE_NAME, pilot_credential_id).rotate()

	def _issue_token(self) -> str:
		"""(Re)set this credential to a fresh Active token; return the plaintext once."""
		token = frappe.generate_hash(length=TOKEN_LENGTH)

		self.token_hash = self._hash(token)
		self.status = "Active"
		self.last_used_at = None
		# system-internal path; no user
		self.save(ignore_permissions=True)

		return token


def save_last_used(credential: str) -> None:
	frappe.db.set_value(
		"Pilot Credential", credential, "last_used_at", frappe.utils.now_datetime(), update_modified=False
	)


def on_doctype_update() -> None:
	frappe.db.add_index("Pilot Credential", ["team"])
