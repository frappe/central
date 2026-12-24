# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Cancel a paid invoice, and give each part of its payment back the way it came.

The operator's request (or a lost dispute) decides and records the plan: the
invoice is cancelled and one Refund is booked per part. The work runs as a chain
of background jobs, one step each, so a step that moves money commits before the
next one starts:

  1. Wallet credit the invoice drew goes back to the wallet.
  2. Each card or UPI charge is refunded at the gateway. A charge lost to a dispute
     is not refunded; the gateway has already taken it back.
  3. The accounting system gets a credit note against the Sales Invoice.
  4. Each refund is recorded there as a payment out, against the credit note.
     Paid-in wallet credit is booked again as an advance with its GST, because the
     accounting system does not restore the GST on an advance for a credit note.
     Promotional credit's settlement is reversed against the credit note.

A partial refund gives back an amount of a paid invoice, which stays Paid. It goes
to the wallet unless a card or UPI charge on the invoice paid at least that much,
and it gets its own credit note for just that amount.
"""

import frappe
from frappe import _

from central.billing.doctype.invoice.invoice import lock_invoice_team
from central.billing.platform.records import save_billing_record
from central.billing.revenue import usage_recount
from central.billing.states import transition

# CGST Act section 34: a credit note is issued by 30 November after the end of the
# financial year of the invoice.
CREDIT_NOTE_DEADLINE = (11, 30)

_UNDER_WAY = "Initiated"
_REFUND_FIELDS = [
	"name",
	"destination",
	"partial",
	"late_capture",
	"amount",
	"net_amount",
	"tax_amount",
	"promotional_amount",
	"status",
	"payment_attempt",
	"attempts",
	"gateway_refund_id",
	"credit_note_id",
	"payment_record_id",
	"advance_id",
	"promotional_record_id",
]
# What of an invoice its refunds' accounting steps read.
_INVOICE_FIELDS = [
	"name",
	"erpnext_invoice",
	"credit_note_id",
	"promotional_record_id",
	"advance_applied",
	"advance_tax_applied",
]


def cancel_and_refund(invoice: str, reason: str, dispute: dict | None = None) -> dict:
	"""Cancel a paid invoice and book what goes back, then start the work.

	`dispute` is a lost chargeback ({id, payment_id}): that charge is recorded as
	lost to the dispute rather than refunded.
	The team is locked first, as a draft locks it, so a refunded cut and a month-end draft see each other. The invoice
	is read with a lock next, so a second refund that waited sees the first one's cancel.
	"""
	lock_invoice_team(invoice)
	doc = frappe.get_doc("Invoice", invoice, for_update=True)
	if doc.status != "Paid":
		frappe.throw(_("Only a paid invoice can be cancelled and refunded."), frappe.ValidationError)
	_check_credit_note_deadline(doc)
	if _is_partly_refunded(invoice):
		frappe.throw(
			_("Part of this invoice is already refunded. Refund the rest in parts instead."),
			frappe.ValidationError,
		)

	for attempt in _captured_attempts(doc.name):
		lost = dispute and attempt.gateway_transaction_id == dispute.get("payment_id")
		_book_refund(
			doc,
			"Dispute" if lost else "Source",
			attempt.amount,
			reason,
			payment_attempt=attempt.name,
			gateway_refund_id=dispute["id"] if lost else None,
		)
	wallet = frappe.utils.flt(doc.credit_applied) + frappe.utils.flt(doc.advance_tax_applied)
	if wallet > 0:
		_book_refund(doc, "Wallet", wallet, reason)

	transition(doc, "Cancelled", reason=reason, actor=frappe.session.user)
	save_billing_record(doc)
	_give_cut_days_back(doc, dispute)
	doc.add_comment("Info", f"Cancelled and refunded: {reason}")
	enqueue_steps(invoice)
	return {"invoice": invoice, "refunds": _refunds(invoice)}


def _give_cut_days_back(doc, dispute: dict | None) -> None:
	"""A refunded cut gives its days to the month-end invoice, as a cancelled one does. A lost dispute forgives them."""
	if not dispute and doc.is_cut_in_open_month():
		usage_recount.release_invoice(doc.name)


def refund_part(
	invoice: str,
	amount,
	reason: str,
	destination: str = "Wallet",
	dispute: dict | None = None,
) -> dict:
	"""Give back `amount` (GST included) of a paid invoice, which stays Paid.

	`destination` is Wallet, or Source for the card or UPI that paid it. A lost dispute
	over part of a charge passes `dispute` ({id, payment_id}) and is not refunded.
	"""
	doc = frappe.get_doc("Invoice", invoice, for_update=True)
	amount = frappe.utils.flt(amount, 2)
	if doc.status != "Paid":
		frappe.throw(_("Only a paid invoice can be refunded."), frappe.ValidationError)
	_check_credit_note_deadline(doc)
	left = refundable(doc)
	if amount <= 0 or amount >= left + 0.005:
		frappe.throw(
			_(
				"Refund less than {0}, what is left of this invoice. To give back all of it, cancel it."
			).format(left),
			frappe.ValidationError,
		)

	values = {"partial": 1}
	if dispute:
		attempt = frappe.db.get_value(
			"Payment Attempt", {"gateway_transaction_id": dispute.get("payment_id")}, "name"
		)
		destination, values["payment_attempt"], values["gateway_refund_id"] = (
			"Dispute",
			attempt,
			dispute.get("id"),
		)
	elif destination == "Source":
		values["payment_attempt"] = _charge_with_room(doc.name, amount)
	elif destination != "Wallet":
		frappe.throw(
			_("A refund goes to the wallet or to the card or UPI that paid."), frappe.ValidationError
		)
	values.update(_split_money_and_promotional(doc, amount, destination))

	_book_refund(doc, destination, amount, reason, **values)
	doc.add_comment("Info", f"Refunded {amount} to the {destination.lower()}: {reason}")
	enqueue_steps(invoice)
	return {"invoice": invoice, "refunds": _refunds(invoice)}


def refundable(doc) -> float:
	"""What of a paid invoice can still be given back."""
	given = frappe.get_all(
		"Refund",
		filters={"invoice": doc.name, "partial": 1, "status": ["!=", "Failed"]},
		pluck="amount",
	)
	return frappe.utils.flt(frappe.utils.flt(doc.total) - sum(frappe.utils.flt(a) for a in given), 2)


def card_refundable(invoice: str) -> float:
	"""The most a single card or UPI charge on this invoice can still refund."""
	return max((room for _name, room in _charges_with_room(invoice)), default=0.0)


def retry_failed_refunds(invoice: str) -> int:
	"""Try again the card or UPI refunds the gateway refused. Returns how many.

	The invoice can be Cancelled, or Paid with a partial refund or a refunded late capture.
	A failed partial refund gave its share back to the invoice, so a retry takes that share
	again only while the invoice still has it."""
	doc = frappe.get_doc("Invoice", invoice, for_update=True)
	failed = frappe.get_all(
		"Refund", filters={"invoice": invoice, "status": "Failed", "destination": "Source"}, pluck="name"
	)
	left = refundable(doc)
	for name in failed:
		refund = frappe.get_doc("Refund", name)
		if refund.partial:
			if frappe.utils.flt(refund.amount) > left + 0.005:
				frappe.throw(
					_("Refund {0} cannot be retried. Only {1} of this invoice is left to refund.").format(
						refund.name, left
					),
					frappe.ValidationError,
				)
			left -= frappe.utils.flt(refund.amount)
		refund.attempts = (refund.attempts or 0) + 1
		transition(refund, _UNDER_WAY, actor=frappe.session.user, correlation=invoice)
		save_billing_record(refund)
	if failed:
		enqueue_steps(invoice)
	return len(failed)


def run_cancellation(invoice: str) -> None:
	"""Background job: take the next step of this invoice's cancellation.

	The accounting system steps run here in Automatic mode only. In Manual mode an operator sends them."""
	from central.billing.ingester.connection import is_automatic
	from central.billing.ingester.locks import hold_until_transaction_ends

	if not hold_until_transaction_ends(f"cancellation::{invoice}"):
		return  # a step is running and queues the one after
	doc = frappe.get_doc("Invoice", invoice)
	step = _next_step(doc, is_automatic())
	if step:
		step()
		enqueue_steps(invoice)


def next_accounting_step(invoice: str):
	"""The next accounting system step of this invoice's refunds, for an operator push, or None.

	Each step records the id it made, so the next call finds the step after it. The gateway
	steps stay with the background job."""
	from central.billing.ingester.locks import hold_until_transaction_ends

	step = _owed_accounting_step(frappe.get_doc("Invoice", invoice), _refunds(invoice))
	if step and not hold_until_transaction_ends(f"cancellation::{invoice}"):
		frappe.throw(_("A refund step of invoice {0} is running. Try again in a minute.").format(invoice))
	return step or None


def get_invoices_with_accounting_steps(team: str) -> list[str]:
	"""The team's invoices that still owe the accounting system a refund step. Reads only."""
	refunds = frappe.get_all(
		"Refund", filters={"team": team}, fields=["invoice", *_REFUND_FIELDS], order_by="creation asc"
	)
	if not refunds:
		return []

	invoices = frappe.get_all(
		"Invoice",
		filters={"name": ["in", {refund.invoice for refund in refunds}]},
		fields=_INVOICE_FIELDS,
		order_by="period_start asc",
	)
	return [
		doc.name
		for doc in invoices
		if _owed_accounting_step(doc, [refund for refund in refunds if refund.invoice == doc.name])
	]


