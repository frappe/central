# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from central.billing.payments import charges, collection
from central.billing.revenue import credits
from central.billing.states import record_event

WALLET = "wallet"


def get_settle_options(invoice: str) -> dict:
	"""What an operator can settle this invoice with now: each active method, and the wallet."""
	inv = frappe.get_doc("Invoice", invoice)
	_require_settleable(inv)
	due = frappe.utils.flt(inv.expected_collection)
	return {
		"invoice": inv.name,
		"currency": inv.currency,
		"due": due,
		"methods": [_method_option(method, inv) for method in collection.ordered_methods(inv.team)],
		"wallet_balance": credits.get_balance(inv.team, inv.currency)["balance"],
	}


def settle(invoice: str, payment_method: str, reason: str) -> dict:
	"""Charge the invoice now with one of the team's methods, or pay it from the wallet."""
	reason = (reason or "").strip()
	if not reason:
		frappe.throw(_("Give a reason for settling this invoice now."), frappe.ValidationError)

	inv = frappe.get_doc("Invoice", invoice)
	_require_settleable(inv)
	if payment_method == WALLET:
		result = _settle_from_wallet(inv, reason)
	else:
		result = _charge(inv, payment_method)

	record_event(
		inv,
		"Settled by Operator",
		reason=reason,
		amount=inv.expected_collection,
		category="Payment",
		payload={
			"payment_method": payment_method,
			"status": result.get("status"),
			"attempt": result.get("attempt"),
		},
	)
	return result


def _require_settleable(inv) -> None:
	if reason := charges.uncollectable_reason(inv):
		frappe.throw(
			_(
				"Invoice {0} cannot be settled now ({1}). Only an issued Outstanding or Overdue invoice with an amount due can."
			).format(inv.name, reason),
			frappe.ValidationError,
		)
	if charges.in_flight_attempt(inv.name):
		frappe.throw(
			_("A charge for invoice {0} is already under way. Wait for it to finish.").format(inv.name),
			frappe.ValidationError,
		)


def _method_option(method, inv) -> dict:
	"""One method, and why it cannot be charged now without the customer, when it cannot."""
	return {
		"name": method.name,
		"label": method.display_label or method.name,
		"gateway": method.gateway,
		"is_chargeable": not (reason := _refusal(method, inv)),
		"reason": reason,
	}


def _refusal(method, inv) -> str | None:
	"""Why this method cannot be charged now, or None. The pre-debit notice is never skipped."""
	from central.billing.payments import emandate

	due = frappe.utils.flt(inv.expected_collection)
	adapter = charges.adapter_for(method.gateway)
	if not charges.is_silent_debit_allowed(adapter, method.gateway, method.name, inv.currency, due):
		return _("Over what this method can take without the customer.")
	if emandate.is_notice_required(inv, method.gateway) and not _is_notice_window_over(inv):
		return _("This rail needs the pre-debit notice first. Collection sends it before it charges.")
	return None


def _is_notice_window_over(inv) -> bool:
	charge_after = inv.predebit_charge_after
	return bool(charge_after) and frappe.utils.now_datetime() >= frappe.utils.get_datetime(charge_after)


def _charge(inv, payment_method: str) -> dict:
	method = next((m for m in collection.ordered_methods(inv.team) if m.name == payment_method), None)
	if not method:
		frappe.throw(
			_("{0} is not an active payment method of team {1}.").format(payment_method, inv.team),
			frappe.ValidationError,
		)
	option = _method_option(method, inv)
	if not option["is_chargeable"]:
		frappe.throw(
			_("{0} cannot be charged now. {1} Send the customer a payment link instead.").format(
				option["label"], option["reason"]
			),
			frappe.ValidationError,
		)
	# on_session: an operator acts on purpose, so the team's collection mode stays as it is.
	return charges.pay_invoice(inv.name, payment_method=method.name, gateway=method.gateway, on_session=True)


def _settle_from_wallet(inv, reason: str) -> dict:
	from central.billing.revenue.invoicing.lifecycle import settle_with_credit

	result = settle_with_credit(inv.name, reason=reason, actor=frappe.session.user)
	if not result["applied"]:
		frappe.throw(
			_("The wallet does not cover all of invoice {0}. Charge a payment method instead.").format(
				inv.name
			),
			frappe.ValidationError,
		)
	return result
