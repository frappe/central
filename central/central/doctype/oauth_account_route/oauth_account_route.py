# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils.translations import N_

from central.central.doctype.activity_event.activity_event import ActivityEvent, get_detail
from central.central.doctype.activity_event.tracked import EventKind

EVENT = "Provider Webhook Event"
ACCOUNT = EventKind("account", "site", "server:view")


class OAuthAccountRoute(Document):
	"""Which site gets the webhooks of one connected provider account, and the secret Central signs them with.
	One account goes to one site, so the provider and the account ID name the record."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		account_id: DF.Data
		host: DF.Data
		previous_webhook_secret: DF.Password | None
		proved_at: DF.Datetime
		provider: DF.Link
		server: DF.Link | None
		site: DF.Link | None
		site_key: DF.Data | None
		site_name: DF.Data | None
		team: DF.Link
		webhook_secret: DF.Password | None
	# end: auto-generated types

	def validate(self) -> None:
		if self.site:
			self.host = self.site  # the address of the record never changes, but a domain can

	def after_insert(self) -> None:
		self.record_activity("site.account_connected")

	def on_trash(self) -> None:
		# the events hold what the provider sent about an account that is no longer connected
		frappe.db.delete(EVENT, {"route": self.name})
		self.record_activity("site.account_disconnected")

	def record_activity(self, event: str) -> None:
		"""Show the change in the team's feed. A Pilot call has no signed-in user, so it names no actor."""
		resource = ("Site", self.site) if self.site else ("Virtual Machine", self.server)
		ActivityEvent.record(
			frappe.get_doc(*resource),
			event,
			ACCOUNT,
			actor="Administrator",
			label=self.host,
			details=[
				get_detail(N_("Provider"), new=self.provider),
				get_detail(N_("Account"), new=self.account_id),
			],
		)