def _next_step(doc, accounting: bool):
	refunds = _refunds(doc.name)
	for refund in refunds:
		if refund.status == _UNDER_WAY:
			return lambda r=refund: _settle(doc, r)
	return _owed_accounting_step(doc, refunds) if accounting else None


def _owed_accounting_step(doc, refunds: list):
	"""The next accounting system step the invoice owes for its refunds, or None.

	An invoice never sent there owes nothing. A late capture was never invoiced, so it gets
	no credit note and no payment out."""
	if not doc.erpnext_invoice:
		return None
	return _accounting_step(doc, [r for r in refunds if not r.late_capture])


def _accounting_step(doc, refunds: list):
	"""The next accounting system step: credit notes, then payments out, then promotional reversals."""
	return _credit_note_step(doc, refunds) or _payment_out_step(doc, refunds)


def _credit_note_step(doc, refunds: list):
	"""A partial refund's own credit note first, then the one credit note of a full refund."""
	for refund in refunds:
		if _is_partial_credit_note_due(refund):
			return lambda r=refund: _partial_credit_note(doc, r)
	if any(not r.partial for r in refunds) and not doc.credit_note_id:
		return lambda: _credit_note(doc)
	return None


def _payment_out_step(doc, refunds: list):
	"""The payment entry of each completed refund, then the promotional reversal of a full one."""
	for refund in refunds:
		if refund.status == "Completed" and not refund.payment_record_id and _money_to_record(doc, refund):
			return lambda r=refund: _record_payment(doc, r)
	for refund in refunds:
		if _is_promotional_reversal_due(doc, refund):
			return lambda r=refund: _reverse_promotional(doc, r)
	return None


