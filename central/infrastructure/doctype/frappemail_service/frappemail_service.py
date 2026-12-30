# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from central.infrastructure.doctype.user_mail_account.user_mail_account import SMTP_PORTS, UserMailAccount
from central.integrations.mailroom import MailroomTenantClient

# One batch per run keeps the job short and the tenant under Mailroom's rate limit.
REFILL_BATCH_SIZE = 50
CONNECTION_FIELDS = ("mailroom_url", "tenant_id", "tenant_secret", "domain")


class FrappeMailService(Document):
	"""A Mailroom tenant that holds server mailboxes, and the pool of them Central keeps ready."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		domain: DF.Data
		enabled: DF.Check
		mailroom_url: DF.Data
		minimum_available_mailboxes: DF.Int
		service_name: DF.Data
		smtp_port: DF.Int
		smtp_server: DF.Data | None
		tenant_id: DF.Data
		tenant_secret: DF.Password
	# end: auto-generated types

	def before_insert(self) -> None:
		if not self.smtp_server:
			self.set_smtp_server()

	def validate(self) -> None:
		if self.smtp_port not in SMTP_PORTS:
			frappe.throw(_("SMTP Port must be 465 (SSL/TLS) or 587 (STARTTLS)."))

		if any(self.has_value_changed(field) for field in CONNECTION_FIELDS):
			self.validate_domain()

	def validate_domain(self) -> None:
		"""The tenant must hold the domain, and Mailroom creates accounts only on an active one."""
		domain = MailroomTenantClient.from_service(self).get_domain(self.domain)
		if not (domain["enabled"] and domain["is_verified"]):
			frappe.throw(
				_("Domain {0} is not active on Mailroom. Enable it and verify its DNS records first.").format(
					self.domain
				)
			)

	@frappe.whitelist(methods=["POST"])
	def refresh_smtp_server(self) -> None:
		self.check_permission("write")
		# Desk builds the document from what the browser sent. The saved one keeps the tenant secret
		# from going to another address.
		self.load_from_db()
		self.set_smtp_server()
		# A Mail Operator may take the server that Mailroom names, but may not enter one.
		self.save(ignore_permissions=True)

	def set_smtp_server(self) -> None:
		"""Take the mail server of the tenant's cluster. Mailroom does not name an SMTP port."""
		self.smtp_server = MailroomTenantClient.from_service(self).get_mail_hostname()
		if not self.smtp_server:
			frappe.throw(_("The Mailroom tenant has no mail server. Set its cluster on Mailroom first."))

	@property
	def available_mailbox_count(self) -> int:
		return frappe.db.count("User Mail Account", {"frappemail_service": self.name, "status": "Available"})

	def refill(self) -> None:
		"""Finish interrupted work, then create the mailboxes the pool is missing, up to one batch."""
		UserMailAccount.clean_up_unfinished(self)
		if not self.enabled:
			return

		missing = self.minimum_available_mailboxes - self.available_mailbox_count
		for _attempt in range(min(missing, REFILL_BATCH_SIZE)):
			try:
				UserMailAccount.provision(self)
			except Exception:
				frappe.log_error(title=f"Mailbox creation failed for {self.name}")
				break

	@frappe.whitelist(methods=["POST"])
	def queue_refill(self) -> None:
		self.check_permission("write")
		frappe.enqueue_doc(
			self.doctype,
			self.name,
			"refill",
			job_id=f"mailbox-refill:{self.name}",
			deduplicate=True,
			enqueue_after_commit=True,
		)


def refill_mailboxes() -> None:
	"""Scheduler: refill every service. One service's failure does not stop the others."""
	for name in frappe.get_all("FrappeMail Service", pluck="name"):
		try:
			frappe.get_doc("FrappeMail Service", name).refill()
		except Exception:
			frappe.log_error(title=f"Mailbox refill failed for {name}")
