# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint

from central.errors import MailroomError
from central.integrations.mailroom import MailroomControlClient

# A tenant in one of these still exists at Mailroom, or is on its way there.
LIVE_STATUSES = ("Pending", "Active", "Suspended")


class TeamMailTenant(Document):
	"""One team's Mail Tenant at Mailroom, in one of Mailroom's mail regions. Central keeps the
	tenant's id and secret; Mailroom keeps its domains, accounts and mail. The record's name is
	the tenant's Client Reference at Mailroom."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		jmap_url: DF.Data | None
		last_error: DF.SmallText | None
		mail_hostname: DF.Data | None
		mail_region: DF.Data
		mail_region_title: DF.Data | None
		max_daily_send_limit: DF.Int
		status: DF.Literal["Pending", "Active", "Suspended", "Archived"]
		team: DF.Link
		tenant_id: DF.Data | None
		tenant_secret: DF.Password | None
	# end: auto-generated types

	@property
	def send_limit_ceiling(self) -> int:
		"""The highest daily send limit the team can select: its own, or else the one in Mail
		Settings. 0 is no ceiling."""
		settings = frappe.get_cached_doc("Mail Settings")

		return cint(self.max_daily_send_limit) or cint(settings.max_daily_send_limit)

	def before_insert(self) -> None:
		from central.services.mail import get_mail_region

		self.status = "Pending"
		self.mail_region_title = get_mail_region(self.mail_region)["title"]

	def validate(self) -> None:
		self.validate_one_live_tenant()

	def validate_one_live_tenant(self) -> None:
		"""A domain belongs to one tenant, so a team has one live tenant in a mail region."""
		if self.status == "Archived":
			return

		others = {
			"team": self.team,
			"mail_region": self.mail_region,
			"status": ("in", LIVE_STATUSES),
			"name": ("!=", self.name or ""),
		}
		if frappe.db.exists(self.doctype, others):
			frappe.throw(
				_("Team {0} already has mail in mail region {1}.").format(self.team, self.mail_region)
			)

	def on_trash(self) -> None:
		# A record must outlive its tenant, so that a tenant Mailroom still holds is never lost.
		if self.status != "Archived":
			frappe.throw(_("Archive this Mail Tenant first. Only an archived record can be deleted."))

	@frappe.whitelist(methods=["POST"])
	def provision(self) -> None:
		"""Create the tenant at Mailroom and keep its id and secret. Safe to repeat while Pending:
		Mailroom answers the same reference with the same tenant and a new secret."""
		self.check_permission("write")
		if self.status != "Pending":
			return

		title, owner = frappe.db.get_value("Team", self.team, ["team_name", "owner_user"])
		# A user's name is not always an address: Administrator's is not.
		contact_email = frappe.db.get_value("User", owner, "email")
		limits = frappe.get_cached_doc("Mail Settings").tenant_limits
		try:
			profile = MailroomControlClient.from_settings().create_tenant(
				self.name, title, contact_email, self.mail_region, limits
			)
		except MailroomError as error:
			# The request rolls back with the error, so the reason is committed on its own.
			self.db_set("last_error", str(error), commit=True)
			raise

		self.update(
			{
				"status": "Active",
				"tenant_id": profile["tenant"],
				"tenant_secret": profile["secret"],
				"mail_hostname": profile["mail_hostname"],
				"jmap_url": profile["jmap_url"],
				"last_error": None,
			}
		)
		self.save()

	@frappe.whitelist(methods=["POST"])
	def rotate_secret(self) -> None:
		"""Replace the tenant's secret. The old one stops at once."""
		self.check_permission("write")
		if not self.tenant_id or self.status == "Archived":
			frappe.throw(_("Only a tenant that Mailroom holds has a secret to rotate."))

		self.tenant_secret = MailroomControlClient.from_settings().rotate_secret(self.tenant_id)
		self.save()

	@frappe.whitelist(methods=["POST"])
	def suspend(self) -> None:
		"""Close the tenant for now. Until it is resumed, Mailroom refuses every call for it and
		its domains take no mail."""
		self.check_permission("write")
		if self.status != "Active":
			frappe.throw(_("Only an active Mail Tenant can be suspended."))

		MailroomControlClient.from_settings().suspend_tenant(self.tenant_id)
		self.status = "Suspended"
		self.save()

	@frappe.whitelist(methods=["POST"])
	def resume(self) -> None:
		self.check_permission("write")
		if self.status != "Suspended":
			frappe.throw(_("Only a suspended Mail Tenant can be resumed."))

		MailroomControlClient.from_settings().resume_tenant(self.tenant_id)
		self.status = "Active"
		self.save()

	@frappe.whitelist(methods=["POST"])
	def archive(self) -> None:
		"""Close the tenant for good. Mailroom deletes its domains and mailboxes, and never
		opens it again. A tenant that never reached Mailroom closes only here."""
		self.check_permission("write")
		if self.status == "Archived":
			return

		mailroom = MailroomControlClient.from_settings()
		# A setup whose answer was lost left a tenant at Mailroom that this record does not name.
		tenant_id = self.tenant_id or mailroom.get_tenant_id(self.name)
		if tenant_id:
			mailroom.archive_tenant(tenant_id, delete_data=True)
		self.update({"status": "Archived", "tenant_secret": None, "last_error": None})
		self.save()


def on_doctype_update():
	frappe.db.add_index("Team Mail Tenant", ["team", "mail_region"])