def _is_partial_credit_note_due(refund) -> bool:
	return bool(
		refund.partial
		and refund.status == "Completed"
		and not refund.credit_note_id
		and frappe.utils.flt(refund.net_amount)
	)


def _is_promotional_reversal_due(doc, refund) -> bool:
	return bool(
		not refund.partial
		and refund.destination == "Wallet"
		and refund.status == "Completed"
		and doc.promotional_record_id
		and not refund.promotional_record_id
	)


# --- step 1 and 2: Central and the gateway -------------------------------------------


def _settle(doc, refund) -> None:
	"""Give a part back: wallet credit to the wallet, a charge through its gateway."""
	refund = frappe.get_doc("Refund", refund.name)
	if refund.destination == "Wallet" and refund.partial:
		from central.billing.revenue import credits

		# The money part comes back as paid-in credit, with its GST to pay the GST of what it buys.
		# A deadlock fails the whole step, which the job runner runs again, so both parts are booked or neither.
		if frappe.utils.flt(refund.net_amount):
			credits.return_credit(
				doc.team,
				refund.net_amount,
				doc.currency,
				"Refund",
				refund.name,
				f"Refund on invoice {doc.name}",
				paid_in=True,
				tax_amount=refund.tax_amount,
				retry_deadlock=False,
			)
		if frappe.utils.flt(refund.promotional_amount):
			credits.return_credit(
				doc.team,
				refund.promotional_amount,
				doc.currency,
				"Refund",
				refund.name,
				f"Promotional credit back from invoice {doc.name}",
				retry_deadlock=False,
			)
		_finish(refund, "Completed")
	elif refund.destination == "Wallet":
		from central.billing.revenue.invoicing.lifecycle import give_back_wallet

		give_back_wallet(doc)
		_finish(refund, "Completed")
	elif refund.destination == "Dispute":
		_finish(refund, "Completed")  # the gateway already took it back
		_mark_refunded(doc, refund, "dispute")
	else:
		attempt = frappe.get_doc("Payment Attempt", refund.payment_attempt)
		# A retry needs its own key: the gateway would replay the refused answer.
		key = f"{refund.name}-{refund.attempts}" if refund.attempts else refund.name
		result = _adapter(attempt.gateway).refund(attempt, refund.amount, refund.reason or "", key)
		refund.gateway_refund_id = result.gateway_refund_id
		if result.status == "Pending":
			# Accepted, not paid out. The refund webhook or reconciliation finishes it.
			transition(refund, "Pending", actor="refund", correlation=refund.invoice, amount=refund.amount)
			save_billing_record(refund)
			return
		settle_gateway_refund(refund, result.status)


