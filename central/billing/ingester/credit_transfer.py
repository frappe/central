# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Move the advance of a credit transfer between the two customers in the accounting system.

The credit and the GST paid on it sit in the advance account under the source team's
customer. A Journal Entry moves that amount to the destination team's customer.
"""

import frappe
from frappe import _

from central.billing.ingester import connection
from central.billing.ingester.settings import accounting_settings, advance_account


def enqueue_journal(transfer: str) -> None:
	"""Queue the Journal Entry for a completed transfer, once the transfer commits."""
	if not connection.is_automatic():
		return
	frappe.enqueue(
		"central.billing.ingester.credit_transfer.sync_journal",
		queue="short",
		job_id=f"credit-transfer-journal::{transfer}",
		deduplicate=True,
		enqueue_after_commit=True,
		transfer=transfer,
	)


def sync_journal(transfer: str) -> str | None:
	"""Make sure this transfer has its Journal Entry. Returns its name.

	A failure stays on the transfer, where the operator retries it from Desk."""
	from central.billing.ingester.locks import hold_until_transaction_ends
	from central.billing.platform.records import save_billing_record

	if not connection.enabled() or not hold_until_transaction_ends(f"credit-transfer-journal::{transfer}"):
		return None
	doc = frappe.get_doc("Credit Transfer", transfer)
	if doc.journal_entry:
		return doc.journal_entry

	try:
		doc.journal_entry = _find_journal(doc) or _post_journal(doc)
		doc.error = None
	except Exception as error:
		doc.error = _("Journal Entry failed: {0}").format(connection.error_text(error))
	save_billing_record(doc)
	return doc.journal_entry


def pending_transfer_credit(team: str) -> bool:
	"""Whether this team received transferred credit whose Journal Entry is not booked yet."""
	return bool(
		frappe.get_all(
			"Credit Transfer",
			filters={"to_team": team, "status": "Completed", "journal_entry": ["is", "not set"]},
			limit=1,
		)
	)


def _marker(doc) -> str:
	return f"Central credit transfer {doc.name}"


def _find_journal(doc) -> str | None:
	found = connection.find(
		"Journal Entry", [["cheque_no", "=", _marker(doc)], ["docstatus", "=", 1]], ["name"]
	)
	return found[0].name if found else None


def _post_journal(doc) -> str:
	from central.billing.ingester.customer import ensure_customer

	source, destination = ensure_customer(doc.team), ensure_customer(doc.to_team)
	if not source or not destination:
		frappe.throw(_("Both teams need a customer in the accounting system first."))
	settings = accounting_settings()
	company_currency = None
	if doc.to_currency != doc.currency:
		company_currency = (connection.fetch("Company", settings.company) or {}).get("default_currency")
	return connection.post(
		"api/resource/Journal Entry",
		{
			"doctype": "Journal Entry",
			"docstatus": 1,
			"voucher_type": "Journal Entry",
			"company": settings.company,
			"posting_date": frappe.utils.nowdate(),
			"cheque_no": _marker(doc),
			"cheque_date": frappe.utils.nowdate(),
			"multi_currency": 1,
			"user_remark": f"Credit transfer {doc.name} from {doc.team} to {doc.to_team}",
			"accounts": journal_accounts(doc, source, destination, company_currency),
		},
	).name


def journal_accounts(doc, source: str, destination: str, company_currency: str | None) -> list[dict]:
	"""The two advance rows. A foreign row carries the transfer's rate, so both match in company currency."""
	received, received_tax = doc.get_received()
	sent_total = frappe.utils.flt(frappe.utils.flt(doc.amount) + doc.reserved_tax, 2)
	received_total = frappe.utils.flt(received + received_tax, 2)
	party = {"party_type": "Customer", "is_advance": "Yes"}
	sent = {
		**party,
		"account": advance_account(doc.currency),
		"party": source,
		"debit_in_account_currency": sent_total,
	}
	got = {
		**party,
		"account": advance_account(doc.to_currency),
		"party": destination,
		"credit_in_account_currency": received_total,
	}
	if doc.to_currency == doc.currency:
		return [sent, got]
	if doc.currency == company_currency:
		got["exchange_rate"] = sent_total / received_total
	elif doc.to_currency == company_currency:
		sent["exchange_rate"] = received_total / sent_total
	else:
		frappe.throw(
			_("Neither team bills in the company currency {0}. Post this Journal Entry by hand.").format(
				company_currency
			)
		)
	return [sent, got]
