# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from central.billing.authz import require_operator
from central.billing.doctype.invoice.invoice import CANCELLED, lock_team_billing
from central.billing.platform.records import save_billing_record
from central.billing.revenue.metered_lines import MAXIMUM_DESCRIPTION
from central.billing.states import record_event, transition

DOCTYPE = "Billing Adjustment"
# The resource type of its invoice line. It is not "bundle", so commitments leave it out.
ADJUSTMENT = "Adjustment"
OPEN, BILLED = "Open", "Billed"


class BillingAdjustment(Document):
	"""An operator charges a team on its next invoice for what an earlier invoice billed too low.

	The team's next draft bills the Open ones (`generate._generate_team_invoice`). A cancel of that invoice makes them Open again
	(`Invoice.on_update`), so the invoice that replaces it bills them."""

	def before_insert(self):
		# Locked as a draft locks it, so a draft bills the adjustment whole or not at all.
		lock_team_billing(self.team)
		# Only the state machine moves it on, so an insert cannot start it Billed or Cancelled.
		self.status, self.invoice = OPEN, None

	def validate(self):
		if not self.is_new():
			return
		if frappe.utils.flt(self.amount) <= 0:
			frappe.throw(
				_("The amount must be more than zero. Use Refund Part on the invoice to give money back."),
				frappe.ValidationError,
			)
		self.validate_against_invoice()

	def after_insert(self):
		record_event(self, "Adjustment Added", reason=self.note, amount=self.amount, category="Invoice")

	def validate_against_invoice(self):
		"""1. The invoice belongs to the team of the adjustment.
		2. The invoice is not cancelled.
		3. The adjustment is in the currency of the invoice, which is the team's billing currency."""
		team, status, self.currency = frappe.db.get_value(
			"Invoice", self.against_invoice, ["team", "status", "currency"]
		)
		if team != self.team:
			frappe.throw(
				_("Invoice {0} does not belong to team {1}.").format(self.against_invoice, self.team),
				frappe.ValidationError,
			)
		if status == CANCELLED:
			frappe.throw(
				_("Invoice {0} is cancelled. Pick the invoice that replaced it.").format(
					self.against_invoice
				),
				frappe.ValidationError,
			)

	@frappe.whitelist(methods=["POST"])
	def cancel_adjustment(self) -> None:
		"""Cancel the adjustment, so no invoice bills it.

		1. Only an operator cancels an adjustment.
		2. Only an Open adjustment is cancelled. A billed one is part of a live invoice.
		3. The team is locked first, as a draft locks it, so no draft bills it while it is cancelled."""
		require_operator()
		lock_team_billing(self.team)
		# A locking read, so a draft that billed it while this cancel waited for the team is seen.
		if frappe.db.get_value(DOCTYPE, self.name, "status", for_update=True) != OPEN:
			frappe.throw(_("Only an Open adjustment can be cancelled."), frappe.ValidationError)
		transition(self, "Cancelled", actor=frappe.session.user)
		save_billing_record(self)


def on_doctype_update() -> None:
	# The draft reads a team's Open adjustments; the list filters by status and resource.
	frappe.db.add_index(DOCTYPE, ["team", "status"])
	frappe.db.add_index(DOCTYPE, ["status"])
	frappe.db.add_index(DOCTYPE, ["resource_type"])


def get_open_lines(team: str) -> tuple[list[dict], list[str]]:
	"""The invoice lines of the team's Open adjustments, and their names, oldest first."""
	adjustments = frappe.get_all(
		DOCTYPE,
		filters={"team": team, "status": OPEN},
		fields=["name", "amount", "resource_type", "against_invoice", "note", "creation"],
		order_by="creation asc",
	)
	return [get_line(adjustment) for adjustment in adjustments], [a.name for a in adjustments]


def get_line(adjustment) -> dict:
	# The accounting system and the console already name the line Adjustment.
	text = " · ".join((adjustment.resource_type, adjustment.against_invoice, adjustment.note))
	return {
		"subscription_resource": None,
		"plan": None,
		"cluster": None,
		"resource_type": ADJUSTMENT,
		"unit": None,
		"description": text[:MAXIMUM_DESCRIPTION],
		"quantity": 1,
		"rate": adjustment.amount,
		"days": 0,
		"charge_date": frappe.utils.getdate(adjustment.creation),
		"amount": frappe.utils.flt(adjustment.amount, 2),
	}


def bill(names: list[str], invoice: str) -> None:
	"""Mark the adjustments an invoice billed."""
	for name in names:
		doc = frappe.get_doc(DOCTYPE, name)
		doc.invoice = invoice
		transition(doc, BILLED, reason=invoice)
		save_billing_record(doc)


def reopen(invoice: str) -> None:
	"""Make the adjustments of a cancelled invoice Open again, so the next invoice bills them."""
	for name in frappe.get_all(DOCTYPE, filters={"invoice": invoice, "status": BILLED}, pluck="name"):
		doc = frappe.get_doc(DOCTYPE, name)
		doc.invoice = None
		transition(doc, OPEN, reason=f"{invoice} was cancelled")
		save_billing_record(doc)
