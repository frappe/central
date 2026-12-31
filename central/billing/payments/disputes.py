# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Card disputes (chargebacks) reported by the gateway's webhooks.

An opened dispute is noted on the invoice for a person to answer. A lost dispute
over the whole charge cancels the invoice: a credit note, the wallet part given
back, and no refund, because the gateway has already taken the money back. A lost
dispute over part of a charge gets a credit note for that part only. A lost dispute
on an invoice that is no longer Paid, or on a charge captured after the invoice was
paid, is put in front of an operator, because the customer may have been refunded
as well.
"""

import frappe

from central.billing.platform.records import save_billing_record
from central.billing.states import transition

DOCTYPE = "Payment Dispute"
# The gateway's dispute status -> Payment Dispute status. Any other closing reason is Closed.
DISPUTE_STATUS = {"open": "Open", "won": "Won", "lost": "Lost"}
DISPUTE_EVENTS = (
	"charge.dispute.created",
	"charge.dispute.closed",
	"payment.dispute.created",
	"payment.dispute.won",
	"payment.dispute.lost",
	"payment.dispute.closed",
	"CUSTOMER.DISPUTE.CREATED",
	"CUSTOMER.DISPUTE.RESOLVED",
)


def is_dispute(event_type: str) -> bool:
	return event_type in DISPUTE_EVENTS


def apply_dispute(event, payload: dict) -> dict:
	"""Act on one dispute event. Returns what was done, for the Webhook Event.

	The event only names the dispute: its status, amount and payment are read from the
	gateway, because anyone who holds the webhook secret can sign a body."""
	from central.billing.gateways.registry import adapter_class

	adapter_key = frappe.db.get_value("Payment Gateway", event.gateway, "adapter_key")
	named = adapter_class(adapter_key).dispute_from_event(payload)
	dispute = named and _dispute_at_gateway(event, named)
	if named and not dispute:
		return {"handled": False, "reason": "not_at_gateway"}
	attempt = attempt_for(dispute and dispute["payment_id"], event.gateway)
	if not attempt:
		return {"handled": False, "reason": "no_matching_attempt"}
	event.payment_attempt = attempt.name
	record_dispute(dispute, attempt)
	invoice = frappe.get_doc("Invoice", attempt.invoice)

	if dispute["status"] == "open":
		_note(invoice, f"Card dispute {dispute['id']} opened for {dispute['amount']} ({dispute['reason']}).")
		return {"handled": True, "result": "noted"}
	if dispute["status"] != "lost":
		_note(invoice, f"Card dispute {dispute['id']} closed: {dispute['status']}.")
		return {"handled": True, "result": dispute["status"]}
	return _apply_lost_dispute(invoice, attempt, dispute)


def _dispute_at_gateway(event, named: dict) -> dict | None:
	"""The dispute as the gateway reports it, when the gateway has it for the payment the event
	names. Otherwise None, with an Error Log: the event is forged, or from another account."""
	from central.billing.payments.charges import adapter_for

	found = adapter_for(event.gateway).get_dispute(named["id"])
	if found and found["payment_id"] == named["payment_id"]:
		return found
	frappe.log_error(
		title="Dispute not confirmed by the gateway",
		message=f"Webhook Event {event.name} names dispute {named['id']} on {event.gateway}.",
		reference_doctype="Webhook Event",
		reference_name=event.name,
	)
	return None


def _apply_lost_dispute(invoice, attempt, dispute: dict) -> dict:
	"""Take back what a lost dispute took, or put it in front of an operator. The gateway can
	send a lost dispute more than once, so a dispute already taken back is left alone."""
	if frappe.db.exists(
		"Refund", {"invoice": invoice.name, "destination": "Dispute", "gateway_refund_id": dispute["id"]}
	):
		return {"handled": True, "result": "already_taken_back"}
	if invoice.status != "Paid":
		_flag(
			invoice,
			f"Card dispute {dispute['id']} lost for {dispute['amount']} on a {invoice.status} invoice.",
		)
		return {"handled": True, "result": "flagged", "invoice_status": invoice.status}
	from central.billing.payments import corrections, refunds

	if attempt.name in refunds.late_captured_attempts(invoice.name):
		_flag(
			invoice,
			f"Card dispute {dispute['id']} lost for {dispute['amount']} on payment "
			f"{attempt.gateway_transaction_id}, which was captured after the invoice was paid.",
		)
		return {"handled": True, "result": "flagged", "late_capture": True}

	lost = {"id": dispute["id"], "payment_id": dispute["payment_id"]}
	if dispute["amount"] + 0.005 < frappe.utils.flt(attempt.amount):
		# Part of the charge: a credit note for that part, and nothing refunded.
		corrections.refund_part(
			invoice.name,
			dispute["amount"],
			f"Card dispute lost for part of the charge ({dispute['reason']})",
			dispute=lost,
		)
		return {"handled": True, "result": "partly_refunded", "invoice": invoice.name}

	corrections.cancel_and_refund(invoice.name, f"Card dispute lost ({dispute['reason']})", dispute=lost)
	return {"handled": True, "result": "cancelled", "invoice": invoice.name}


def record_dispute(dispute: dict, attempt, at=None) -> None:
	"""Keep one Payment Dispute per gateway dispute, at the latest status the gateway gave.
	`at` is when the gateway sent it: now for a live webhook, the event's time for a backfill."""
	at = at or frappe.utils.now_datetime()
	status = DISPUTE_STATUS.get(dispute["status"], "Closed")
	name = frappe.db.get_value(DOCTYPE, {"gateway": attempt.gateway, "dispute_id": dispute["id"]})
	if not name:
		_insert_dispute(dispute, attempt, status, at)
		return

	record = frappe.get_doc(DOCTYPE, name)
	if record.status != "Open" or status == record.status:
		return
	transition(
		record, status, reason=dispute["reason"], correlation=attempt.invoice, amount=dispute["amount"]
	)
	record.closed_at = at
	save_billing_record(record)


def _insert_dispute(dispute: dict, attempt, status: str, at) -> None:
	# A webhook runs as Guest, and no role may create a dispute by hand.
	frappe.get_doc(
		{
			"doctype": DOCTYPE,
			"dispute_id": dispute["id"],
			"status": status,
			"team": attempt.team,
			"invoice": attempt.invoice,
			"payment_attempt": attempt.name,
			"gateway": attempt.gateway,
			"amount": dispute["amount"],
			"currency": attempt.currency,
			"reason": dispute["reason"],
			"opened_at": at,
			"closed_at": None if status == "Open" else at,
		}
	).insert(ignore_permissions=True)


def attempt_for(payment_id: str | None, gateway: str):
	"""The attempt the disputed payment belongs to. An attempt on another gateway is not found."""
	if not payment_id:
		return None
	name = frappe.db.get_value(
		"Payment Attempt", {"gateway_transaction_id": payment_id, "gateway": gateway}, "name"
	)
	return frappe.get_doc("Payment Attempt", name) if name else None


def _note(invoice, text: str) -> None:
	invoice.add_comment("Info", text)


def _flag(invoice, text: str) -> None:
	"""Money the gateway took back that Central has no correction for: an operator decides."""
	_note(invoice, text)
	frappe.log_error(title=f"Dispute needs review on {invoice.name}", message=text)
