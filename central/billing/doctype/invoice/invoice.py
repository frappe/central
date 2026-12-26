# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Invoice — postpaid, in-arrears, immutable once issued.

Naming is INV-YYYY-MM-NNNNN keyed on the billing month (period_end). Line items
are generated once and never updated; corrections are by state (cancel+reissue
before payment; refund / wallet credit after), never by mutation.

`period_key` and `refuse_overlapping_period` enforce the invariant a billing system may
not get wrong: **a team is billed for a day at most once** (ADR 0018, invariant I6). The
key is a derived column with a unique index, so a second bill for the same (team,
period) is refused by the database rather than by whoever remembered to check first. A
team's Project tags show up as a breakdown on the invoice's own line items (`Invoice
Line Item.project`), not as separate invoices.
"""

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.naming import make_autoname
from pypika.terms import Criterion

from central.billing.doctype.billing_run_team.billing_run_team import drafted_month_ends

BILLABLE = "Billable"
CANCELLED = "Cancelled"
OUTSTANDING = "Outstanding"
OVERDUE = "Overdue"
# What a team still owes; leaving one of these is when dunning can let go.
UNSETTLED = (OUTSTANDING, OVERDUE)


# An invoice is issued when collection starts and sets its due date. Before that it is
# held: it is never charged, dunned or counted as owed. Overdue is reached only from an
# issued invoice, so it always has a due date.
def is_issued(invoice) -> bool:
	return bool(invoice.get("due_date"))


def is_cut_before_month_end(invoice) -> bool:
	"""Whether the invoice ends before the last day of its month, so a later invoice bills the rest of the month."""
	end = frappe.utils.getdate(invoice.get("period_end"))
	return end < frappe.utils.get_last_day(end)


def is_owed(invoice) -> bool:
	"""Issued and not settled: what the customer owes."""
	return invoice.status in UNSETTLED and is_issued(invoice)


def is_paid_at_zero(invoice) -> bool:
	"""Paid at a total of 0, so it collected nothing. An incident waiver that covers the whole invoice opens it so."""
	return invoice.status == "Paid" and frappe.utils.flt(invoice.total) <= 0


def issued_filters() -> list[list]:
	"""Invoices collection has started on, settled ones included."""
	return [["due_date", "is", "set"]]


def owed_filters() -> list[list]:
	"""Invoices the customer owes: issued and not settled."""
	return [["status", "in", UNSETTLED], *issued_filters()]


def live_filters() -> list[list]:
	"""Billable invoices that still bill: a cancelled invoice bills nothing, and a Cost Report only records the cost of a trial."""
	return [["invoice_type", "=", BILLABLE], ["status", "!=", CANCELLED]]


def live_criterion(invoice) -> Criterion:
	"""`live_filters` as a query condition on the Invoice table."""
	return (invoice.invoice_type == BILLABLE) & (invoice.status != CANCELLED)


def live_in_month(invoice, month) -> Criterion:
	"""Query condition on the Invoice table: the live invoices of the month that starts on `month`.

	Each invoice of a month starts in it: a cut on the 1st, and the month-end invoice on the day after the cut."""
	return live_criterion(invoice) & invoice.period_start.between(month, frappe.utils.get_last_day(month))


def is_unissued(invoice) -> bool:
	"""`unissued_filters` for one invoice."""
	return invoice.status == OUTSTANDING and not is_issued(invoice)


def unissued_filters() -> list[list]:
	"""Outstanding invoices that collection has not started on yet."""
	return [["status", "=", OUTSTANDING], ["due_date", "is", "not set"]]


def bills_or_forgives_days(invoice) -> Criterion:
	"""Query condition on the Invoice table: no later invoice bills the days of the invoice.

	1. A live invoice bills its days.
	2. A cancelled invoice marked Days Forgiven forgives them: no later invoice bills their plan price or usage."""
	return (invoice.status != CANCELLED) | (invoice.days_forgiven == 1)


def lock_team_billing(team: str) -> None:
	"""Lock the Team row, so the drafts, reissues and incident waivers of one team run one after the other.

	Each takes this lock before it locks the team's invoices, Usage Month rows or waivers, so the second waits and sees what the first committed."""
	frappe.db.get_value("Team", team, "name", for_update=True)


