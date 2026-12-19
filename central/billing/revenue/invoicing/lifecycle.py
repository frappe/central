# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Phase 2 and the pre-payment corrections, one invoice at a time. `run.py` calls them across a whole period."""

import frappe
from frappe import _

from central.billing.doctype.billing_profile.billing_profile import get_due_date_for, get_payment_date
from central.billing.doctype.invoice.invoice import (
	OUTSTANDING,
	UNSETTLED,
	is_owed,
	is_unissued,
	lock_invoice_team,
	lock_team_billing,
	owed_filters,
	unissued_filters,
)
from central.billing.doctype.payment_attempt.payment_attempt import has_live_attempt
from central.billing.platform.records import save_billing_record
from central.billing.revenue import credits, usage_recount
from central.billing.revenue.dunning import get_suspension_date_after
from central.billing.revenue.invoicing import wallet_draw
from central.billing.revenue.invoicing.generate import generate_team_invoice
from central.billing.revenue.tax import is_internal_team
from central.billing.states import record_event, transition


def open_and_collect(invoice: str, collect: bool = True, refuse_without_method: bool = False) -> dict:
	"""Run the credits-then-card waterfall and claim the invoice for collection atomically.

	1. Apply wallet credits first, under the wallet `FOR UPDATE`, and record `credit_applied` on the invoice.
	2. If credits cover the bill in full, the invoice is settled (`Paid`) with no gateway round-trip.
	3. Otherwise charge the **remainder** to the card (#10) on the team's payment day, or on the day it opens
	   for a cut. A credits-only team with a shortfall is left `Outstanding` for dunning (#14), unless
	   `refuse_without_method` refuses the invoice before it is issued.

	Concurrency: the invoice row is locked FOR UPDATE and only an Outstanding invoice with no due date is
	claimed, so parallel workers never process the same invoice twice. The loser sees the due date and returns."""
	invoice_tbl = frappe.qb.DocType("Invoice")
	rows = (
		frappe.qb.from_(invoice_tbl)
		.select(invoice_tbl.status, invoice_tbl.due_date)
		.where(invoice_tbl.name == invoice)
		.for_update()
		.run(as_dict=True)
	)
	if not rows or not is_unissued(rows[0]):
		return {"invoice": invoice, "claimed": False}

	doc = frappe.get_doc("Invoice", invoice)
	# The run changes only status and amounts; the links were checked when it was drafted.
	doc.flags.ignore_links = True

	# A billable draft waits until it can become a correct statutory invoice. Whatever
	# clears the hold releases it; the monthly run picks up anything a release missed.
	if doc.invoice_type == "Billable":
		if is_internal_team(doc.team):
			return _waive_internal(doc)
		hold = _hold_reason(doc)
		if hold:
			_mark_held(doc, hold)
			return {"invoice": invoice, "claimed": False, "held": HOLD_KEYS[hold]}
		# Re-read now, not at drafting: a GSTIN checked since then changes the tax.
		_retax(doc)

	# Free/trial: a cost_report is computed, never collected: no credits, no charge. It is opened as a record of the subsidy cost.
	if doc.invoice_type == "Cost Report":
		doc.credit_applied = 0
		doc.expected_collection = 0
		doc.due_date = frappe.utils.nowdate()
		record_event(doc, "Invoice Issued", reason="cost report recorded")
		save_billing_record(doc)
		return {"invoice": invoice, "claimed": True, "cost_report": True, "expected_collection": 0}

	# Leg 1 — credits first (only against the collectable amount, gross less TDS).
	collectable = frappe.utils.flt(doc.total) - frappe.utils.flt(doc.tds_amount)
	draw = _draw_wallet(doc, collectable, frappe.utils.flt(doc.output_tax_amount))
	_apply_draw(doc, draw)
	applied = draw.wallet
	# Auto-charge target = gross total, less withheld TDS, less credits and the GST already paid with the top-ups those credits came from.
	doc.expected_collection = frappe.utils.flt(collectable - draw.wallet - draw.gst, 2)
	_set_collection_dates(doc)

	if doc.expected_collection <= 0:
		_settle_paid_by_credit(doc, "credits covered in full", applied)
		return {
			"invoice": invoice,
			"claimed": True,
			"credit_applied": applied,
			"expected_collection": 0,
			"status": "Paid",
		}

	if refuse_without_method:
		_refuse_without_method(doc)
	record_event(doc, "Invoice Issued", reason="collection started", amount=doc.expected_collection)
	save_billing_record(doc)

	# Leg 2 — charge the remainder, walking the team's methods primary→backup
	# (#28). Credits-only teams (no active method) fall through to dunning.
	charge = None
	collect_started = frappe.utils.now_datetime()
	if collect:
		from central.billing.payments import collection

		charge = collection.collect_invoice(invoice)
	_notify_payment_scheduled(invoice, collect_started)

	return {
		"invoice": invoice,
		"claimed": True,
		"credit_applied": applied,
		"expected_collection": doc.expected_collection,
		"status": "Outstanding",
		"charge": charge,
	}


