# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from datetime import datetime

import frappe
from frappe import _
from frappe.model.document import Document

from central.billing.payments import decline

# The signup funnel steps a method's status move sends.
FUNNEL_EVENTS = {"Active": "payment_method_added", "Failed": "payment_method_failed"}
PENDING = "Pending Validation"
# Kept in English: the reason is stored for operators, not shown to the customer.
WAITING_FOR_CUSTOMER = "Waiting for the customer to finish the setup."
WAITING_FOR_BANK = "The customer approved the mandate. Waiting for the bank to confirm it."
LAST_TRY_FAILED = "Last try failed: {0}. The customer can try again in the open checkout."
ENDS_AT = " The setup ends by {0} if it is not finished."


class PaymentMethod(Document):
	def validate(self):
		self._reject_duplicate_card()

	def before_save(self):
		self.pending_reason = self.get_pending_reason()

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
		"""Keep the gateway's reason and its full answer for the latest failed setup or check
		of this method."""
		self.failed_attempts = frappe.utils.cint(self.failed_attempts) + 1
		self.last_failed_at = frappe.utils.now_datetime()
		self.update(decline.failure_fields(failure))
		self.gateway_response = frappe.as_json(failure["raw"]) if failure.get("raw") else None

	def has_recorded_failure(self, failure: decline.Failure) -> bool:
		"""Whether a setup failure Billing Event of this method already holds this failure, by
		the gateway's payment id. Webhooks can come out of order, so the last answer is not enough."""
		payment_id = (failure.get("raw") or {}).get("id")
		return bool(payment_id) and payment_id in self._get_recorded_failure_ids()

	def _get_recorded_failure_ids(self) -> set[str]:
		from central.billing.payments.setup_lockout import SETUP_FAILED_EVENT

		payloads = frappe.get_all(
			"Billing Event",
			filters={"subject_doctype": self.doctype, "subject": self.name, "event_type": SETUP_FAILED_EVENT},
			pluck="payload",
		)
		responses = [
			(frappe.parse_json(payload) or {}).get("gateway_response") for payload in payloads if payload
		]
		return {response.get("id") for response in responses if response}

	def get_pending_reason(self) -> str | None:
		"""Why the setup is still pending, for an operator. None once it is not pending."""
		from central.billing.payments import mandates

		if self.status != PENDING:
			return None
		if mandates.has_stored_setup_proof(self):
			return WAITING_FOR_BANK
		reason = WAITING_FOR_CUSTOMER
		if self.failed_attempts:
			reason = LAST_TRY_FAILED.format(self.failure_reason or self.decline_code or self.failure_code)
		ends_at = self._get_setup_ends_at()
		return reason + ENDS_AT.format(ends_at.strftime("%Y-%m-%d %H:%M")) if ends_at else reason

	def _get_setup_ends_at(self) -> datetime | None:
		"""When the hourly job settles this setup, or None when no job does."""
		from central.billing.payments import setup_expiry

		if not setup_expiry.is_expiring_setup(self):
			return None
		started = frappe.utils.get_datetime(self.creation or frappe.utils.now_datetime())
		return frappe.utils.add_to_date(
			started, hours=setup_expiry.SETUP_EXPIRES_HOURS + setup_expiry.JOB_INTERVAL_HOURS
		)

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
