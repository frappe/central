# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import cint, flt

from central.integrations.mailroom import MailroomControlClient
from central.services.mail import MAIL_REGIONS_CACHE_KEY


class MailSettings(Document):
	"""Where Mailroom is, the API key of the Mailroom Client user Central calls it as, and the
	limits of a new Mail Tenant."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		api_key: DF.Data | None
		api_secret: DF.Password | None
		disk_gb_per_account: DF.Float
		mailroom_url: DF.Data | None
		max_accounts: DF.Int
		max_daily_send_limit: DF.Int
	# end: auto-generated types

	@property
	def is_configured(self) -> bool:
		return bool(self.mailroom_url and self.api_key and self.api_secret)

	@property
	def tenant_limits(self) -> dict:
		"""What Mailroom gives a new Mail Tenant: its accounts, the disk that they share, and the
		storage limit of a new account. Mailroom reads 0 as no limit."""
		accounts, disk_gb = cint(self.max_accounts), flt(self.disk_gb_per_account)

		return {
			"max_accounts": accounts,
			"max_disk_gb": accounts * disk_gb,
			"default_disk_quota_gb": disk_gb,
		}

	def validate(self) -> None:
		self.mailroom_url = (self.mailroom_url or "").strip().rstrip("/")

	def on_update(self) -> None:
		# Another Mailroom, or another client, serves other regions.
		frappe.cache.delete_value(MAIL_REGIONS_CACHE_KEY)

	@frappe.whitelist(methods=["POST"])
	def test_connection(self) -> dict:
		"""Desk button: the user Mailroom knows Central as, and the mail regions it serves."""
		self.check_permission("write")
		client = MailroomControlClient.from_settings()

		return {"client": client.ping()["client"], "mail_regions": client.list_mail_regions()}