def _set_collection_dates(doc) -> None:
	"""Set the payment, due and suspension dates from today, so a late run never shortens the customer's window.

	A cut is charged on the day it opens, also after a hold. Any other invoice waits for the team's payment day.
	due_date stays put, while dunning.defer_dunning moves dunning_starts_on and suspends_on if we fail to ask."""
	today = frappe.utils.nowdate()
	doc.payment_date = today if doc.is_cut_before_month_end() else get_payment_date(doc.team, today)
	doc.due_date = get_due_date_for(today, doc.payment_date)
	doc.dunning_starts_on = doc.payment_date
	doc.suspends_on = get_suspension_date_after(today, doc.due_date)


def _refuse_without_method(doc) -> None:
	"""Refuse to issue an invoice that credits do not pay in full when the team has no payment method."""
	from central.billing.payments.collection import ordered_methods

	if not ordered_methods(doc.team):
		left = frappe.utils.fmt_money(doc.expected_collection, currency=doc.currency)
		message = _(
			"Team {0} has no payment method, and its credits do not pay this cut. {1} is left to pay. Ask the customer to add a payment method or top up credits."
		)
		frappe.throw(message.format(doc.team, left), frappe.ValidationError)


def _notify_payment_scheduled(invoice: str, collect_started) -> None:
	"""Tell the team what the invoice it just opened charges, and when.

	Only the run that claims the invoice gets here, so the team hears once. It runs after the
	first collection step, which sets a pre-debit time and may trip Action Required."""
	from central.billing.payments.payment_notices import notify_payment_scheduled

	doc = frappe.get_doc("Invoice", invoice)
	if doc.status == OUTSTANDING:
		notify_payment_scheduled(doc, collect_started)


def settle_with_new_credit(team: str) -> list[dict]:
	"""Spend credit that landed after invoices were issued on the team's unpaid invoices, oldest first.

	Credit is drawn only at issue, so without this a top-up made to pay an open invoice
	would sit in the wallet while that invoice was dunned, and pay next month's instead."""
	invoices = frappe.get_all(
		"Invoice",
		filters=[
			*owed_filters(),
			["team", "=", team],
			["invoice_type", "=", "Billable"],
			["expected_collection", ">", 0],
		],
		pluck="name",
		order_by="period_start asc, creation asc",
	)
	return [settle_with_credit(invoice) for invoice in invoices]


def settle_with_credit(
	invoice: str, reason: str = "credit added later covered it", actor: str = "scheduler"
) -> dict:
	"""Pay one unpaid invoice with the wallet, when the wallet covers all of it.

	1. A charge in flight does not stop the credit. If that charge goes through later, it lands on a
	   Paid invoice and is refunded to its source (`charges._mark_invoice_paid`). A capture whose
	   settlement has not landed yet does stop it: that money is already taken.
	2. Credit that covers only part of the invoice stays in the wallet. It is never split
	   with a charge, so the customer pays the whole amount due in one way.
	"""
	from central.billing.payments import charges

	invoice_tbl = frappe.qb.DocType("Invoice")
	frappe.qb.from_(invoice_tbl).select(invoice_tbl.name).where(
		invoice_tbl.name == invoice
	).for_update().run()
	doc = frappe.get_doc("Invoice", invoice)
	doc.flags.ignore_links = True  # only its amounts and status change here
	due = frappe.utils.flt(doc.expected_collection)
	if not is_owed(doc) or due <= 0 or charges.unsettled_capture(invoice):
		return {"invoice": invoice, "applied": 0}

	draw = _draw_wallet(doc, due, wallet_draw.gst_still_due(doc, due))
	if not wallet_draw.is_paid_by(draw, due):
		return {"invoice": invoice, "applied": 0}

	_apply_draw(doc, draw)
	doc.expected_collection = 0
	_settle_paid_by_credit(doc, reason, draw.wallet, actor)
	return {"invoice": invoice, "applied": draw.wallet, "status": "Paid"}


