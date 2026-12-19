# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from pypika.terms import Criterion

from central.billing.authz import require_operator
from central.billing.doctype.invoice.invoice import CANCELLED, UNSETTLED, lock_team_billing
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
		"""1. A saved waiver keeps its team, days, subscriptions and reason: they are set only once.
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

		A reissue cannot give back money that is already settled, so the operator waives only the later days."""
		invoice = frappe.qb.DocType("Invoice")
		settled = self.get_overlapping_invoices(invoice.status.notin([CANCELLED, *UNSETTLED]))
		if not settled:
			return
		# The latest one, so the days after it are free of settled invoices.
		latest = settled[-1]
		frappe.throw(
			_(
				"Invoice {0} is {1} and bills some of these days. Waive only the days after {2}, and use Refund Part on invoice {0} for the rest."
			).format(latest.name, latest.status, latest.period_end),
			frappe.ValidationError,
		)

	def reissue_unpaid_invoices(self):
		"""Reissue the team's unpaid invoices that bill some of these days, so each new invoice applies the waiver.

		The waiver is saved first, so the reissue reads it. A failure rolls back the request: the waiver and
		every reissue go together."""
		from central.billing.revenue.invoicing.lifecycle import reissue_invoice

		invoice = frappe.qb.DocType("Invoice")
		for unpaid in self.get_overlapping_invoices(invoice.status.isin(UNSETTLED)):
			reissue_invoice(unpaid.name, reason=f"Incident waiver {self.name}")
		# A deadlock retry in a reissue rolls back the whole transaction, this waiver too.
		if not frappe.db.exists(self.doctype, self.name):
			frappe.throw(
				_("Another job changed the invoices of team {0}. Save the waiver again.").format(self.team)
			)

	def get_overlapping_invoices(self, status: Criterion) -> list[frappe._dict]:
		"""The team's invoices in a `status` whose period shares a day with the waiver, oldest first.

		The read locks, so it sees an invoice that a draft committed after this transaction began."""
		invoice = frappe.qb.DocType("Invoice")
		return (
			frappe.qb.from_(invoice)
			.select(invoice.name, invoice.status, invoice.period_end)
			.where(invoice.team == self.team)
			.where(status)
			.where(invoice.period_start <= self.to_date)
			.where(invoice.period_end >= self.from_date)
			.orderby(invoice.period_start)
			.orderby(invoice.creation)
			.for_update()
		).run(as_dict=True)

	def get_live_invoice(self) -> str | None:
		"""A live invoice that applied this waiver, or None. The read locks, as `get_overlapping_invoices` does."""
		invoice = frappe.qb.DocType("Invoice")
		row = frappe.qb.DocType("Invoice Waiver")
		found = (
			frappe.qb.from_(row)
			.join(invoice)
			.on(invoice.name == row.parent)
			.select(invoice.name)
			.where((row.parenttype == "Invoice") & (row.waiver == self.name) & (invoice.status != CANCELLED))
			.where(invoice.team == self.team)
			.limit(1)
			.for_update()
		).run(pluck=True)
		return found[0] if found else None

	@frappe.whitelist(methods=["POST"])
	def cancel_waiver(self) -> None:
		"""Cancel the waiver, so invoices made after it bill its days again.

		1. Only an operator cancels a waiver.
		2. A waiver that a live invoice applied stays. A reissue applies it again, so that invoice is cancelled first."""
		require_operator()
		lock_team_billing(self.team)
		if invoice := self.get_live_invoice():
			frappe.throw(
				_(
					"Invoice {0} applied this waiver, so it cannot be cancelled. Cancel the invoice first."
				).format(invoice),
				frappe.ValidationError,
			)
		self.flags.cancelling = True
		# Only the status changes; the links were checked when the waiver was saved.
		self.flags.ignore_links = True
		transition(self, "Cancelled", reason="cancelled by an operator", actor=frappe.session.user)
		self.save()


def on_doctype_update() -> None:
	# Every invoice reads the Active waivers of its team by date.
	frappe.db.add_index("Billing Waiver", ["team", "status", "from_date"])
