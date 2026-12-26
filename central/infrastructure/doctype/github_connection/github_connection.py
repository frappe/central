# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

from __future__ import annotations

import base64
import hashlib
import json
import secrets

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.query_builder.functions import IfNull
from frappe.utils import getdate, now_datetime
from frappe.utils.password import decrypt, encrypt

from central.iam import can
from central.infrastructure.doctype.github_installation.github_installation import GitHubInstallation
from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.integrations.github import GitHubAccess, GitHubApp


class GitHubRepositoryNotGranted(frappe.PermissionError):
	"""The Pilot has no active grant for this repository."""


class GitHubConnection(Document):
	"""A Pilot's grant to read selected repositories of one GitHub Installation of its team."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from central.infrastructure.doctype.github_connection_repository.github_connection_repository import (
			GitHubConnectionRepository,
		)

		account: DF.Data | None
		github_user_id: DF.Data | None
		installation: DF.Link
		pilot_credential: DF.Link
		reconnect_before: DF.Date | None
		reconnect_emails_sent: DF.Int
		reconnect_reason: DF.SmallText | None
		repositories: DF.Table[GitHubConnectionRepository]
		server: DF.Link | None
		status: DF.Literal["Active", "Disabled"]
		team: DF.Link
		version: DF.Int
	# end: auto-generated types

	@staticmethod
	def grant(
		credential: PilotCredential, installation: dict, repositories: list[dict], github_user_id: str
	) -> GitHubConnection:
		"""Save the repositories one installation grants to a Pilot, replacing an earlier grant. The grant holds
		while the GitHub user who made it can write to them."""
		installation = GitHubInstallation.link(credential.team, installation)
		name = frappe.db.get_value(
			"GitHub Connection",
			{"pilot_credential": credential.name, "installation": installation.name},
			for_update=True,
		)
		connection = (
			frappe.get_doc("GitHub Connection", name) if name else frappe.new_doc("GitHub Connection")
		)
		connection.update(
			{
				"team": credential.team,
				"server": credential.server,
				"pilot_credential": credential.name,
				"installation": installation.name,
				"github_user_id": github_user_id,
				"reconnect_before": None,
				"reconnect_emails_sent": 0,
				"reconnect_reason": None,
				"status": "Active",
				"version": (connection.version or 0) + 1,
			}
		)
		connection.set(
			"repositories",
			[
				{
					"repository_id": repository["repository_id"],
					"full_name": repository["full_name"],
					"access_checked_at": now_datetime(),
				}
				for repository in repositories
			],
		)
		# Central saves the grant for a Pilot; no Desk user owns it.
		connection.save(ignore_permissions=True)
		return connection

	@staticmethod
	def revoke(credential: PilotCredential, installation_id: str) -> None:
		"""Remove the grant of one installation from a Pilot."""
		installation = frappe.db.get_value(
			"GitHub Installation", {"team": credential.team, "installation_id": installation_id}
		)
		name = frappe.db.get_value(
			"GitHub Connection",
			{"pilot_credential": credential.name, "installation": installation},
			for_update=True,
		)
		if installation and name:
			frappe.get_doc("GitHub Connection", name).disable()

	@staticmethod
	def get_active(credential: PilotCredential) -> list[GitHubConnection]:
		"""The Pilot's active grants whose installation is still active and whose end date has not passed."""
		connection = frappe.qb.DocType("GitHub Connection")
		installation = frappe.qb.DocType("GitHub Installation")
		names = (
			frappe.qb.from_(connection)
			.join(installation)
			.on(installation.name == connection.installation)
			.select(connection.name)
			.where(connection.pilot_credential == credential.name)
			.where(connection.status == "Active")
			.where(installation.status == "Active")
			.where(IfNull(connection.reconnect_before, getdate()) >= getdate())
			.orderby(connection.creation)
		).run(pluck=True)
		return [frappe.get_doc("GitHub Connection", name) for name in names]

	@staticmethod
	def find_repository(credential: PilotCredential, full_name: str) -> tuple[GitHubConnection, str]:
		"""The active connection that grants `full_name` to this Pilot, and the repository ID."""
		for connection in GitHubConnection.get_active(credential):
			for repository in connection.repositories:
				if repository.full_name.lower() == full_name.lower():
					return connection, repository.repository_id

		frappe.throw(
			_("Repository {0} is not granted to this server.").format(full_name), GitHubRepositoryNotGranted
		)

	@staticmethod
	def get_reconnect_notices(credential: PilotCredential) -> list[dict]:
		"""Why the team must connect GitHub again, for each account of the Pilot that needs it."""
		return frappe.get_all(
			"GitHub Connection",
			filters={"pilot_credential": credential.name, "reconnect_reason": ["is", "set"]},
			fields=["account", "reconnect_reason as reason", "reconnect_before"],
			order_by="creation asc",
		)

	def get_installation_id(self) -> str:
		return GitHubInstallation.get_installation_id(self.installation)

	def is_current(self, version: int) -> bool:
		"""Whether the grant and its installation are still active, and the grant is unchanged since `version`."""
		# A locking read sees a change that another request saved after this request's first read.
		status, current_version = frappe.db.get_value(
			"GitHub Connection", self.name, ["status", "version"], for_update=True
		)
		return (
			status == "Active"
			and current_version == version
			and GitHubInstallation.is_active(self.installation)
		)

	def require_write_access(self, repository_id: str, full_name: str) -> None:
		"""Refuse unless GitHub confirms that the person who connected can write to the repository. A repository
		they lost leaves the grant. When GitHub gives no clear answer, the grant stays as it is."""
		# A connection with no recorded GitHub user works until its end date.
		if not self.github_user_id:
			return

		access = GitHubAccess(self.get_installation_id(), repository_id)
		if access.has_write_access(self.github_user_id, full_name):
			return

		if connection := GitHubConnection.lock_unchanged(self.name, self.version):
			connection.remove_lost_repositories({repository_id}, access.get_login(self.github_user_id))
		# The refusal below rolls the request back, so save the removal first.
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		frappe.throw(
			_("The person who connected GitHub can no longer write to {0}. Connect GitHub again.").format(
				full_name
			),
			GitHubRepositoryNotGranted,
		)

	@staticmethod
	def lock_unchanged(name: str, version: int) -> GitHubConnection | None:
		"""The locked grant, or None when it changed since `version`, such as when someone connected again."""
		connection = frappe.get_doc("GitHub Connection", name, for_update=True)
		return connection if connection.status == "Active" and connection.version == version else None

	def remove_lost_repositories(self, repository_ids: set[str], login: str | None) -> None:
		"""Remove the repositories that the person who connected can no longer write to, and tell the team."""
		from central.notification.engine import queue_event

		names = self.drop_repositories(repository_ids)
		reason = _("{0} no longer has write access to {1} on GitHub.").format(
			login or _("The person who connected GitHub"), ", ".join(names)
		)
		self.reconnect_reason = f"{self.reconnect_reason}\n{reason}" if self.reconnect_reason else reason
		# Central narrows the grant after GitHub's answer; no Desk user owns it.
		self.save(ignore_permissions=True)
		queue_event(
			self.team,
			"github_access_lost",
			context={"github_user": login, "repositories": names},
			reference_doctype=self.doctype,
			reference_name=self.name,
		)

	def drop_repositories(self, repository_ids: set[str]) -> list[str]:
		"""Take the repositories out of the grant without saving it. Returns the names of those it had."""
		dropped = [row for row in self.repositories if row.repository_id in repository_ids]
		if dropped:
			self.set("repositories", [row for row in self.repositories if row not in dropped])
			self.version += 1
		return [row.full_name for row in dropped]

	@staticmethod
	def disconnect(credential: PilotCredential) -> None:
		"""Disable every grant of the Pilot and clear what it says about connecting again."""
		names = frappe.get_all(
			"GitHub Connection",
			filters={"pilot_credential": credential.name},
			or_filters={"status": "Active", "reconnect_reason": ["is", "set"]},
			pluck="name",
		)
		for name in names:
			frappe.get_doc("GitHub Connection", name, for_update=True).disable()

	def disable(self, reconnect_reason: str | None = None) -> None:
		"""Stop the grant. Pilot shows `reconnect_reason` until someone connects or disconnects GitHub."""
		self.reconnect_before = None
		self.reconnect_reason = reconnect_reason
		self.status = "Disabled"
		self.version += 1
		# The Pilot or a GitHub webhook disables the grant; no Desk user owns it.
		self.save(ignore_permissions=True)

	@staticmethod
	def disable_for_installation(installation: str) -> None:
		"""Disable the active grants of a disabled GitHub Installation, so tokens minted for them are refused."""
		names = frappe.get_all(
			"GitHub Connection", filters={"installation": installation, "status": "Active"}, pluck="name"
		)
		for name in names:
			frappe.get_doc("GitHub Connection", name, for_update=True).disable()

	@staticmethod
	def remove_repositories(installation_id: str, repository_ids: set[str]) -> None:
		for connection in GitHubConnection._lock_active(installation_id):
			if connection.drop_repositories(repository_ids):
				# A GitHub webhook narrows the grant; no Desk user owns it.
				connection.save(ignore_permissions=True)

	@staticmethod
	def rename_repository(installation_id: str, repository_id: str, full_name: str) -> None:
		for connection in GitHubConnection._lock_active(installation_id):
			renamed = [row for row in connection.repositories if row.repository_id == repository_id]
			for row in renamed:
				row.full_name = full_name
			if renamed:
				# A GitHub webhook renames the repository; no Desk user owns the grant.
				connection.save(ignore_permissions=True)

	@staticmethod
	def _lock_active(installation_id: str) -> list[GitHubConnection]:
		installations = frappe.get_all(
			"GitHub Installation", filters={"installation_id": installation_id}, pluck="name"
		)
		if not installations:
			return []

		names = frappe.get_all(
			"GitHub Connection",
			filters={"installation": ["in", installations], "status": "Active"},
			pluck="name",
		)
		return [frappe.get_doc("GitHub Connection", name, for_update=True) for name in names]


