# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import now_datetime


class ProviderWebhookEvent(Document):
	"""One event of one provider account, on its way to a site. `central.integrations.oauth.webhook_gateway` writes it."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		account_id: DF.Data | None
		attempts: DF.Int
		body: DF.LongText | None
		dedupe_key: DF.Data
		delivered_at: DF.Datetime | None
		event_id: DF.Data | None
		event_type: DF.Data | None
		last_error: DF.Data | None
		last_status_code: DF.Int
		next_attempt_at: DF.Datetime | None
		occurred_at: DF.Data | None
		provider: DF.Link
		queued_at: DF.Datetime | None
		received_at: DF.Datetime | None
		route: DF.Link | None
		site: DF.Data | None
		status: DF.Literal["Queued", "Delivered", "Retrying", "Dead", "Dropped"]
	# end: auto-generated types

	@frappe.whitelist(methods=["POST"])
	def replay(self) -> None:
		"""Send a dead event again, for another 24 hours."""
		from central.integrations.oauth.webhook_gateway import enqueue_delivery

		frappe.only_for("System Manager")
		# the form sends its own copy, so read the stored state
		stored = frappe.db.get_value(
			self.doctype, self.name, ["status", "body", "site"], as_dict=True, for_update=True
		)
		if stored.status != "Dead" or not stored.body:
			frappe.throw(_("Only a dead event that still has its body can be sent again."))

		now = now_datetime()
		self.db_set({"status": "Queued", "queued_at": now, "next_attempt_at": now})
		self.add_comment("Info", _("sent this event again"))
		enqueue_delivery(stored.site)


def on_doctype_update() -> None:
	"""Index the read of a site's next event, and the minute sweep over all sites."""
	frappe.db.add_index("Provider Webhook Event", ["site", "status", "next_attempt_at"])
	frappe.db.add_index("Provider Webhook Event", ["status", "next_attempt_at"])