def settle_gateway_refund(refund, status: str) -> str:
	"""Finish a refund the gateway has answered: Completed marks the charge refunded and
	moves the cancellation on; Failed is left for an operator to retry. A refund the gateway
	fails after it completed is flagged for an operator and keeps its state.
	Returns "settled", "flagged" or "unchanged"."""
	if refund.status == "Completed" and status == "Failed":
		return _flag_failed_after_completion(refund)
	if refund.status in ("Completed", "Failed") or status == "Pending":
		return "unchanged"
	_finish(refund, "Completed" if status == "Completed" else "Failed")
	doc = frappe.get_doc("Invoice", refund.invoice)
	if status == "Completed":
		_mark_refunded(doc, refund, "refund")
	else:
		frappe.log_error(
			title=f"Refund failed: {doc.name}",
			message=f"The gateway refused refund {refund.name} ({refund.gateway_refund_id}).",
		)
	return "settled"


def _flag_failed_after_completion(refund) -> str:
	"""The gateway paid the refund out and then failed it, so the customer did not get the
	money. Completed is final here, so an operator decides what to do. The invoice comment
	marks the refund as flagged, so it is flagged once. Returns "flagged" or "unchanged"."""
	# Stripe sends refund.failed and charge.refund.updated for one refund; the second waits here.
	frappe.db.get_value("Refund", refund.name, "name", for_update=True)
	text = (
		f"The gateway failed refund {refund.name} ({refund.gateway_refund_id}) for {refund.amount} "
		"after it reported it as completed. The customer did not get this money back."
	)
	flag_comment = {
		"reference_doctype": "Invoice",
		"reference_name": refund.invoice,
		"comment_type": "Info",
		"content": text,
	}
	# A locking read sees the comment the first job committed; a plain read uses the old snapshot.
	if frappe.db.get_value("Comment", flag_comment, "name", for_update=True):
		return "unchanged"

	frappe.get_doc("Invoice", refund.invoice).add_comment("Info", text)
	frappe.log_error(title=f"Refund failed after completion on {refund.invoice}", message=text)
	return "flagged"


def apply_refund_event(event_name: str) -> dict:
	"""Finish a pending refund from the gateway's refund webhook, or flag a completed refund
	the gateway failed later. The event only names the refund: its status is read from the
	gateway, because anyone who holds the webhook secret can sign a body."""
	from central.billing.gateways.registry import adapter_class
	from central.billing.payments.charges import _mark_event

	event = frappe.get_doc("Webhook Event", event_name)
	adapter_key = frappe.db.get_value("Payment Gateway", event.gateway, "adapter_key")
	found = adapter_class(adapter_key).refund_from_event(frappe.parse_json(event.raw_payload or "{}"))
	name = found and _refund_on_gateway(found["id"], event.gateway)
	if not name:
		_mark_event(event, "Ignored")  # a refund made outside Central, or not ours
		return {"handled": False, "reason": "no_matching_refund"}
	status = _adapter(event.gateway).get_refund_status(found["id"])
	result = settle_gateway_refund(frappe.get_doc("Refund", name), status)
	enqueue_steps(
		frappe.db.get_value("Refund", name, "invoice")
	)  # the credit note and payment record wait on it
	_mark_event(event, "Processed")
	return {"handled": True, "refund": name, "status": status, "result": result}