def _apply_draw(doc, draw: frappe._dict) -> None:
	"""Spend a wallet draw on the invoice and add it to what credit has paid of it."""
	if draw.wallet > 0:
		credits.apply_credit(
			doc.team,
			draw.wallet,
			doc.currency,
			reference_type="Invoice",
			reference_name=doc.name,
			note=f"Credit applied to {doc.name}",
		)
	doc.credit_applied = frappe.utils.flt(doc.credit_applied) + draw.wallet
	doc.advance_applied = frappe.utils.flt(doc.advance_applied) + draw.advance
	doc.advance_tax_applied = frappe.utils.flt(doc.advance_tax_applied) + draw.gst


def _settle_paid_by_credit(doc, reason: str, applied: float, actor: str = "scheduler") -> None:
	"""Move an invoice that credit paid in full to Paid and queue it for the ERPNext sync."""
	from central.billing.ingester.erpnext_sync import enqueue_invoice_sync

	doc.paid_at = frappe.utils.now_datetime()
	transition(doc, "Paid", reason=reason, actor=actor, amount=applied)
	save_billing_record(doc)
	enqueue_invoice_sync(doc.name)


def _waive_internal(doc) -> dict:
	"""Waive an internal team's invoice in full: rated for the record, never collected."""
	_retax(doc)
	doc.credit_applied = 0
	doc.expected_collection = 0
	doc.erpnext_sync_status = "Not Required"
	transition(doc, "Waived", reason="internal team", actor="scheduler", amount=doc.total)
	save_billing_record(doc)
	return {"invoice": doc.name, "claimed": True, "status": "Waived", "waived": doc.total}


DETAILS_REMINDER_DAYS = 7

# Hold Reason values, and the keys callers of `open_and_collect` see.
HOLD_KEYS = {
	"Billing Details": "billing_details",
	"Accounting Sync": "accounting_sync",
	"GSTIN Check": "gstin_check",
}


def _draw_wallet(doc, collectable: float, gst_due: float) -> frappe._dict:
	"""What the wallet pays of `collectable`, of which `gst_due` is GST. The wallet stays
	locked until this commits. Nothing to collect draws nothing and locks nothing."""
	if collectable <= 0:
		return frappe._dict(wallet=0, advance=0, gst=0)
	credits.lock_team_wallet(doc.team, doc.currency)
	return wallet_draw.plan_draw(
		credits.credit_lots(doc.team, doc.currency),
		collectable,
		gst_due,
		credits.advance_gst_balance(doc.team, doc.currency),
	)


def _hold_reason(doc) -> str | None:
	"""Why this billable draft must wait, or None when it may be issued.

	Each check also starts whatever clears it.
	"""
	from central.billing.ingester import customer
	from central.billing.revenue import gst_status

	if _hold_for_billing_details(doc):
		return "Billing Details"
	if customer.awaiting_records(doc.team):
		return "Accounting Sync"
	if gst_status.awaiting_check(doc.team):
		return "GSTIN Check"
	return None


def get_hold_reason(team: str) -> str | None:
	"""Why a billable draft of this team would wait now. Unlike `_hold_reason`, it reads only."""
	from central.billing.doctype.billing_profile.billing_profile import get_missing_fields
	from central.billing.ingester import customer
	from central.billing.revenue import gst_status

	if get_missing_fields(team):
		return "Billing Details"
	if customer.is_awaiting_records(team):
		return "Accounting Sync"
	if gst_status.is_awaiting_check(team):
		return "GSTIN Check"
	return None


