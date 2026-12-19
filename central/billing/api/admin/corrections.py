# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Admin actions on an invoice: cut one now, settle it now, cancel it, or cancel it and refund the money.

Also the subscription search of the incident waiver form."""

import frappe
from frappe import _

from central.billing import authz


@frappe.whitelist(methods=["POST"])
def cut_invoice(team: str, reason: str) -> dict:
	"""Bill a team now for this month up to today, and start to collect the invoice."""
	authz.require_operator()
	from central.billing.revenue.invoicing.cut import cut_invoice as cut

	if not (reason or "").strip():
		frappe.throw(_("Give a reason for the cut."), frappe.ValidationError)
	return cut(team, reason.strip())


@frappe.whitelist()
def search_team_subscriptions(
	doctype: str, txt: str, searchfield: str, start: int, page_len: int, filters: dict
) -> list[list[str | None]]:
	"""The link query of the waiver form: the team's subscriptions, with the server or service and the plan.

	The standard link search hides a disabled subscription, but a waiver can also cover a server that the customer
	paused or cancelled after the incident. Subscriptions are named by a hash, so the list also shows and searches
	the server or service and the plan.

	1. Only an operator searches.
	2. Without a team in `filters`, the list is empty.
	3. `txt` matches the name, server, service or plan. Enabled subscriptions come first, then the newest."""
	authz.require_operator()
	if not (team := filters.get("team")):
		return []

	pattern = f"%{txt}%"
	return frappe.get_list(
		"Subscription",
		filters={"team": team},
		or_filters=[[field, "like", pattern] for field in ("name", "server_id", "service_subject", "plan")],
		fields=["name", "server_id", "service_subject", "plan"],
		order_by="enabled desc, creation desc, name asc",
		limit_start=start,
		limit_page_length=page_len,
		as_list=True,
	)


@frappe.whitelist(methods=["GET"])
def get_settle_options(invoice: str) -> dict:
	"""The team's active methods, which of them can be charged now, and the wallet balance."""
	authz.require_operator()
	from central.billing.payments import operator_settle

	return operator_settle.get_settle_options(invoice)


@frappe.whitelist(methods=["POST"])
def settle_invoice(invoice: str, payment_method: str, reason: str) -> dict:
	"""Charge an issued unpaid invoice now with one method, or pay it from the wallet."""
	authz.require_operator()
	from central.billing.payments import operator_settle

	return operator_settle.settle(invoice, payment_method, reason)


@frappe.whitelist(methods=["POST"])
def cancel_invoice(invoice: str, reason: str) -> dict:
	"""Cancel an unpaid invoice. What it drew from the wallet goes back."""
	authz.require_operator()
	from central.billing.revenue.invoicing.lifecycle import cancel_invoice as cancel

	if not (reason or "").strip():
		frappe.throw(_("Give a reason for the cancellation."), frappe.ValidationError)
	cancel(invoice, reason=reason.strip())
	return {"invoice": invoice, "status": frappe.db.get_value("Invoice", invoice, "status")}


@frappe.whitelist(methods=["POST"])
def cancel_and_refund(invoice: str, reason: str) -> dict:
	"""Cancel a paid invoice: a credit note, and each part of the payment given back."""
	authz.require_operator()
	from central.billing.payments.corrections import cancel_and_refund as cancel

	if not (reason or "").strip():
		frappe.throw(_("Give a reason for the cancellation."), frappe.ValidationError)
	return cancel(invoice, reason.strip())


@frappe.whitelist(methods=["POST"])
def retry_failed_refunds(invoice: str) -> dict:
	"""Try again the card or UPI refunds a gateway refused for this invoice."""
	authz.require_operator()
	from central.billing.payments.corrections import retry_failed_refunds as retry

	return {"invoice": invoice, "retried": retry(invoice)}


@frappe.whitelist(methods=["POST"])
def refund_part(invoice: str, amount: float, destination: str, reason: str) -> dict:
	"""Give back part of a paid invoice, to the wallet or to the card or UPI that paid it."""
	authz.require_operator()
	from central.billing.payments.corrections import refund_part as refund

	if not (reason or "").strip():
		frappe.throw(_("Give a reason for the refund."), frappe.ValidationError)
	return refund(invoice, amount, reason.strip(), destination=destination)


@frappe.whitelist(methods=["POST"])
def mark_usage_credited(correction: str, reason: str) -> dict:
	"""Record that the credit note a lower usage value asked for was issued."""
	authz.require_operator()
	from central.billing.revenue.usage_corrections import mark_credited

	if not (reason or "").strip():
		frappe.throw(
			_("Name the credit note or refund that settled this correction."), frappe.ValidationError
		)
	mark_credited(correction, reason.strip())
	return {
		"correction": correction,
		"status": frappe.db.get_value("Usage Month Correction", correction, "status"),
	}


@frappe.whitelist(methods=["POST"])
def mark_usage_billed_by_hand(correction: str, reason: str) -> dict:
	"""Record that what a reissued usage correction added was billed by hand."""
	# Platform staff only: it closes a readiness M7 row, so a team must never clear its own debt.
	authz.require_operator()
	from central.billing.revenue.usage_corrections import mark_billed_by_hand

	if not (reason or "").strip():
		frappe.throw(_("Name the invoice that billed this correction by hand."), frappe.ValidationError)
	mark_billed_by_hand(correction, reason.strip())
	return {
		"correction": correction,
		"status": frappe.db.get_value("Usage Month Correction", correction, "status"),
	}