def _refund_on_gateway(gateway_refund_id: str, gateway: str) -> str | None:
	"""The Refund that gave money back through `gateway` under this gateway refund id."""
	refund = frappe.qb.DocType("Refund")
	attempt = frappe.qb.DocType("Payment Attempt")
	rows = (
		frappe.qb.from_(refund)
		.join(attempt)
		.on(attempt.name == refund.payment_attempt)
		.select(refund.name)
		.where((refund.gateway_refund_id == gateway_refund_id) & (attempt.gateway == gateway))
		.limit(1)
		.run()
	)
	return rows[0][0] if rows else None


def _mark_refunded(doc, refund, actor: str) -> None:
	"""A charge is Refunded once everything it took has gone back."""
	attempt = frappe.get_doc("Payment Attempt", refund.payment_attempt)
	back = frappe.get_all(
		"Refund",
		filters={"payment_attempt": attempt.name, "status": "Completed"},
		pluck="amount",
	)
	if sum(frappe.utils.flt(a) for a in back) + 0.005 >= frappe.utils.flt(attempt.amount):
		transition(attempt, "Refunded", actor=actor, correlation=doc.name, amount=refund.amount)
		save_billing_record(attempt)


def _finish(refund, status: str) -> None:
	transition(refund, status, actor="refund", correlation=refund.invoice, amount=refund.amount)
	refund.completed_at = frappe.utils.now_datetime()
	save_billing_record(refund)


# --- step 3 and 4: the accounting system ---------------------------------------------


def _credit_note(doc) -> None:
	"""The credit note against the Sales Invoice: found if it exists, else made."""
	from central.billing.ingester import connection, invoice_snapshot
	from central.billing.ingester.settings import accounting_settings

	existing = connection.find(
		"Sales Invoice",
		[["return_against", "=", doc.erpnext_invoice], ["is_return", "=", 1], ["docstatus", "=", 1]],
		["name"],
	)
	if existing:
		doc.db_set("credit_note_id", existing[0].name)
		return
	note = connection.post(
		"api/method/erpnext.accounts.doctype.sales_invoice.mapper.make_sales_return",
		{"source_name": doc.erpnext_invoice},
	)
	reason = _reason(doc.name)
	refunded = abs(frappe.utils.flt(note.get("grand_total")))
	note.update(
		{
			"naming_series": accounting_settings().series_credit_note,
			"advances": [],
			"docstatus": 1,
			"remarks": f"Credit note for Central invoice {doc.name}: {reason}",
			**invoice_snapshot.refund_fields(doc, doc.name, f"Refund: {reason}", refunded),
		}
	)
	for key in ("name", "__islocal", "__unsaved"):
		note.pop(key, None)
	doc.db_set("credit_note_id", connection.post("api/resource/Sales Invoice", note).name)


def _partial_credit_note(doc, refund) -> None:
	"""A credit note for this refund's amount only: found if it exists, else made."""
	from central.billing.ingester import connection, invoice_snapshot
	from central.billing.ingester.erpnext_sync import print_fields
	from central.billing.ingester.settings import accounting_settings

	existing = connection.find(
		"Sales Invoice",
		[
			["return_against", "=", doc.erpnext_invoice],
			["remarks", "like", f"%{refund.name}%"],
			["docstatus", "=", 1],
		],
		["name"],
	)
	if existing:
		frappe.db.set_value("Refund", refund.name, "credit_note_id", existing[0].name)
		return
	settings = accounting_settings()
	original = connection.fetch("Sales Invoice", doc.erpnext_invoice) or {}
	taxed = bool(frappe.utils.flt(refund.tax_amount))
	# The invoice's own GST rows, so the credit note reverses the same accounts and rates.
	taxes = (
		[
			{
				"account_head": row.get("account_head"),
				"rate": row.get("rate"),
				"description": row.get("description"),
				"charge_type": "On Net Total",
			}
			for row in (original.get("taxes") or [])
		]
		if taxed
		else []
	)
	reason = frappe.db.get_value("Refund", refund.name, "reason") or "refund"
	note = {
		"doctype": "Sales Invoice",
		"docstatus": 1,
		"is_return": 1,
		"return_against": doc.erpnext_invoice,
		"update_outstanding_for_self": 1,
		"naming_series": settings.series_credit_note,
		**{
			field: original.get(field)
			for field in (
				"company",
				"customer",
				"currency",
				"conversion_rate",
				"debit_to",
				"company_address",
				"company_gstin",
				"customer_address",
				"billing_address_gstin",
				"gst_category",
				"place_of_supply",
			)
		},
		"taxes_and_charges": original.get("taxes_and_charges") if taxed else None,
		"taxes": taxes,
		"items": _refund_rows(original, refund.net_amount, f"Refund: {reason}", doc.currency, settings),
		"disable_rounded_total": 1,
		"ignore_pricing_rule": 1,
		"remarks": f"Credit note for refund {refund.name} of Central invoice {doc.name}: {reason}",
		**print_fields(settings),
		**invoice_snapshot.refund_fields(doc, refund.name, f"Refund: {reason}", refund.net_amount),
	}
	frappe.db.set_value(
		"Refund", refund.name, "credit_note_id", connection.post("api/resource/Sales Invoice", note).name
	)