def _mark_held(doc, hold: str) -> None:
	if doc.hold_reason != hold:
		frappe.db.set_value("Invoice", doc.name, "hold_reason", hold, update_modified=False)
		record_event(doc, "Invoice Held", reason=hold, amount=doc.total)


def _retax(doc) -> None:
	"""Recompute the draft's tax block from the team's current tax standing."""
	from central.billing.revenue.tax import gst_state_at_issue, resolve_tax

	base = frappe.utils.flt(
		frappe.utils.flt(doc.subtotal)
		- frappe.utils.flt(doc.commitment_discount)
		+ frappe.utils.flt(doc.commitment_clawback),
		2,
	)
	doc.update(resolve_tax(doc.team, base))
	doc.total = frappe.utils.flt(base + frappe.utils.flt(doc.output_tax_amount), 2)
	doc.update(gst_state_at_issue(doc.team, doc))
	doc.hold_reason = None


def _hold_for_billing_details(doc) -> bool:
	"""Whether this invoice must wait for billing details, asking for them if so.

	The hourly sweep retries a held invoice, so the ask repeats at most once a week.
	"""
	from central.billing.doctype.billing_profile.billing_profile import get_missing_field_labels
	from central.billing.platform import notifications

	missing = get_missing_field_labels(doc.team)
	if not missing:
		return False
	if _has_asked_for_details_recently(doc.name):
		return True
	notifications.notify(
		doc.team,
		"Billing Details Required",
		message=", ".join(missing),
		reference_doctype="Invoice",
		reference_name=doc.name,
	)
	return True


def _has_asked_for_details_recently(invoice: str) -> bool:
	return bool(
		frappe.db.exists(
			"Billing Notification Log",
			{
				"reference_doctype": "Invoice",
				"reference_name": invoice,
				"event_type": "Billing Details Required",
				"status": "Queued",
				"creation": [">", frappe.utils.add_days(frappe.utils.now_datetime(), -DETAILS_REMINDER_DAYS)],
			},
		)
	)


def held_drafts(team: str | None = None, held_before=None, limit: int | None = None) -> list[dict]:
	"""Billable drafts still waiting to be issued — one team's, or everybody's.

	`held_before` keeps only those whose period closed on or before that date, which
	is how long the invoice has been waiting.
	"""
	filters = [
		*unissued_filters(),
		["invoice_type", "=", "Billable"],
		["period_end", "<=", held_before or frappe.utils.nowdate()],
	]
	if team:
		filters.append(["team", "=", team])
	return frappe.get_all(
		"Invoice",
		filters=filters,
		fields=["name", "team", "total", "currency", "period_end", "hold_reason"],
		order_by="period_end asc",
		limit=limit,
	)


def cancel_invoice(invoice: str, reason: str | None = None, give_days_back: bool | None = None) -> str:
	"""Cancel an invoice that is not paid yet (Outstanding or Overdue).

	Issued line items are never mutated — a correction cancels the whole invoice and reissues a fresh one.
	What the invoice drew from the wallet goes back to it. A paid invoice is cancelled with a refund instead.

	`give_days_back` gives the days back, plan price and usage. None does so only for a cut whose month is
	still open, so the month-end invoice bills them. Any other cancel forgives them (`Invoice.days_forgiven`).

	The team is locked first, as a draft locks it, so a month-end draft and the cancel of a cut see each other.
	The invoice row is locked next, the row a charge locks to claim its attempt, so no charge starts before the cancel.
	The attempts are read with a lock that does not wait (`has_live_attempt`): a payment being recorded refuses at once."""
	lock_invoice_team(invoice)
	doc = frappe.get_doc("Invoice", invoice, for_update=True)
	if doc.status == "Paid":
		frappe.throw(
			_("A paid invoice cannot be cancelled on its own — cancel and refund it instead."),
			frappe.ValidationError,
		)
	if doc.status == "Cancelled":
		return invoice
	# Read before the attempts and the wallet: phase 2 locks the month-end invoice, the wallet, then inserts its attempt.
	if give_days_back is None:
		give_days_back = doc.is_cut_in_open_month()
	if has_live_attempt(invoice):
		frappe.throw(
			_("A card or UPI payment for this invoice is under way or taken. Settle or refund it first."),
			frappe.ValidationError,
		)
	transition(doc, "Cancelled", reason=reason, actor=frappe.session.user)
	save_billing_record(doc)
	give_back_wallet(doc)
	if give_days_back:
		usage_recount.release_invoice(invoice)
	if reason:
		doc.add_comment("Info", f"Cancelled: {reason}")
	return invoice


