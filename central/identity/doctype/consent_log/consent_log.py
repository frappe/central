from __future__ import annotations

from enum import StrEnum

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime


class ConsentSource(StrEnum):
	EMAIL_CODE = "Email Code"
	INVITATION = "Invitation"
	FRAPPE_CLOUD_V1 = "Frappe Cloud v1"
	SIGN_IN = "Sign In"


class ConsentLog(Document):
	"""A user continued past the signup notice: who, when, where, and which policy versions.
	Only `record` writes one, and a saved record never changes."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		consented_at: DF.Datetime
		email: DF.Data
		ip_address: DF.Data | None
		privacy_version: DF.Data | None
		source: DF.Literal["Email Code", "Invitation", "Frappe Cloud v1", "Sign In"]
		terms_version: DF.Data | None
		user: DF.Link
		user_agent: DF.SmallText | None
	# end: auto-generated types

	@staticmethod
	def record(user: str, source: ConsentSource) -> ConsentLog:
		"""Log that `user` accepted the notice, with the policy versions in Central Settings.

		Empty versions mean an operator had not set them yet. The signup still goes through."""
		terms_version, privacy_version = read_policy_versions()
		log = frappe.get_doc(
			{
				"doctype": "Consent Log",
				"user": user,
				"email": frappe.db.get_value("User", user, "email"),
				"consented_at": now_datetime(),
				"source": source,
				"terms_version": terms_version,
				"privacy_version": privacy_version,
			}
		)
		# The v1 server makes the handover request, so its IP and browser are not the user's.
		if source != ConsentSource.FRAPPE_CLOUD_V1:
			log.set_request_details()

		# A guest signs up, and no role can create a consent record.
		log.insert(ignore_permissions=True)
		return log

	@staticmethod
	def record_sign_in(user: str) -> None:
		"""Log a sign-in when `user` has not yet accepted the current versions.

		While the versions are unset, there is nothing new to accept, so a sign-in writes nothing."""
		terms_version, privacy_version = read_policy_versions()
		if not terms_version or not privacy_version:
			return

		accepted = {"user": user, "terms_version": terms_version, "privacy_version": privacy_version}
		if not frappe.db.exists("Consent Log", accepted):
			ConsentLog.record(user, ConsentSource.SIGN_IN)

	def set_request_details(self) -> None:
		self.ip_address = getattr(frappe.local, "request_ip", None)
		request = getattr(frappe.local, "request", None)
		self.user_agent = request.headers.get("User-Agent") if request else None

	def validate(self) -> None:
		if not self.is_new():
			frappe.throw(_("A consent record cannot be changed."), frappe.ValidationError)

	def after_insert(self) -> None:
		self.subscribe_to_updates()

	def subscribe_to_updates(self) -> None:
		"""Add the email to the updates Email Group, unless the group is unset or gone, or the email opted out."""
		email_group = frappe.db.get_single_value("Central Settings", "updates_email_group")
		if not email_group or not frappe.db.exists("Email Group", email_group):
			return
		if frappe.db.exists("Email Unsubscribe", {"email": self.email, "global_unsubscribe": 1}):
			return
		if frappe.db.exists("Email Group Member", {"email_group": email_group, "email": self.email}):
			return

		member = frappe.get_doc(
			{"doctype": "Email Group Member", "email_group": email_group, "email": self.email}
		)
		# The member comes from the user's own consent, not from an operator.
		member.insert(ignore_permissions=True)


def read_policy_versions() -> tuple[str | None, str | None]:
	"""The Terms and Privacy Policy versions in Central Settings, empty when an operator has not set them."""
	return (
		frappe.db.get_single_value("Central Settings", "terms_version"),
		frappe.db.get_single_value("Central Settings", "privacy_version"),
	)


def on_doctype_update() -> None:
	frappe.db.add_index("Consent Log", ["user", "terms_version", "privacy_version"])