def lock_invoice_team(invoice: str) -> None:
	"""Lock the Team row of an invoice (`lock_team_billing`). A missing invoice locks nothing, so the caller's read of it fails."""
	if team := frappe.db.get_value("Invoice", invoice, "team"):
		lock_team_billing(team)


def period_key_for(team: str, period_start, period_end) -> str:
	"""The live-invoice slot for a (team, period).

	The one place the key's format is spelled out — the controller derives it on every
	save and the backfill patch rewrites history with it, and those two must never
	disagree about what occupies a slot.
	"""
	return f"{team}|{period_start}|{period_end}"


class Invoice(Document):
	def autoname(self):
		month = frappe.utils.getdate(self.period_end or frappe.utils.nowdate())
		self.name = make_autoname(f"INV-{month.year:04d}-{month.month:02d}-.#####")

	def onload(self):
		from central.billing.ingester import push

		self.set_onload("accounting_sync_actions", push.is_offered())
		# The form offers a retry when a gateway refused one of this invoice's refunds.
		self.set_onload(
			"failed_refunds",
			frappe.db.count("Refund", {"invoice": self.name, "status": "Failed", "destination": "Source"}),
		)
		if self.status == "Paid":
			from central.billing.payments.corrections import card_refundable, refundable

			self.set_onload("refundable", refundable(self))
			self.set_onload("card_refundable", card_refundable(self.name))

	def before_insert(self):
		self.refuse_overlapping_period()

	def is_cut_in_open_month(self) -> bool:
		"""Whether a later invoice can still bill the days of this invoice once it is cancelled.

		1. The invoice ends before the last day of its month.
		2. No live or forgiven invoice of the team covers a later day of that month.
		3. The monthly run has not drafted that month, or it failed and drafts it again.

		The caller holds the team lock (`lock_team_billing`). The reads lock, so they see a draft that committed
		while the caller waited for that lock."""
		if not is_cut_before_month_end(self):
			return False
		end = frappe.utils.getdate(self.period_end)
		month_end = frappe.utils.get_last_day(end)
		invoice = frappe.qb.DocType("Invoice")
		later = (
			frappe.qb.from_(invoice)
			.select(invoice.name)
			.where(invoice.team == self.team)
			.where(bills_or_forgives_days(invoice))
			.where(invoice.period_start > end)
			.where(invoice.period_end <= month_end)
			.limit(1)
			.for_update()
		).run()
		return not (later or month_end in drafted_month_ends(self.team, for_update=True))

	def validate(self):
		self.set_period_key()
		self.set_days_forgiven()
		self.set_sync_not_required()

	def set_sync_not_required(self):
		"""An invoice paid at a total of 0 sells nothing, so the accounting system does not get it.

		A fully waived invoice is one. The mark keeps it off the lists of invoices still to send."""
		if (
			self.status == "Paid"
			and not frappe.utils.flt(self.total)
			and self.erpnext_sync_status == "Pending"
		):
			self.erpnext_sync_status = "Not Required"

	def set_days_forgiven(self):
		"""A cancel keeps the days of the invoice off later invoices.

		A cancel that gives the days back clears the mark after the save (`usage_recount.release_invoice`).
		Only the change to Cancelled sets it, so a later save of an invoice that gave its days back keeps it clear."""
		if self.status == CANCELLED and self.has_value_changed("status"):
			self.days_forgiven = 1

	def refuse_overlapping_period(self):
		"""A team is billed for a day at most once, and a forgiven day is not billed again.

		1. An invoice for exactly the period of a live invoice is left to the unique
		   `period_key`, so a worker that loses an insert race yields to the winner.
		2. An invoice that shares any other day with a live invoice is refused.
		3. An invoice that shares any day with a cancelled invoice marked Days Forgiven is refused."""
		# Locked, so two inserts for one team check one after the other.
		lock_team_billing(self.team)
		invoice = frappe.qb.DocType("Invoice")
		other_period = (invoice.period_start != self.period_start) | (invoice.period_end != self.period_end)
		overlap = (
			frappe.qb.from_(invoice)
			.select(invoice.name)
			.where(invoice.team == self.team)
			.where(bills_or_forgives_days(invoice))
			.where(invoice.period_start <= self.period_end)
			.where(invoice.period_end >= self.period_start)
			# A cancelled invoice keeps a key of its own, so the key does not stop a second bill of its period.
			.where((invoice.status == CANCELLED) | other_period)
			.limit(1)
			.for_update()
		).run()
		if overlap:
			frappe.throw(
				_("Invoice {0} already bills or forgives some days of {1} to {2} for team {3}.").format(
					overlap[0][0], self.period_start, self.period_end, self.team
				),
				frappe.ValidationError,
			)

	def update_child_table(self, fieldname, df=None):
		# A status save leaves the lines as they were, so they are not written again.
		if fieldname == "items" and self.has_unchanged_lines():
			return
		super().update_child_table(fieldname, df)

	def has_unchanged_lines(self) -> bool:
		"""The lines hold the same values as the saved invoice.

		The copy before save is read from the database, so any line added, removed or edited
		in memory makes the lists differ and the lines are written."""
		before = self.get_doc_before_save()
		if self.is_new() or not before:
			return False
		return _line_values(self.items) == _line_values(before.items)

	def on_update(self):
		self.restore_team_once_settled()
		self.reopen_adjustments_once_cancelled()

	def restore_team_once_settled(self):
		"""When an unpaid invoice is paid or waived, a team with no other overdue invoice is
		restored: standing back to Current and the servers dunning stopped started again. An
		Outstanding invoice does not hold the restore, since it is not yet overdue and dunning acts on
		it on its own schedule. A cancel does not restore: it is a correction, and the
		reissued invoice is still owed."""
		before = self.get_doc_before_save()
		if not before or before.status not in UNSETTLED or self.status not in ("Paid", "Waived"):
			return
		from central.billing.catalog.subscriptions import restore_after_payment
		from central.billing.payments.settlement import has_overdue_invoice

		if not has_overdue_invoice(self.team):
			restore_after_payment(self.team)

	def reopen_adjustments_once_cancelled(self):
		"""Every cancel makes the adjustments the invoice billed Open again, a cancel and refund too, so the
		invoice that replaces it or the next one bills them. A cancel that forgives the days does not forgive them."""
		before = self.get_doc_before_save()
		if not before or before.status == CANCELLED or self.status != CANCELLED:
			return
		from central.billing.doctype.billing_adjustment.billing_adjustment import reopen

		reopen(self.name)

	def set_period_key(self):
		"""One live invoice per (team, period); cancelled ones step aside.

		A cancelled invoice takes a per-invoice sentinel rather than NULL. Frappe
		coerces an unset Data field to the empty string, and empty strings *collide*
		in a unique index — so "null it on cancel" would let the first cancellation
		through and reject the second. The sentinel is a total function: every invoice
		always has a key, and only live ones compete for the period's slot, so a
		cancel-and-reissue can reclaim it.
		"""
		if self.status == CANCELLED:
			self.period_key = f"{CANCELLED}|{self.name}"
		else:
			self.period_key = period_key_for(self.team, self.period_start, self.period_end)


def _line_values(rows) -> list[tuple]:
	fields = [df.fieldname for df in frappe.get_meta("Invoice Line Item").fields if df.fieldname]
	return [(row.name, tuple(row.get(f) for f in fields)) for row in rows]


def on_doctype_update() -> None:
	# The billing run, its dashboards and the money reports filter on these.
	frappe.db.add_index("Invoice", ["period_end", "status"])
	frappe.db.add_index("Invoice", ["status", "invoice_type"])
	frappe.db.add_index("Invoice", ["erpnext_sync_status"])
