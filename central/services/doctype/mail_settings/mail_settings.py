# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from central.integrations.mailroom import MailroomControlClient
from central.services.mail import MAIL_REGIONS_CACHE_KEY


class MailSettings(Document):
	"""Where Mailroom is, and the API key of the Mailroom Client user Central calls it as."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		api_key: DF.Data | None
		api_secret: DF.Password | None
		mailroom_url: DF.Data | None
	# end: auto-generated types

	@property
	def is_configured(self) -> bool:
		return bool(self.mailroom_url and self.api_key and self.api_secret)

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
