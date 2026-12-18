# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""ERPNext Sales Invoice sync — async, one-way, non-blocking (issue #17).

After a billable invoice is Paid, a background job pushes a Sales Invoice to
ERPNext (the statutory accounting SOR). Cloud Billing stays the SOR for the
customer-facing balance, so this sync is **strictly outbound** and **failure
isolated**: an ERPNext outage never blocks or rolls back the customer invoice —
it stays Paid, the failure is recorded, and the sync is retried with
exponential backoff (3 attempts) before ops is alerted.

Corrections (refund credit notes, #15) flow *down* the same outbound channel;
nothing is ever read back from ERPNext into billing.
"""

import frappe

from central.billing.ingester import connection, credit_transfer, gst, invoice_snapshot, payment_records
from central.billing.ingester.gst_state_backfill import state_at_issue
from central.billing.ingester.locks import hold_until_transaction_ends
from central.billing.ingester.settings import (
	accounting_settings,
	income_account,
	invoice_series,
	receivable_account,
)
from central.billing.platform.jobs import each_isolated
from central.billing.revenue.tax import has_gst_charged

MAX_ATTEMPTS = 3
BACKOFF_BASE_SECONDS = 60  # 60s, 120s, 240s
NEVER_SENT_BATCH = 100
# A newly paid invoice has its own job queued. The sweep leaves it alone this long.
NEVER_SENT_AFTER_SECONDS = 60 * 60


def enqueue_invoice_sync(invoice: str):
	"""Post-payment hook: queue the ERPNext sync after the transaction commits. Automatic mode only."""
	if not connection.is_automatic():
		return
	frappe.enqueue(
		"central.billing.ingester.erpnext_sync.sync_invoice",
		invoice=invoice,
		enqueue_after_commit=True,
		queue="long",
	)


def sync_invoice(invoice: str) -> dict:
	"""Issue the ERPNext Sales Invoice for a Paid invoice, and record its card payment.

	Never raises into the caller and never touches the customer invoice's status.
	Each step is looked up before it is made, so a retry finishes the job instead
	of repeating it.
	"""
	if skipped := _cannot_start(invoice):
		return skipped
	inv = frappe.get_doc("Invoice", invoice)
	if inv.invoice_type != "Billable":
		return {"skipped": "not_billable"}  # cost_report is not a statutory sale
	if inv.status != "Paid":
		return {"skipped": "not_paid"}
	if reason := _sells_nothing(inv):
		frappe.db.set_value("Invoice", invoice, "erpnext_sync_status", "Not Required")
		return {"skipped": reason}
	if inv.erpnext_invoice and _settled_there(inv):
		return {"skipped": "already_synced"}

	attempt = (inv.erpnext_sync_attempts or 0) + 1
	try:
		customer = _customer_for(inv.team)
		if not inv.erpnext_invoice:
			inv.erpnext_invoice = _issue(inv, customer)
			frappe.db.set_value("Invoice", invoice, "erpnext_invoice", inv.erpnext_invoice)
		if payment_records.card_attempt(inv) and not inv.payment_record_id:
			inv.payment_record_id = payment_records.record_card_payment(inv, customer)
			frappe.db.set_value("Invoice", invoice, "payment_record_id", inv.payment_record_id)
	except Exception as e:
		return _handle_failure(invoice, attempt, connection.error_text(e))

	frappe.db.set_value(
		"Invoice",
		invoice,
		{
			"erpnext_sync_status": "Synced",
			"erpnext_synced_at": frappe.utils.now_datetime(),
			"erpnext_sync_attempts": attempt,
			"erpnext_sync_error": None,
			"erpnext_next_retry_at": None,
		},
	)
	_announce(inv)
	return {
		"synced": inv.erpnext_invoice,
		"payment": inv.payment_record_id,
		"attempt": attempt,
	}


def _announce(inv) -> None:
	"""Tell the team its tax invoice can be downloaded. Not in Manual mode, while an operator checks the sync."""
	from central.billing.platform import notifications

	if connection.is_automatic():
		notifications.notify(inv.team, "Invoice Ready", reference_doctype="Invoice", reference_name=inv.name)


def _cannot_start(invoice: str) -> dict | None:
	if not connection.enabled():
		return {"skipped": "sync_off"}
	if not hold_until_transaction_ends(f"invoice-sync::{invoice}"):
		return {"skipped": "running"}  # a job and an operator push must not issue it twice
	return None


def _settled_there(inv) -> bool:
	"""The card payment, if any, is recorded in the accounting system. Promotional credit never is."""
	return bool(inv.payment_record_id or not payment_records.card_attempt(inv))


def _sells_nothing(inv) -> str | None:
	"""Why the invoice has no sale to record, or None: `Invoice.set_sync_not_required` marked it, or promotional credit paid it."""
	if inv.erpnext_sync_status == "Not Required":
		return "not_required"
	if is_paid_by_free_credit(inv):
		return "free_credit"
	return None


def is_paid_by_free_credit(inv) -> bool:
	"""Whether promotional credit paid the whole invoice, so nothing was sold to record."""
	collectable = frappe.utils.flt(inv.total) - frappe.utils.flt(inv.tds_amount)
	return (
		collectable > 0
		and not payment_records.card_attempt(inv)
		and _promotional_part(inv) >= collectable - 0.01
	)


def _promotional_part(inv) -> float:
	"""Wallet credit on this invoice that no advance backs: promotional credit."""
	return frappe.utils.flt(frappe.utils.flt(inv.credit_applied) - frappe.utils.flt(inv.advance_applied), 2)


def _handle_failure(invoice: str, attempt: int, error: str) -> dict:
	"""Record a failed attempt; schedule a backoff retry or alert ops. The
	customer invoice is never rolled back — it stays Paid."""
	values = {"erpnext_sync_attempts": attempt, "erpnext_sync_error": error[:1000]}
	if attempt >= MAX_ATTEMPTS:
		values["erpnext_sync_status"] = "Failed"
		values["erpnext_next_retry_at"] = None
		frappe.db.set_value("Invoice", invoice, values)
		_alert_ops(invoice, error)
		return {"failed": error, "attempts": attempt}

	backoff = BACKOFF_BASE_SECONDS * (2 ** (attempt - 1))
	values["erpnext_sync_status"] = "Pending"
	values["erpnext_next_retry_at"] = frappe.utils.add_to_date(frappe.utils.now_datetime(), seconds=backoff)
	frappe.db.set_value("Invoice", invoice, values)
	return {"retry_scheduled": True, "attempt": attempt, "backoff_seconds": backoff}


def retry_failed_syncs(now=None) -> list:
	"""Scheduler, in Automatic mode: re-run syncs whose backoff elapsed, and send paid invoices never sent."""
	if not connection.is_automatic():
		return []
	now = now or frappe.utils.now_datetime()
	due = frappe.get_all(
		"Invoice",
		filters=[
			["erpnext_sync_status", "=", "Pending"],
			["erpnext_next_retry_at", "is", "set"],
			["erpnext_next_retry_at", "<=", now],
		],
		pluck="name",
	)
	return each_isolated("Accounting sync retry", "Invoice", due + _never_sent(now), sync_invoice)


def _never_sent(now) -> list[str]:
	"""Paid invoices no sync has tried, such as those paid while the sync was off. Oldest first."""
	return frappe.get_all(
		"Invoice",
		filters=[
			["invoice_type", "=", "Billable"],
			["status", "=", "Paid"],
			["erpnext_sync_status", "=", "Pending"],
			["erpnext_next_retry_at", "is", "not set"],
			["paid_at", "<=", frappe.utils.add_to_date(now, seconds=-NEVER_SENT_AFTER_SECONDS)],
		],
		order_by="paid_at asc",
		limit=NEVER_SENT_BATCH,
		pluck="name",
	)


# --- ERPNext transport ------------------------------------------------------


def _customer_for(team: str) -> str:
	"""The team's customer in ERPNext. Missing one queues its sync and fails this try."""
	from central.billing.ingester.customer import ensure_customer

	customer = ensure_customer(team)
	if not customer:
		raise RuntimeError(f"team {team} has no customer in ERPNext yet; its sync is queued")
	return customer


def _record_state_before_filing(inv) -> None:
	"""Keep the state the Sales Invoice is filed under on the invoice. See `fill_state_for_filing`."""
	if is_state_missing_for_filing(inv):
		fill_state_for_filing(inv)
		frappe.db.set_value(
			"Invoice", inv.name, {"gst_state": inv.gst_state, "gst_state_recorded": 1}, update_modified=False
		)


def is_state_missing_for_filing(inv) -> bool:
	"""An Indian GST invoice issued before states were recorded."""
	return not gst.is_state_recorded(inv) and inv.currency == "INR" and has_gst_charged(inv)


def fill_state_for_filing(inv) -> None:
	"""Set the state at issue on an invoice issued before states were recorded, in memory.

	The state is the one the daily backfill would record, so the two never disagree.
	Only for a new filing: an existing one is read by the backfill instead."""
	if is_state_missing_for_filing(inv):
		inv.gst_state, inv.gst_state_recorded = state_at_issue(inv), 1


def _issue(inv, customer: str) -> str:
	"""The submitted Sales Invoice for this invoice: found if it exists, else created."""
	existing = connection.find(
		"Sales Invoice",
		[["frappe_cloud_invoice_id", "=", inv.name], ["is_return", "=", 0], ["docstatus", "=", 1]],
		["name"],
	)
	if existing:
		return existing[0].name
	_record_state_before_filing(inv)
	return connection.post("api/resource/Sales Invoice", build_sales_invoice(inv, customer)).name


def build_sales_invoice(inv, customer: str) -> dict:
	"""Map the part of a Central invoice paid with money to a submitted ERPNext Sales Invoice.

	Usage paid with promotional credit is left out, so the Sales Invoice closes exactly
	against the advances and the card payment."""
	settings = accounting_settings()
	tax = gst.treatment(inv.team, charged_tax=inv.output_tax_amount, invoice=inv)
	template = tax.template
	income = income_account(inv.currency)
	items = [_item(li, settings, income) for li in inv.items]
	taxes = gst.tax_rows(template)
	promotional = _promotional_part(inv)
	if promotional > 0:
		_keep_the_paid_share(items, taxes, frappe.utils.flt(inv.total) - promotional)
	return {
		"doctype": "Sales Invoice",
		"docstatus": 1,
		"naming_series": invoice_series(inv.team),
		"company": settings.company,
		"customer": customer,
		"currency": inv.currency,
		"debit_to": receivable_account(inv.currency),
		"due_date": frappe.utils.nowdate(),
		"company_address": settings.company_address,
		"company_gstin": gst.company_gstin(),
		"customer_address": frappe.db.get_value("Billing Profile", inv.team, "address_id"),
		"billing_address_gstin": inv.customer_gstin or "",
		"gst_category": _gst_category(inv, tax),
		"place_of_supply": tax.place_of_supply,
		"taxes_and_charges": template,
		"taxes": taxes,
		"items": items,
		"advances": _advances(inv),
		"allocate_advances_automatically": 0,
		"disable_rounded_total": 1,
		"ignore_pricing_rule": 1,
		"remarks": payment_records.marker(inv),
		**print_fields(settings),
		**invoice_snapshot.invoice_fields(inv, promotional),
	}


def print_fields(settings) -> dict:
	"""The letter head and terms an invoice or credit note prints with."""
	terms = connection.fetch("Terms and Conditions", settings.invoice_terms) or {}
	return {
		"letter_head": settings.invoice_letter_head,
		"tc_name": settings.invoice_terms or None,
		"terms": terms.get("terms"),  # not filled in by the accounting system on a save through the API
	}


def _keep_the_paid_share(items: list[dict], taxes: list[dict], paid: float) -> None:
	"""Reprice the lines, tax included, so they add up to exactly what was paid with money.

	The last line takes the rounding remainder, and tax-inclusive rows make the accounting
	system's grand total equal the lines to the paisa."""
	weights = [frappe.utils.flt(item["rate"]) for item in items]
	whole = sum(weights)
	for item, weight in zip(items, weights, strict=True):
		item["rate"] = frappe.utils.flt(paid * weight / whole, 2) if whole else 0
	items[-1]["rate"] = frappe.utils.flt(paid - sum(item["rate"] for item in items[:-1]), 2)
	for row in taxes:
		row["included_in_print_rate"] = 1


def _item(line, settings, income: str) -> dict:
	label = " · ".join(
		x for x in (line.plan or line.resource_type, line.description, line.subscription_resource) if x
	)
	period = f"{line.period_from or ''} to {line.period_to or ''}" if line.period_from else ""
	return {
		"item_code": settings.service_item,
		"description": " · ".join(x for x in (label or "Usage", period) if x),
		"qty": 1,
		"rate": frappe.utils.flt(line.amount),
		"income_account": income,
		"cost_center": settings.cost_center,
	}


def _gst_category(inv, tax) -> str:
	if tax.gst_category == "Overseas" or inv.customer_gstin:
		return tax.gst_category
	return "Unregistered"


def _advances(inv) -> list[dict]:
	"""The advances this invoice's paid top-up credit came from, oldest first."""
	needed = frappe.utils.flt(inv.advance_applied)
	if needed <= 0:
		return []
	pending = frappe.get_all(
		"Credit Ledger Entry",
		filters=[
			["team", "=", inv.team],
			["gateway_payment_id", "is", "set"],
			["advance_id", "is", "not set"],
		],
		limit=1,
	)
	returning = frappe.get_all(
		"Refund",
		filters={
			"team": inv.team,
			"destination": "Wallet",
			"status": "Completed",
			"advance_id": ["is", "not set"],
		},
		pluck="invoice",
	)
	if returning and frappe.get_all(
		"Invoice", filters={"name": ["in", returning], "erpnext_invoice": ["is", "set"]}, limit=1
	):
		pending = True  # credit given back from a cancelled invoice is not an advance yet
	if pending or credit_transfer.pending_transfer_credit(inv.team):
		raise RuntimeError(f"a wallet credit of team {inv.team} has no advance yet; its sync is queued")

	rows = []
	for advance_id in frappe.get_all(
		"Credit Ledger Entry",
		filters=[["team", "=", inv.team], ["advance_id", "is", "set"], ["currency", "=", inv.currency]],
		pluck="advance_id",
		order_by="creation asc",
	):
		unallocated = frappe.utils.flt(
			(connection.fetch("Payment Entry", advance_id) or {}).get("unallocated_amount")
		)
		# The advance is held without its GST, the same as the credit. Its GST comes
		# back to settle this invoice's GST as the credit is used.
		take = min(unallocated, needed)
		if take <= 0:
			continue
		rows.append(
			{
				"reference_type": "Payment Entry",
				"reference_name": advance_id,
				"advance_amount": unallocated,
				"allocated_amount": frappe.utils.flt(take, 2),
			}
		)
		needed = frappe.utils.flt(needed - take, 2)
		if needed <= 0:
			break
	# shortcut: transferred credit sits on a Journal Entry; allocate it here when transfers get used.
	if needed > 0 and frappe.db.exists("Credit Transfer", {"to_team": inv.team, "status": "Completed"}):
		raise RuntimeError(
			f"invoice {inv.name} uses transferred credit, which needs a manual advance allocation"
		)
	return rows


def sales_invoice_pdf(sales_invoice: str) -> bytes:
	"""The statutory invoice as a PDF, rendered by ERPNext with the configured print format."""
	settings = accounting_settings()
	return connection.print_pdf(
		"Sales Invoice", sales_invoice, settings.invoice_print_format, settings.invoice_letter_head
	)


def _alert_ops(invoice: str, error: str):
	"""After the retry budget is spent, surface the failure to ops (not the
	customer — their invoice is Paid and unaffected)."""
	frappe.log_error(
		title=f"ERPNext sync failed: {invoice}",
		message=f"Sales Invoice sync for {invoice} failed after {MAX_ATTEMPTS} attempts: {error}",
	)
	frappe.get_doc("Invoice", invoice).add_comment(
		"Info", f"ERPNext sync failed after {MAX_ATTEMPTS} attempts — queued for ops follow-up."
	)
