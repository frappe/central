# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from central.billing.payments import decline

# The signup funnel steps a method's status move sends.
FUNNEL_EVENTS = {"Active": "payment_method_added", "Failed": "payment_method_failed"}


class PaymentMethod(Document):
	def validate(self):
		self._reject_duplicate_card()

	def after_insert(self):
		self.capture_funnel_event("payment_setup_started")

	def on_update(self):
		from central.billing.payments import method_replacement

		method_replacement.queue_replacement(self)
		if self.has_value_changed("status") and self.status in FUNNEL_EVENTS:
			failure = {"failure_code": self.failure_code} if self.status == "Failed" else {}
			self.capture_funnel_event(FUNNEL_EVENTS[self.status], **failure)

	def capture_funnel_event(self, event: str, **properties) -> None:
		from central.signups.funnel import capture_team_event

		capture_team_event(event, self.team, gateway=self.gateway, method_type=self.method_type, **properties)

	def _reject_duplicate_card(self):
		"""A team can't register the same card twice. Using one card as both the
		primary and a backup gives no real fallback, so it is disallowed."""
		if not self.gateway_method_id or self.status == "Cancelled":
			return
		dup = frappe.get_all(
			"Payment Method",
			filters={
				"team": self.team,
				"gateway_method_id": self.gateway_method_id,
				"status": ["!=", "Cancelled"],
				"name": ["!=", self.name or ""],
			},
			limit=1,
		)
		if dup:
			frappe.throw(
				_(
					"This card is already on file for the team — the same card can't be "
					"used as both the primary and a backup method."
				),
				frappe.ValidationError,
			)

	def set_instrument_fingerprint(self, gateway_fingerprint: str | None) -> None:
		"""Keep the gateway's id for the card, UPI ID or account behind this method. It is
		namespaced by gateway, because each gateway (and each Stripe account) has its own ids."""
		self.instrument_fingerprint = f"{self.gateway}:{gateway_fingerprint}" if gateway_fingerprint else None

	def record_failure(self, failure: decline.Failure) -> None:
		"""Keep the gateway's reason for the latest failed setup or check of this method."""
		self.failed_attempts = frappe.utils.cint(self.failed_attempts) + 1
		self.last_failed_at = frappe.utils.now_datetime()
		self.update(decline.failure_fields(failure))

	def get_confirmation(self) -> dict:
		"""What a confirm route answers. A failed or expired setup says why, in words for the customer."""
		result = {"payment_method": self.name, "status": self.status}
		if self.status == "Failed":
			result["message"] = decline.method_failure_message(
				self.failure_code, self.decline_code, self.method_type
			)
		elif is_expired_setup(self):
			result["message"] = _("This setup expired. Start again to add it.")
		return result


def held_method_filters() -> dict:
	"""The `or_filters` that keep the methods a team holds. An abandoned setup stays on
	record as Cancelled with no gateway id, so the setup funnel can count it, but it
	never held a card or a mandate."""
	return {"status": ["!=", "Cancelled"], "gateway_method_id": ["is", "set"]}


def is_expired_setup(method) -> bool:
	"""True for a setup that expired before it was ever validated."""
	return method.status == "Expired" and not method.validated_at


def without_expired_setups(rows: list) -> list:
	"""The rows, less the setups that expired before they were ever validated."""
	return [row for row in rows if not is_expired_setup(row)]


def on_doctype_update() -> None:
	# The billing run, its dashboards and the money reports filter on these.
	frappe.db.add_index("Payment Method", ["team", "status"])
	# A failed hosted card setup webhook finds its card by this.
	frappe.db.add_index("Payment Method", ["setup_intent_id"])
	# The wait after failed setups reads a user's own methods.
	frappe.db.add_index("Payment Method", ["owner"])
