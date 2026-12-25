# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import hashlib

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import create_batch, get_user_display_id
from frappe.utils.password import remove_encrypted_password

TOKEN_LENGTH = 48  # hex chars of the opaque bearer token (~192 bits of entropy)
# One job pushes this many credentials in turn, well inside the timeout of the long queue.
REPLACEMENT_BATCH_SIZE = 10


class PilotCredential(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		audience_id: DF.Data | None
		expires_at: DF.Datetime | None
		last_attempt_at: DF.Datetime | None
		last_used_at: DF.Datetime | None
		operators_alerted_at: DF.Datetime | None
		pending_token: DF.Password | None
		pending_token_hash: DF.Data | None
		pilot_credential_id: DF.Data
		replaced_at: DF.Datetime | None
		replacement_error: DF.SmallText | None
		replacement_status: DF.Literal[
			"", "Requested", "Waiting for Server", "Old Token Ended", "Replaced", "Failed"
		]
		server: DF.Link | None
		status: DF.Literal["Active", "Revoked"]
		team: DF.Link
		token_hash: DF.Data | None
		waiting_since: DF.Datetime | None
	# end: auto-generated types

	_DOCTYPE_NAME = "Pilot Credential"

	@staticmethod
	def _hash(token: str) -> str:
		"""Deterministic, indexable one-way hash for lookup. The token is high-entropy,
		so plain SHA-256 suffices — no salted/slow password hash needed."""
		return hashlib.sha256(token.encode()).hexdigest()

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
		"""Resolve a bearer token to its usable credential, stamping last_used_at. The
		auth surface turns a None here into a 401."""
		if not token:
			return None

		token_hash = cls._hash(token)
		name = cls._find_by_hash(token_hash)
		if not name:
			return None

		doc = frappe.get_doc(cls._DOCTYPE_NAME, name)
		if doc.pending_token_hash == token_hash:
			doc = cls._switch_to_pending(name, token_hash)

		# Re-check the hash against the freshly loaded row. The lookup and this load are two
		# reads; under READ COMMITTED a new token_hash committed between them would otherwise
		# admit the superseded token once (the name still resolves, and is_usable() only checks
		# status/expiry). Reject if the row no longer holds it.
		if doc.token_hash != token_hash or not doc.is_usable():
			return None

		if doc.replacement_status == "Old Token Ended":
			doc._record_first_use()
		doc.db_set("last_used_at", frappe.utils.now_datetime(), update_modified=False)

		return doc

	@classmethod
	def _find_by_hash(cls, token_hash: str) -> str | None:
		"""The credential that holds this hash as its current or its pending token. One
		statement, so a switch between the two columns cannot hide the token."""
		credential = frappe.qb.DocType(cls._DOCTYPE_NAME)
		names = (
			frappe.qb.from_(credential)
			.select(credential.name)
			.where((credential.token_hash == token_hash) | (credential.pending_token_hash == token_hash))
			.limit(1)
			.run(pluck=True)
		)

		return names[0] if names else None

	@classmethod
	def _switch_to_pending(cls, name: str, token_hash: str) -> "PilotCredential":
		"""Make the pending token the current one on its first use, under the row lock. Of two
		first uses at once, the second finds the switch already done."""
		doc = frappe.get_doc(cls._DOCTYPE_NAME, name, for_update=True)
		if doc.pending_token_hash == token_hash and doc.is_usable():
			doc._complete_replacement()
			# Frappe rolls a GET request back, and most Pilot calls are GET requests.
			frappe.local.flags.commit = True

		return doc

	def _record_first_use(self) -> None:
		"""The server started and uses the token that waited for it, so its age counts again."""
		frappe.db.set_value(
			self._DOCTYPE_NAME,
			{"name": self.name, "replacement_status": "Old Token Ended"},
			"replacement_status",
			"Replaced",
		)
		# Frappe rolls a GET request back, and most Pilot calls are GET requests.
		frappe.local.flags.commit = True

	def is_usable(self) -> bool:
		if self.status != "Active":
			return False

		if self.expires_at and frappe.utils.get_datetime(self.expires_at) < frappe.utils.now_datetime():
			return False

		return True

	def revoke(self) -> None:
		if self.status != "Revoked":
			self.db_set("status", "Revoked")

	@frappe.whitelist(methods=["POST"])
	def revoke_from_desk(self) -> None:
		"""Operator action: stop this token from reaching Central, recorded on the credential."""
		frappe.only_for("System Manager")
		self.revoke()
		self.add_comment("Info", _("{0} revoked this credential.").format(get_user_display_id()))

	# --- replacement of the token on a running server ---

	@frappe.whitelist(methods=["POST"])
	def replace_from_desk(self) -> None:
		"""Operator action: give the server a new token, recorded on the credential."""
		frappe.only_for("System Manager")
		if not self.server or not self.token_hash or not self.is_usable():
			frappe.throw(_("Only an active credential that is linked to a server can be replaced."))

		self._comment_request()
		queue_replacements([self.name])

	def _comment_request(self) -> None:
		self.add_comment("Info", _("{0} asked for a new token on the server.").format(get_user_display_id()))

	@frappe.whitelist(methods=["POST"])
	def end_old_token_from_desk(self) -> None:
		"""Operator action: refuse the old token now, before the server first uses the new one."""
		frappe.only_for("System Manager")
		doc = frappe.get_doc(self._DOCTYPE_NAME, self.name, for_update=True)
		if doc.replacement_status != "Waiting for Server" or not doc.pending_token_hash:
			frappe.throw(_("The new token is not on the server yet, or the server already uses it."))

		doc._complete_replacement("Old Token Ended")
		doc.add_comment("Info", _("{0} ended the old token.").format(get_user_display_id()))

	def end_old_token(self, server_token: str) -> None:
		"""Refuse the old token of a stopped server, given the token that it reads when it starts."""
		doc = frappe.get_doc(self._DOCTYPE_NAME, self.name, for_update=True)
		# The server started and used the new token in the meantime.
		if doc.replacement_status != "Waiting for Server":
			return
		if self._hash(server_token) != doc.pending_token_hash:
			frappe.throw(_("The new token is not on the server. Replace the credential again."))

		doc._complete_replacement("Old Token Ended")

	def get_replacement_token(self, server_token: str) -> str:
		"""The token that the server must hold next, given the one it holds now. The pending token
		stays the same until the server uses it, so a repeated push never cuts the server off."""
		doc = frappe.get_doc(self._DOCTYPE_NAME, self.name, for_update=True)
		if not doc.is_usable():
			frappe.throw(_("This credential is revoked or expired."))

		server_hash = self._hash(server_token)
		if server_hash == doc.pending_token_hash:
			return server_token
		if server_hash != doc.token_hash:
			frappe.throw(_("The token on the server is not the token of this credential."))
		if doc.pending_token_hash:
			return doc.get_password("pending_token")

		token = frappe.generate_hash(length=TOKEN_LENGTH)
		doc.pending_token = token
		doc.pending_token_hash = self._hash(token)
		# system-internal path; no user
		doc.save(ignore_permissions=True)

		return token

	def record_replacement_placed(self, token: str) -> None:
		"""The server holds the new token. No-op when the server already used it."""
		waiting = {"name": self.name, "pending_token_hash": self._hash(token)}
		frappe.db.set_value(
			self._DOCTYPE_NAME,
			waiting,
			{"replacement_status": "Waiting for Server", "replacement_error": None},
		)
		# A repeated push does not restart the wait.
		frappe.db.set_value(
			self._DOCTYPE_NAME,
			waiting | {"waiting_since": ["is", "not set"]},
			"waiting_since",
			frappe.utils.now_datetime(),
		)

	def record_replacement_error(self, message: str) -> None:
		"""Show why the push stopped. A token that is already on the server stays there."""
		frappe.db.set_value(
			self._DOCTYPE_NAME,
			{"name": self.name, "replacement_status": ["in", ["Requested", "Waiting for Server"]]},
			"replacement_error",
			message,
		)
		frappe.db.set_value(
			self._DOCTYPE_NAME,
			{"name": self.name, "replacement_status": "Requested"},
			"replacement_status",
			"Failed",
		)

	def _complete_replacement(self, status: str = "Replaced") -> None:
		"""Make the pending token the current one. The old token stops working."""
		self.db_set(
			{
				"token_hash": self.pending_token_hash,
				"pending_token_hash": None,
				"pending_token": None,
				"replacement_status": status,
				"replacement_error": None,
				"waiting_since": None,
				"operators_alerted_at": None,
				"replaced_at": frappe.utils.now_datetime(),
			}
		)
		remove_encrypted_password(self._DOCTYPE_NAME, self.name, "pending_token")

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

	def _issue_token(self) -> str:
		"""(Re)set this credential to a fresh Active token; return the plaintext once."""
		token = frappe.generate_hash(length=TOKEN_LENGTH)

		self.token_hash = self._hash(token)
		self.pending_token = None
		self.pending_token_hash = None
		self.replacement_status = ""
		self.replacement_error = None
		self.waiting_since = None
		self.operators_alerted_at = None
		self.status = "Active"
		self.last_used_at = None
		# system-internal path; no user
		self.save(ignore_permissions=True)

		return token


@frappe.whitelist(methods=["POST"])
def replace_credentials(servers: list[str] | None = None, team: str | None = None) -> dict:
	"""Operator action: replace the token on each named server, or on every server of a team.
	`skipped` names the servers that have no active credential."""
	frappe.only_for("System Manager")
	if bool(servers) == bool(team):
		frappe.throw(_("Name either the servers or the team."))

	filters = {"status": "Active", "token_hash": ["is", "set"], "server": ["is", "set"]}
	filters |= {"team": team} if team else {"server": ["in", servers]}
	credentials = frappe.get_all("Pilot Credential", filters=filters, fields=["name", "server"])
	for credential in credentials:
		frappe.get_doc("Pilot Credential", credential.name)._comment_request()
	queue_replacements([credential.name for credential in credentials])
	found = {credential.server for credential in credentials}

	return {"queued": len(credentials), "skipped": [name for name in servers or [] if name not in found]}


def queue_replacements(names: list[str]) -> None:
	"""Push a new token to the server of each credential."""
	for name in names:
		credential = frappe.get_doc("Pilot Credential", name)
		# A token that waits on its server stays visible while the push runs again.
		if credential.replacement_status != "Waiting for Server":
			credential.db_set({"replacement_status": "Requested", "replacement_error": None})

	queue_in_batches("push_replacements", names)


def queue_in_batches(job: str, names: list[str]) -> None:
	"""Run a job of the integration on these credentials, in batches on the long queue."""
	for batch in create_batch(names, REPLACEMENT_BATCH_SIZE):
		frappe.db.set_value(
			"Pilot Credential", {"name": ["in", batch]}, "last_attempt_at", frappe.utils.now_datetime()
		)
		frappe.enqueue(
			f"central.integrations.pilot_credential.{job}",
			queue="long",
			credentials=batch,
			enqueue_after_commit=True,
		)


def on_doctype_update() -> None:
	frappe.db.add_index("Pilot Credential", ["team"])