def waive_for_internal_team(team: str) -> list[str]:
	"""Waive a team's unpaid invoices once it is internal, and give back what they drew from the wallet.

	An invoice with a card or UPI payment under way or taken is left for an operator."""
	waived = []
	for name in frappe.get_all(
		"Invoice",
		filters=[*owed_filters(), ["team", "=", team]],
		pluck="name",
	):
		# Collectors claim a payment under this lock, so check for one only once it is held.
		doc = frappe.get_doc("Invoice", name, for_update=True)
		if doc.status not in UNSETTLED or frappe.db.exists(
			"Payment Attempt", {"invoice": name, "status": ["in", ["Initiated", "Authorised", "Captured"]]}
		):
			continue
		doc.erpnext_sync_status = "Not Required"
		transition(doc, "Waived", reason="team marked internal", actor=frappe.session.user, amount=doc.total)
		save_billing_record(doc)
		give_back_wallet(doc)
		waived.append(name)
	return waived


def settle_internal_teams() -> list[str]:
	"""Waive every internal team's unpaid invoices, so no collection run reaches them."""
	internal = frappe.get_all("Billing Profile", filters={"is_internal": 1}, pluck="team")
	if not internal:
		return []
	teams = frappe.get_all(
		"Invoice",
		filters=[*owed_filters(), ["team", "in", internal]],
		pluck="team",
		distinct=True,
	)
	return [name for team in teams for name in _waive_unless_wallet_drifted(team)]


def _waive_unless_wallet_drifted(team: str) -> list[str]:
	"""A wallet short of its ledger refuses the credit back; leave that team to an operator."""
	frappe.db.savepoint("waive_internal_team")
	try:
		return waive_for_internal_team(team)
	except credits.WalletDrift:
		frappe.db.rollback(save_point="waive_internal_team")
		frappe.log_error(title=f"Unpaid invoices of internal team {team} were not waived")
		return []


def give_back_wallet(doc) -> None:
	"""Return what the invoice drew from the wallet, each part as the credit it was.

	Every caller books inside its own transaction, so a deadlock fails that transaction and is not booked alone."""
	paid_in = frappe.utils.flt(doc.advance_applied)
	promotional = frappe.utils.flt(frappe.utils.flt(doc.credit_applied) - paid_in, 2)
	booking = {
		"currency": doc.currency,
		"reference_type": "Invoice",
		"reference_name": doc.name,
		"note": f"Returned from cancelled invoice {doc.name}",
		"retry_deadlock": False,
	}
	if paid_in > 0:
		tax = frappe.utils.flt(doc.advance_tax_applied)
		credits.return_credit(doc.team, paid_in, **booking, paid_in=True, tax_amount=tax)
	if promotional > 0:
		credits.return_credit(doc.team, promotional, **booking)


def reissue_invoice(invoice: str, reason: str | None = None) -> str | None:
	"""Cancel an invoice and give its days back, so a new invoice bills the same period again from current data.

	The team is locked first, as a draft and a waiver lock it. A cut is never skipped as below the minimum,
	so neither is its reissue. Returns the new invoice name, or None when there is nothing to bill."""
	doc = frappe.get_doc("Invoice", invoice)
	lock_team_billing(doc.team)
	cancel_invoice(invoice, reason=reason, give_days_back=True)
	is_cut = doc.is_cut_before_month_end()
	return generate_team_invoice(doc.team, doc.period_start, doc.period_end, issue_below_minimum=is_cut)