ATTEMPT_TTL_SECONDS = 60 * 60
# The state and return URL outlive the attempt, so an expired link can still send the user back.
LINK_TTL_SECONDS = 24 * 60 * 60


class GitHubConnectionAttempt:
	"""A Pilot's request to connect GitHub, kept in Redis. The first user who opens it owns it."""

	def __init__(self, attempt_id: str, data: dict) -> None:
		self.attempt_id = attempt_id
		self.data = data

	@classmethod
	def start(cls, credential: PilotCredential, return_url: str) -> GitHubConnectionAttempt:
		attempt = cls(
			secrets.token_urlsafe(24),
			{
				"pilot_credential": credential.name,
				"state": secrets.token_urlsafe(24),
				"code_verifier": secrets.token_urlsafe(48),
			},
		)
		attempt.save()
		frappe.cache.set_value(
			cls._state_key(attempt.state), attempt.attempt_id, expires_in_sec=LINK_TTL_SECONDS
		)
		frappe.cache.set_value(
			cls._return_key(attempt.attempt_id), return_url, expires_in_sec=LINK_TTL_SECONDS
		)
		return attempt

	@classmethod
	def find(cls, attempt_id: str) -> GitHubConnectionAttempt | None:
		data = frappe.cache.get_value(cls._key(attempt_id))
		return cls(attempt_id, json.loads(data)) if data else None

	@classmethod
	def load(cls, attempt_id: str) -> GitHubConnectionAttempt:
		attempt = cls.find(attempt_id)
		if not attempt:
			frappe.throw(
				_("This link has expired. Open Git settings on your server and connect GitHub again."),
				frappe.DoesNotExistError,
			)
		return attempt

	@classmethod
	def find_attempt_id(cls, state: str) -> str | None:
		return frappe.cache.get_value(cls._state_key(state))

	@classmethod
	def find_return_url(cls, attempt_id: str) -> str | None:
		return frappe.cache.get_value(cls._return_key(attempt_id))

	@property
	def credential(self) -> PilotCredential:
		credential = frappe.get_doc("Pilot Credential", self.data["pilot_credential"])
		if credential.status != "Active":
			frappe.throw(_("This server can no longer connect GitHub."), frappe.PermissionError)
		return credential

	@property
	def state(self) -> str:
		return self.data["state"]

	@property
	def code_challenge(self) -> str:
		digest = hashlib.sha256(self.data["code_verifier"].encode()).digest()
		return base64.urlsafe_b64encode(digest).decode().rstrip("=")

	@property
	def code_verifier(self) -> str:
		return self.data["code_verifier"]

	@property
	def user(self) -> str | None:
		# nosemgrep: frappe-cache-breaks-multitenancy -- make_key adds the site prefix.
		user = frappe.cache.get(frappe.cache.make_key(self._user_key(self.attempt_id)))
		return user.decode() if user else None

	@property
	def user_token(self) -> str | None:
		return decrypt(self.data["user_token"]) if self.data.get("user_token") else None

	def require_user_token(self) -> str:
		if not (user_token := self.user_token):
			frappe.throw(_("Authorize with GitHub first."), frappe.PermissionError)
		return user_token

	def bind(self, user: str) -> PilotCredential:
		"""Bind the attempt to the first user with console access to the server."""
		credential = self.credential
		if not can(user, credential.team, "server:console", server=credential.server):
			frappe.throw(
				_("You can't connect GitHub to this server. Ask a team admin to review your access."),
				frappe.PermissionError,
			)
		# A credential with no linked server has no machine to protect yet.
		if credential.server:
			frappe.get_doc("Virtual Machine", credential.server).require_server_access(user)

		# SET NX lets only one user claim the attempt, even when two users open it at once.
		# nosemgrep: frappe-cache-breaks-multitenancy -- make_key adds the site prefix.
		frappe.cache.set(
			frappe.cache.make_key(self._user_key(self.attempt_id)), user, nx=True, ex=LINK_TTL_SECONDS
		)
		if self.user != user:
			frappe.throw(
				_("Another user already opened this GitHub connection link."), frappe.PermissionError
			)

		# Activity keeps the attempt alive during a long trip through GitHub.
		frappe.cache.expire_key(self._key(self.attempt_id), ATTEMPT_TTL_SECONDS)
		return credential

	def set_user_token(self, token: str) -> None:
		self.data["user_token"] = encrypt(token)
		self.save()

	def complete(self, grants: dict[str, list[str]]) -> None:
		"""Grant the selected repositories of each installation. An installation sent empty loses its grant."""
		credential = self.credential
		app = GitHubApp()
		user_token = self.require_user_token()
		github_user_id = app.get_user_id(user_token)
		installations = {item["installation_id"]: item for item in app.get_user_installations(user_token)}
		if not set(grants) <= set(installations):
			frappe.throw(_("You can't access this GitHub installation."), frappe.PermissionError)

		# Check with GitHub before saving, so no row lock is held during a GitHub call.
		selections = {
			installation_id: self._get_admin_repositories(app, user_token, installation_id, repository_ids)
			for installation_id, repository_ids in grants.items()
		}
		for installation_id, repositories in selections.items():
			if repositories:
				GitHubConnection.grant(
					credential, installations[installation_id], repositories, github_user_id
				)
			else:
				GitHubConnection.revoke(credential, installation_id)

		self.finish()

	@staticmethod
	def _get_admin_repositories(
		app: GitHubApp, user_token: str, installation_id: str, repository_ids: list[str]
	) -> list[dict]:
		"""The selected repositories of one installation, each administered by the user."""
		if not repository_ids:
			return []

		repositories = {
			repository["repository_id"]: repository
			for repository in app.get_user_repositories(user_token, installation_id)
			if repository["is_admin"]
		}
		if any(repository_id not in repositories for repository_id in repository_ids):
			frappe.throw(_("Select repositories where you are an administrator."), frappe.PermissionError)
		return [repositories[repository_id] for repository_id in repository_ids]

	def finish(self) -> None:
		frappe.cache.delete_value(self._key(self.attempt_id))

	def save(self) -> None:
		frappe.cache.set_value(
			self._key(self.attempt_id), json.dumps(self.data), expires_in_sec=ATTEMPT_TTL_SECONDS
		)

	@staticmethod
	def _key(attempt_id: str) -> str:
		return f"github:connection-attempt:{attempt_id}"

	@staticmethod
	def _state_key(state: str) -> str:
		return f"github:connection-state:{state}"

	@staticmethod
	def _return_key(attempt_id: str) -> str:
		return f"github:connection-return:{attempt_id}"

	@staticmethod
	def _user_key(attempt_id: str) -> str:
		return f"github:connection-user:{attempt_id}"


def on_doctype_update() -> None:
	frappe.db.add_unique("GitHub Connection", ["pilot_credential", "installation"])
