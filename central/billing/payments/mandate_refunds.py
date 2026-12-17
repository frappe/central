# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from central.billing.platform.jobs import each_isolated

# An owed refund is retried this long after the setup. It covers refunds refused since 26 Oct 2026.
RETRY_DAYS = 60
PAGE_SIZE = 200
REFUNDED = "refunded"
WAITING = "waiting"


def queue_authorisation_refund(method, payment: dict) -> None:
	"""Record the authorisation payment on the method, and queue its refund once captured.
	One still authorized is refunded by the hourly job after the setup order captures it."""
	if not method.authorisation_payment_id:
		method.db_set("authorisation_payment_id", payment["id"], update_modified=False)
	if payment.get("status") == "captured":
		queue_owed_refund(method)


def queue_owed_refund(method) -> None:
	"""Queue the refund of the method's authorisation payment, unless it is refunded already.
	The job reads the payment first, so one still authorized waits for the hourly job."""
	if method.authorisation_refunded_at:
		return
	frappe.enqueue(
		"central.billing.payments.mandate_refunds.refund_owed_authorisation",
		payment_method=method.name,
		job_id=f"mandate-authorisation-refund::{method.authorisation_payment_id}",
		deduplicate=True,
		enqueue_after_commit=True,
	)


def refund_owed_authorisations() -> int:
	"""Hourly: refund each authorisation payment that is still owed."""
	since = frappe.utils.add_days(frappe.utils.now_datetime(), -RETRY_DAYS)
	names = frappe.get_all(
		"Payment Method",
		filters={
			"authorisation_payment_id": ["is", "set"],
			"authorisation_refunded_at": ["is", "not set"],
			"creation": [">=", since],
		},
		pluck="name",
		limit=PAGE_SIZE,
	)
	each_isolated("Mandate authorisation refund", "Payment Method", names, refund_owed_authorisation)
	return len(names)


def refund_owed_authorisation(payment_method: str) -> None:
	"""Refund the method's authorisation payment when it is still owed, and record the outcome.

	1. A refund the gateway refuses is recorded on the method, and the hourly job tries again.
	2. The first refusal also goes to the operators, with the gateway's error.
	"""
	method = frappe.get_doc("Payment Method", payment_method)
	if not method.authorisation_payment_id or method.authorisation_refunded_at:
		return
	try:
		payment = _adapter(method.gateway).get_payment(method.authorisation_payment_id)
		outcome = refund_authorisation(method, payment)
	except Exception as error:
		_record_failure(method, error)
		return
	if outcome == REFUNDED:
		frappe.db.set_value(
			"Payment Method",
			method.name,
			{"authorisation_refunded_at": frappe.utils.now_datetime(), "authorisation_refund_error": None},
			update_modified=False,
		)


def refund_authorisation(method, payment: dict) -> str:
	"""Refund an authorisation payment, as the gateway reports it. WAITING while it is not captured.

	A payment refunded already, by Central or by hand in the gateway's dashboard, is not
	refunded again. Raises when the gateway refuses the refund."""
	paise = frappe.utils.flt(payment.get("amount"))
	if payment.get("status") == "authorized":
		return WAITING
	if paise and frappe.utils.flt(payment.get("amount_refunded")) >= paise:
		return REFUNDED

	result = _adapter(method.gateway).refund(
		frappe._dict(gateway_transaction_id=payment["id"]),
		paise / 100,
		reason="Mandate authorisation",
		idempotency_key=f"mandate-authorisation-{payment['id']}",
	)
	if not result.success:
		# nosemgrep: central-untranslated-exception -- an operator reads it on the method or in the alert
		raise frappe.ValidationError(f"Gateway refund status: {result.status}. Gateway answer: {result.raw}")
	return REFUNDED


def _record_failure(method, error: Exception) -> None:
	"""Keep the gateway's full error on the method, to share with its support.

	1. Each new error adds a comment. The same error on a later try adds none.
	2. The first failure also goes to the operators."""
	message = f"{type(error).__name__}: {error}"
	if message != method.authorisation_refund_error:
		method.add_comment(
			"Comment",
			f"Authorisation payment {method.authorisation_payment_id} on {method.gateway} was not refunded. "
			f"Gateway error: {message}. It is tried again every hour.",
		)
	if not method.authorisation_refund_error:
		_alert_operators(method, message)
	frappe.db.set_value(
		"Payment Method", method.name, "authorisation_refund_error", message, update_modified=False
	)


def _alert_operators(method, message: str) -> None:
	from central.billing.platform.alerts import notify_operators

	alert = {
		"alert": "mandate_authorisation_refund",
		"meaning": _("A mandate's authorisation payment was not refunded. Central tries again every hour."),
		"subject": method.name,
		"doctype": "Payment Method",
		"team": method.team,
		"detail": _("Payment {0}: {1}").format(method.authorisation_payment_id, message),
	}
	try:
		notify_operators(_("Billing: authorisation refund failed"), [alert])
	except Exception:
		frappe.log_error(title="Mandate authorisation refund alert not sent")


def _adapter(gateway: str):
	from central.billing.gateways.registry import get_adapter

	return get_adapter(frappe.get_doc("Payment Gateway", gateway))