def _refund_rows(original: dict, amount: float, description: str, currency: str, settings) -> list[dict]:
	"""The rows of a partial credit note. Each Item of the invoice takes its share of the
	refund, so each row reverses the SAC code of what it refunds."""
	from central.billing.ingester.line_items import split_by_item
	from central.billing.ingester.settings import income_account

	items = original.get("items") or [{"item_code": settings.service_item}]
	return [
		{
			"item_code": item_code,
			"description": description,
			"qty": -1,
			"rate": share,
			"income_account": income_account(currency),
			"cost_center": settings.cost_center,
		}
		for item_code, share in split_by_item(items, amount)
	]


def _money_to_record(doc, refund) -> float:
	"""What of this refund left, or re-entered, the accounting system's books."""
	if refund.partial:
		return frappe.utils.flt(frappe.utils.flt(refund.net_amount) + frappe.utils.flt(refund.tax_amount), 2)
	if refund.destination != "Wallet":
		return frappe.utils.flt(refund.amount)
	# Promotional credit never reached the books, so only paid-in credit moves there.
	return frappe.utils.flt(doc.advance_applied) + frappe.utils.flt(doc.advance_tax_applied)


def _record_payment(doc, refund) -> None:
	"""The payment out against the credit note, and for wallet credit a new advance."""
	from central.billing.ingester import connection

	refund = frappe.get_doc("Refund", refund.name)
	amount = _money_to_record(doc, refund)
	if refund.partial:
		# Its own credit note decides, so a paisa of tax rounding cannot leave a balance.
		note = connection.fetch("Sales Invoice", refund.credit_note_id) or {}
		amount = abs(frappe.utils.flt(note.get("grand_total"))) or amount
	existing = connection.find(
		"Payment Entry", [["remarks", "like", f"%{refund.name}%"], ["docstatus", "=", 1]], ["name"]
	)
	payment = existing[0].name if existing else _pay_out(doc, refund, amount)
	refund.db_set("payment_record_id", payment)
	if refund.destination == "Wallet":
		refund.db_set("advance_id", _advance_again(doc, refund, amount))


def _reverse_promotional(doc, refund) -> None:
	"""Take back the promotional account's payment, against the credit note."""
	from central.billing.ingester.erpnext_sync import _promotional_part
	from central.billing.ingester.payment_records import promotional_journal

	customer = frappe.db.get_value("Billing Profile", doc.team, "profile_id")
	name = promotional_journal(
		doc,
		customer,
		doc.credit_note_id,
		_promotional_part(doc),
		f"{doc.name}-promotional-return",
		reverse=True,
	)
	frappe.db.set_value("Refund", refund.name, "promotional_record_id", name)


def _pay_out(doc, refund, amount: float) -> str:
	"""A Payment Entry of type Pay that settles `amount` of the credit note."""
	from central.billing.ingester import connection
	from central.billing.ingester.settings import accounting_settings, wallet_clearing_account

	note = refund.credit_note_id or doc.credit_note_id
	payment = connection.post(
		"api/method/erpnext.accounts.doctype.payment_entry.payment_entry.get_payment_entry",
		{"dt": "Sales Invoice", "dn": note, "party_amount": amount},
	)
	if refund.destination == "Wallet":
		account, reference = wallet_clearing_account(doc.currency), refund.name
	else:
		attempt = frappe.get_doc("Payment Attempt", refund.payment_attempt)
		route = _gateway_row(accounting_settings(), attempt.gateway, attempt.currency)
		account, reference = route.clearing_account, refund.gateway_refund_id
		payment["mode_of_payment"] = route.mode_of_payment
	payment.update(
		{
			"paid_from": account,
			"reference_no": reference,
			"reference_date": frappe.utils.nowdate(),
			"docstatus": 1,
			"remarks": f"{refund.destination} refund {refund.name} for Central invoice {doc.name}",
		}
	)
	for key in ("name", "__islocal", "__unsaved"):
		payment.pop(key, None)
	return connection.post("api/resource/Payment Entry", payment).name


