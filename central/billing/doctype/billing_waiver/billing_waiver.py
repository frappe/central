# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from typing import Literal

import frappe
from frappe import _
from frappe.model.document import Document

from central.billing.authz import require_operator
from central.billing.doctype.invoice.invoice import CANCELLED, UNSETTLED, lock_team_billing
from central.billing.revenue.usage_month_days import invoices_of_days
from central.billing.states import record_event, transition


class BillingWaiver(Document):
	"""An operator takes the charges of some subscriptions of a team off the bill for some days after an incident.

	`revenue.waivers` reads the Active waivers for the plan lines, the usage recount and the invoice."""

	def before_insert(self):
		self.approved_by = frappe.session.user
		# Locked before the invoices are read, as a draft locks it, so the two wait for each other.
		lock_team_billing(self.team)

	def validate(self):
		if not self.is_new():
			self.refuse_change()
			return
		self.validate_dates()
		self.validate_subscriptions()
		self.refuse_settled_invoices()

	def after_insert(self):
		record_event(self, "Charges Waived", reason=self.reason)
		self.reissue_unpaid_invoices()

	def on_trash(self):
		frappe.throw(_("A waiver cannot be deleted. Cancel it instead."), frappe.ValidationError)

	def refuse_change(self):
		"""1. A saved waiver keeps its team, days, subscriptions and reason: they are set only once. Frappe refuses a
		   change to a set-only-once field, the subscriptions table included (`Document.validate_set_only_once`).
		   `test_a_saved_waiver_cannot_be_changed_or_deleted` covers it.
		2. Its status changes only through Cancel Waiver."""
		if self.has_value_changed("status") and not self.flags.cancelling:
			frappe.throw(_("Use Cancel Waiver to cancel a waiver."), frappe.ValidationError)

	def validate_dates(self):
		if frappe.utils.getdate(self.from_date) > frappe.utils.getdate(self.to_date):
			frappe.throw(
				_("The From Date {0} is after the To Date {1}.").format(self.from_date, self.to_date),
				frappe.ValidationError,
			)

	def validate_subscriptions(self):
		"""1. A subscription is in the waiver once.
		2. Every subscription belongs to the team of the waiver."""
		names = [row.subscription for row in self.subscriptions]
		if repeated := next((name for name in names if names.count(name) > 1), None):
			frappe.throw(
				_("Subscription {0} is in the waiver more than once.").format(repeated),
				frappe.ValidationError,
			)

		teams = dict(
			frappe.get_all(
				"Subscription", filters={"name": ["in", names]}, fields=["name", "team"], as_list=True
			)
		)
		if other := next((name for name in names if teams.get(name) != self.team), None):
			frappe.throw(
				_("Subscription {0} does not belong to team {1}.").format(other, self.team),
				frappe.ValidationError,
			)

	def refuse_settled_invoices(self):
		"""Refuse the waiver when a paid or waived invoice of the team bills some of its days.

		A reissue cannot give back money that is already settled. When a settled invoice shares a day with the
		waiver, the message names the latest one, so the operator waives only the days after it."""
		settled = [row for row in self.get_billed_invoices() if row.status not in UNSETTLED]
		if not settled:
			return
		overlapping = [row for row in settled if self.has_shared_days(row)]
		if not overlapping:
			frappe.throw(
				_(
					"Invoice {0} is {1} and bills usage that arrived late for some of these days. Leave those days out of the waiver, and use Refund Part on invoice {0} for that usage."
				).format(settled[0].name, settled[0].status),
				frappe.ValidationError,
			)
		latest = overlapping[-1]
		frappe.throw(
			_(
				"Invoice {0} is {1} and bills some of these days. Waive only the days after {2}, and use Refund Part on invoice {0} for the rest."
			).format(latest.name, latest.status, latest.period_end),
			frappe.ValidationError,
		)

	def reissue_unpaid_invoices(self):
		"""Reissue the team's unpaid invoices that bill some of these days, so each new invoice applies the waiver.

		The waiver is saved first, so the reissue reads it."""
		unpaid = [row.name for row in self.get_billed_invoices() if row.status in UNSETTLED]
		self.reissue_invoices(unpaid, reason=f"Incident waiver {self.name}")

	def reissue_invoices(self, invoices: list[str], reason: str) -> None:
		"""Reissue these invoices in their order, so each new invoice reads the waiver as this request leaves it.

		A failure rolls back the request: the waiver change and every reissue go together."""
		from central.billing.revenue.invoicing.lifecycle import reissue_invoice

		for invoice in invoices:
			reissue_invoice(invoice, reason=reason)
		# A deadlock retry in a reissue rolls back the whole transaction, this waiver change too.
		if frappe.db.get_value(self.doctype, self.name, "status") != self.status:
			frappe.throw(_("Another job changed the invoices of team {0}. Try again.").format(self.team))

	def get_billed_invoices(self) -> list[frappe._dict]:
		"""The team's live invoices that bill some of these days, oldest first.

		1. An invoice whose period shares a day with the waiver.
		2. A later invoice that billed late usage of a waived day of a covered subscription: a value that came after
		   the invoice of the day's period. The Usage Month slots name it."""
		live = self.get_live_invoices()
		usage = self.get_usage_invoices("billed")
		return [row for row in live if self.has_shared_days(row) or row.name in usage]

	def has_shared_days(self, invoice: frappe._dict) -> bool:
		"""Whether the period of an invoice shares a day with the waiver."""
		first, last = frappe.utils.getdate(self.from_date), frappe.utils.getdate(self.to_date)
		return invoice.period_start <= last and invoice.period_end >= first

	def get_used_invoices(self) -> list[frappe._dict]:
		"""The team's live invoices that used this waiver, oldest first.

		1. An invoice with an Invoice Waiver row for the waiver.
		2. A later invoice that left out late usage of a waived day of a covered subscription. The day is not in its
		   period, so it has no row. The Usage Month slots name it."""
		live = self.get_live_invoices()
		used = self.get_invoices_with_rows() | self.get_usage_invoices("waived")
		return [row for row in live if row.name in used]

	def get_live_invoices(self) -> list[frappe._dict]:
		"""The team's live invoices that end on or after the first waived day, oldest first.

		This read and the reads after it lock, so they see an invoice that a draft committed after this transaction
		began. The invoices are locked first, then, on a cancel, their waiver rows, then the Usage Month rows, in the
		order a draft locks them."""
		invoice = frappe.qb.DocType("Invoice")
		return (
			frappe.qb.from_(invoice)
			.select(invoice.name, invoice.status, invoice.period_start, invoice.period_end)
			.where(invoice.team == self.team)
			.where(invoice.status != CANCELLED)
			.where(invoice.period_end >= self.from_date)
			.orderby(invoice.period_start)
			.orderby(invoice.creation)
			.for_update()
		).run(as_dict=True)

	def get_invoices_with_rows(self) -> set[str]:
		"""The team's live invoices that have an Invoice Waiver row for this waiver."""
		invoice = frappe.qb.DocType("Invoice")
		row = frappe.qb.DocType("Invoice Waiver")
		return set(
			(
				frappe.qb.from_(invoice)
				.join(row)
				.on((row.parent == invoice.name) & (row.parenttype == "Invoice"))
				.select(invoice.name)
				.where(invoice.team == self.team)
				.where(invoice.status != CANCELLED)
				.where(row.waiver == self.name)
				.for_update()
			).run(pluck=True)
		)

	def get_usage_invoices(self, mask: Literal["billed", "waived"]) -> set[str]:
		"""The invoices that the Usage Month slots name for a waived day of a covered subscription in `mask`.

		With `billed`, the invoices that billed such a day. With `waived`, the invoices that left it out."""
		subscriptions = [row.subscription for row in self.subscriptions]
		return invoices_of_days(subscriptions, self.from_date, self.to_date, mask)

	@frappe.whitelist(methods=["POST"])
	def cancel_waiver(self) -> None:
		"""Cancel the waiver, and reissue the unpaid invoices that used it, so the new invoices bill its days.

		1. Only an operator cancels a waiver.
		2. Only an Active waiver is cancelled.
		3. A live invoice that used the waiver and is not Outstanding or Overdue refuses the cancel, because a
		   reissue cannot bill settled days again.
		4. The team is locked first, as a draft locks it, so no draft applies the waiver while it is cancelled."""
		require_operator()
		lock_team_billing(self.team)
		if self.status != "Active":
			frappe.throw(_("Waiver {0} is already cancelled.").format(self.name), frappe.ValidationError)
		used = self.get_used_invoices()
		if settled := next((invoice for invoice in used if invoice.status not in UNSETTLED), None):
			frappe.throw(
				_("Invoice {0} is {1} and applied this waiver, so the waiver cannot be cancelled.").format(
					settled.name, settled.status
				),
				frappe.ValidationError,
			)
		self.flags.cancelling = True
		# Only the status changes; the links were checked when the waiver was saved.
		self.flags.ignore_links = True
		transition(self, "Cancelled", reason="cancelled by an operator", actor=frappe.session.user)
		self.save()
		self.reissue_invoices(
			[invoice.name for invoice in used], reason=f"Incident waiver {self.name} cancelled"
		)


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
	require_operator()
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


def on_doctype_update() -> None:
	# Every invoice reads the Active waivers of its team by date.
	frappe.db.add_index("Billing Waiver", ["team", "status", "from_date"])
