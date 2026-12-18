# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from datetime import datetime

import frappe
from frappe import _
from frappe.model.document import Document

from central.billing import authz
from central.billing.catalog.entitlements import team_currency
from central.billing.platform import notifications
from central.billing.platform.records import save_billing_record
from central.billing.revenue import credits
from central.billing.states import transition

OBJECTION_HOURS = 72
# shortcut: limits in code; move to Billing Settings when finance needs to change them.
APPROVAL_LIMITS = {"USD": 100, "INR": 10000}


class CreditTransfer(Document):
	def before_insert(self) -> None:
		self.currency = team_currency(self.team)
		self.validate_request()

	def validate_request(self) -> None:
		"""1. The two teams differ. 2. The receiving team bills in the same currency."""
		if self.team == self.to_team:
			frappe.throw(_("Choose a different team to receive the credit."))
		if team_currency(self.to_team) != self.currency:
			refuse_receiving_team(self.to_team)

	def after_insert(self) -> None:
		try:
			credits.reserve_transfer(self.team, self.amount, self.currency, self.name)
		except credits.InsufficientCredits as error:
			frappe.throw(str(error))
		self.notify("Credit Transfer Requested")

	@property
	def objection_deadline(self) -> datetime:
		return frappe.utils.add_to_date(self.creation, hours=OBJECTION_HOURS)

	@property
	def needs_approval(self) -> bool:
		"""Counts what the team sent in the day before this request, so split transfers add up."""
		limit = APPROVAL_LIMITS.get(self.currency)
		return limit is None or self.get_daily_total() >= limit

	def get_daily_total(self) -> float:
		amounts = frappe.get_all(
			"Credit Transfer",
			filters={
				"team": self.team,
				"status": ["!=", "Rejected"],
				"creation": ["between", (frappe.utils.add_days(self.creation, -1), self.creation)],
			},
			pluck="amount",
		)
		return frappe.utils.flt(sum(amounts), 2)

	def object(self, reason: str) -> None:
		"""Hold a pending transfer until Support reviews it."""
		if self.status != "Pending":
			frappe.throw(_("Only a pending transfer can be held."))
		transition(self, "On Hold", reason=reason)
		self.objection = reason
		save_billing_record(self)
		self.notify("Credit Transfer Held")

	def process(self) -> None:
		"""After the objection window: run a small transfer, or send a large one for approval."""
		if self.needs_approval:
			transition(self, "Awaiting Approval", actor="credit-transfer")
			save_billing_record(self)
			return
		self.run()

	@frappe.whitelist()
	def approve(self) -> None:
		authz.require_operator()
		if self.status not in ("Awaiting Approval", "On Hold"):
			frappe.throw(_("Only a held transfer or one awaiting approval can be approved."))
		self.run()

	@frappe.whitelist()
	def reject(self) -> None:
		authz.require_operator()
		if self.status not in ("Pending", "Awaiting Approval", "On Hold"):
			frappe.throw(_("Only an open transfer can be rejected."))
		credits.settle_transfer(self.team, self.amount, self.currency, self.name)
		transition(self, "Rejected", amount=self.amount)
		save_billing_record(self)
		self.notify("Credit Transfer Stopped")

	def run(self) -> None:
		"""Book the credit reserved at request on the receiving team."""
		credits.settle_transfer(self.to_team, self.amount, self.currency, self.name)
		transition(self, "Completed", amount=self.amount)
		save_billing_record(self)
		self.notify("Credit Transfer Completed")

		from central.billing.ingester import credit_transfer

		credit_transfer.enqueue_journal(self.name)

	@frappe.whitelist()
	def retry_journal(self) -> None:
		authz.require_operator()
		if self.status != "Completed" or self.journal_entry:
			frappe.throw(_("Only a completed transfer without a Journal Entry can be retried."))
		from central.billing.ingester import credit_transfer

		credit_transfer.sync_journal(self.name)

	def notify(self, event_type: str) -> None:
		"""The sender sees the receiving team's ID, not its name. The receiver never sees the reason."""
		context = {
			"from_team": frappe.db.get_value("Team", self.team, "team_name"),
			"amount": frappe.utils.fmt_money(self.amount, currency=self.currency),
			"status": self.status,
			"deadline": frappe.utils.format_datetime(self.objection_deadline),
		}
		receiving_team = frappe.db.get_value("Team", self.to_team, "team_name")
		for team, extra in (
			(self.team, {"to_team": self.to_team, "request_reason": self.reason}),
			(self.to_team, {"to_team": receiving_team}),
		):
			notifications.notify(
				team,
				event_type,
				context={**context, **extra},
				reference_doctype=self.doctype,
				reference_name=self.name,
			)


def refuse_receiving_team(team: str) -> None:
	"""One message for a missing team and one that bills in another currency."""
	frappe.throw(_("Team {0} can't receive this transfer. Check the ID.").format(team))


def process_due_transfers() -> None:
	"""Hourly: move each pending transfer whose objection window has closed."""
	for name in frappe.get_all(
		"Credit Transfer",
		filters={
			"status": "Pending",
			"creation": ["<=", frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-OBJECTION_HOURS)],
		},
		pluck="name",
		order_by="creation asc",
	):
		try:
			frappe.get_doc("Credit Transfer", name).process()
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(
				title="Credit transfer failed", reference_doctype="Credit Transfer", reference_name=name
			)


def on_doctype_update() -> None:
	frappe.db.add_index("Credit Transfer", ["status", "creation"])