def _advance_again(doc, refund, amount: float) -> str:
	"""Book returned paid-in credit as an advance again, with its GST."""
	from central.billing.ingester import connection, gst
	from central.billing.ingester.settings import (
		accounting_settings,
		advance_account,
		wallet_clearing_account,
	)

	existing = connection.find(
		"Payment Entry",
		[["reference_no", "=", f"{refund.name}-advance"], ["docstatus", "=", 1]],
		["name"],
	)
	if existing:
		name = existing[0].name
	else:
		settings = accounting_settings()
		gst_back = frappe.utils.flt(refund.tax_amount if refund.partial else doc.advance_tax_applied)
		tax = gst.treatment(doc.team, charged_tax=gst_back, invoice=doc)
		name = connection.post(
			"api/resource/Payment Entry",
			{
				"doctype": "Payment Entry",
				"docstatus": 1,
				"naming_series": settings.series_receipt_voucher,
				"payment_type": "Receive",
				"company": settings.company,
				"posting_date": frappe.utils.nowdate(),
				"party_type": "Customer",
				"party": frappe.db.get_value("Billing Profile", doc.team, "profile_id"),
				"paid_from": advance_account(doc.currency),
				"paid_to": wallet_clearing_account(doc.currency),
				"paid_amount": amount,
				"received_amount": amount,
				"reference_no": f"{refund.name}-advance",
				"reference_date": frappe.utils.nowdate(),
				"company_address": settings.company_address,
				"company_gstin": gst.company_gstin(),
				"customer_address": frappe.db.get_value("Billing Profile", doc.team, "address_id"),
				"billing_address_gstin": tax.gstin,
				"gst_category": tax.gst_category,
				"place_of_supply": tax.place_of_supply,
				"taxes": gst.tax_rows(tax.template, paid_amount=amount),
				"remarks": f"Wallet credit returned by refund {refund.name} of Central invoice {doc.name}",
			},
		).name
	# The returned credit in the wallet is backed by this advance from now on.
	source = (
		{"reference_type": "Refund", "reference_name": refund.name}
		if refund.partial
		else {"reference_type": "Invoice", "reference_name": doc.name}
	)
	frappe.db.set_value(
		"Credit Ledger Entry", {**source, "paid_in": 1, "entry_type": "Credit"}, "advance_id", name
	)
	return name


# --- helpers -------------------------------------------------------------------------


def _book_refund(doc, destination: str, amount, reason: str, **values) -> None:
	frappe.get_doc(
		{
			"doctype": "Refund",
			"invoice": doc.name,
			"team": doc.team,
			"amount": frappe.utils.flt(amount, 2),
			"currency": doc.currency,
			"destination": destination,
			"reason": reason,
			"status": _UNDER_WAY,
			"created_at": frappe.utils.now_datetime(),
			**values,
		}
	).insert(ignore_permissions=True)


def _reason(invoice: str) -> str:
	return (
		frappe.db.get_value(
			"Refund", {"invoice": invoice, "late_capture": 0}, "reason", order_by="creation asc"
		)
		or "cancelled"
	)


def _refunds(invoice: str) -> list:
	return frappe.get_all(
		"Refund", filters={"invoice": invoice}, fields=_REFUND_FIELDS, order_by="creation asc"
	)


def _is_partly_refunded(invoice: str) -> bool:
	# A locking read, so a cancel that waited for the team sees a part refund booked meanwhile.
	part = {"invoice": invoice, "partial": 1, "status": ["!=", "Failed"]}
	return bool(frappe.db.get_value("Refund", part, "name", for_update=True))


def _split_money_and_promotional(doc, amount: float, destination: str) -> dict:
	"""`amount` as its money part (net and GST) and its promotional part. A wallet refund gives back money first."""
	promotional = 0.0
	if destination == "Wallet" and not doc.promotional_record_id:
		promotional = max(0.0, frappe.utils.flt(amount - _money_left(doc), 2))
	return {**_split(doc, amount - promotional), "promotional_amount": promotional}


def _money_left(doc) -> float:
	"""What of the invoice was paid with money and has not been refunded yet."""
	from central.billing.ingester.erpnext_sync import _promotional_part

	given = frappe.get_all(
		"Refund",
		filters={"invoice": doc.name, "partial": 1, "status": ["!=", "Failed"]},
		fields=["net_amount", "tax_amount"],
	)
	paid = frappe.utils.flt(doc.total) - _promotional_part(doc)
	refunded = sum(frappe.utils.flt(r.net_amount) + frappe.utils.flt(r.tax_amount) for r in given)
	return max(0.0, frappe.utils.flt(paid - refunded, 2))


def _split(doc, amount: float) -> dict:
	"""`amount` as net and GST, at the invoice's own rate."""
	gst = frappe.utils.flt(doc.output_tax_amount)
	base = frappe.utils.flt(doc.total) - gst
	rate = gst / base if base > 0 else 0
	net = frappe.utils.flt(amount / (1 + rate), 2)
	return {"net_amount": net, "tax_amount": frappe.utils.flt(amount - net, 2)}


def _charges_with_room(invoice: str) -> list[tuple[str, float]]:
	"""Each captured charge on the invoice, with what it can still refund."""
	rooms = []
	for attempt in _captured_attempts(invoice):
		back = frappe.get_all(
			"Refund",
			filters={"payment_attempt": attempt.name, "status": ["!=", "Failed"]},
			pluck="amount",
		)
		rooms.append(
			(attempt.name, frappe.utils.flt(attempt.amount) - sum(frappe.utils.flt(a) for a in back))
		)
	return rooms


def _charge_with_room(invoice: str, amount: float) -> str:
	for name, room in _charges_with_room(invoice):
		if room + 0.005 >= amount:
			return name
	frappe.throw(
		_("No card or UPI charge on this invoice can refund {0}. Refund it to the wallet.").format(amount),
		frappe.ValidationError,
	)


def _captured_attempts(invoice: str) -> list:
	"""The captured charges that paid the invoice. A charge captured after it was paid is left out,
	so a cancellation or a partial refund never books a second refund for it."""
	from central.billing.payments.refunds import late_captured_attempts

	filters = {"invoice": invoice, "status": "Captured"}
	if late := late_captured_attempts(invoice):
		filters["name"] = ["not in", late]
	return frappe.get_all(
		"Payment Attempt", filters=filters, fields=["name", "amount", "gateway", "gateway_transaction_id"]
	)


def _check_credit_note_deadline(doc) -> None:
	"""GST allows a credit note only until 30 November after the invoice's financial year."""
	if not frappe.utils.flt(doc.output_tax_amount):
		return
	issued = frappe.utils.getdate(doc.paid_at or doc.period_end)
	year_end = issued.year + 1 if issued.month > 3 else issued.year  # India's year ends 31 March
	deadline = frappe.utils.getdate(f"{year_end}-{CREDIT_NOTE_DEADLINE[0]:02d}-{CREDIT_NOTE_DEADLINE[1]:02d}")
	if frappe.utils.getdate() > deadline:
		frappe.throw(
			_("A credit note for this invoice was due by {0}, so it can no longer be cancelled.").format(
				frappe.utils.formatdate(deadline)
			),
			frappe.ValidationError,
		)


def _gateway_row(settings, gateway: str, currency: str):
	for row in settings.gateways:
		if row.gateway == gateway and row.currency == currency:
			return row
	raise RuntimeError(f"Billing Settings has no {gateway} {currency} row under Gateway Accounts")


def _adapter(gateway: str):
	from central.billing.gateways.registry import get_adapter

	return get_adapter(frappe.get_doc("Payment Gateway", gateway))


def enqueue_steps(invoice: str) -> None:
	"""Queue the next step of this invoice's cancellation or refund."""
	frappe.enqueue(
		"central.billing.payments.corrections.run_cancellation",
		queue="short",
		job_id=f"cancellation::{invoice}::{frappe.generate_hash(length=6)}",
		enqueue_after_commit=True,
		invoice=invoice,
	)
