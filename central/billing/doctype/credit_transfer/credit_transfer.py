# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from datetime import datetime

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_user_display_id

from central.billing import authz
from central.billing.catalog.entitlements import team_currency
from central.billing.payments.settlement import is_behind_on_payment, require_good_standing
from central.billing.platform import notifications
from central.billing.platform.records import save_billing_record
from central.billing.revenue import credits
from central.billing.revenue.exchange_rates import month_rate
from central.billing.states import transition

OBJECTION_HOURS = 72
# shortcut: limits in code; move to Billing Settings when finance needs to change them.
# Only these currencies can transfer: amounts round to 2 places, which other currencies do not use.
APPROVAL_LIMITS = {"USD": 100, "INR": 10000}


class CreditTransfer(Document):
	def before_insert(self) -> None:
		if self.team == self.to_team:
			frappe.throw(_("Choose a different team to receive the credit."))
		self.amount = frappe.utils.flt(self.amount, 2)
		self.currency = team_currency(self.team)
		if not is_team_active(self.to_team):
			refuse_receiving_team(self.to_team)
		self.to_currency = team_currency(self.to_team)
		if self.currency not in APPROVAL_LIMITS:
			frappe.throw(_("Credit in {0} can't be transferred.").format(self.currency))
		if self.to_currency not in APPROVAL_LIMITS:
			refuse_receiving_team(self.to_team)
		require_good_standing(self.team)
		self.exchange_rate = self.get_exchange_rate()

	def get_exchange_rate(self) -> float:
		"""The month's billing rate, fixed at request. The error names no currency, to hide the receiver's."""
		if self.to_currency == self.currency:
			return 1.0
		try:
			rate = frappe.utils.flt(month_rate(self.currency, self.to_currency, frappe.utils.nowdate()).rate)
		except frappe.ValidationError:
			rate = 0
		if rate <= 0:
			frappe.log_error(title="Credit transfer has no exchange rate", reference_doctype=self.doctype)
			frappe.throw(_("Credit can't move to team {0} right now. Try again later.").format(self.to_team))
		return rate

	def after_insert(self) -> None:
		try:
			credits.reserve_transfer(self.team, self.amount, self.currency, self.name)
		except credits.InsufficientCredits as error:
			frappe.throw(str(error))
		self.notify("Credit Transfer Requested")

	@property
	def reserved_tax(self) -> float:
		"""The top-up GST taken out of the source wallet with the credit."""
		return frappe.utils.flt(
			frappe.db.get_value(
				"Credit Ledger Entry",
				{"reference_type": self.doctype, "reference_name": self.name, "entry_type": "Debit"},
				"tax_amount",
			)
		)

	def get_received(self) -> tuple[float, float]:
		"""The credit and GST the receiving team gets, in its own currency."""
		return credits.convert_transfer(
			self.amount, self.reserved_tax, self.exchange_rate, credits.top_up_gst_rate(self.to_team)
		)

	@property
	def objection_deadline(self) -> datetime:
		return frappe.utils.add_to_date(self.creation, hours=OBJECTION_HOURS)

	@property
	def needs_approval(self) -> bool:
		"""Counts what the team sent in the day before this request, so split transfers add up."""
		return self.to_currency != self.currency or self.get_daily_total() >= APPROVAL_LIMITS[self.currency]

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

	def hold(self, reason: str) -> None:
		"""Leave the transfer to Support, with the reason on the record for staff."""
		transition(self, "On Hold", reason=reason, actor="credit-transfer")
		self.error = reason
		save_billing_record(self)
		self.notify("Credit Transfer Held")

	def process(self) -> None:
		"""After the objection window: run a small transfer, and leave a large or blocked one to Support."""
		if blocker := self.get_payout_blocker() or self.get_requester_blocker():
			self.hold(blocker)
			return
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
		if blocker := self.get_payout_blocker():
			frappe.throw(blocker)
		if (blocker := self.get_requester_blocker()) and self.error != blocker:
			self.hold(blocker)
			frappe.msgprint(blocker)
			return
		self.run()

	@frappe.whitelist()
	def reject(self) -> None:
		authz.require_operator()
		if self.status not in ("Pending", "Awaiting Approval", "On Hold"):
			frappe.throw(_("Only an open transfer can be rejected."))
		credits.settle_transfer(self.team, self.amount, self.currency, self.name, self.reserved_tax)
		transition(self, "Rejected", amount=self.amount)
		save_billing_record(self)
		self.notify("Credit Transfer Stopped")

	def get_payout_blocker(self) -> str | None:
		"""Why the payout must stop. For staff only: it tells one team's standing to the other."""
		for team in (self.team, self.to_team):
			if not is_team_active(team):
				return _("Team {0} is not active.").format(team)
		if is_behind_on_payment(self.team):
			return _("Team {0} is behind on payment.").format(self.team)
		return None

	def get_requester_blocker(self) -> str | None:
		"""Why Support must confirm the transfer with the team. A second approval pays it out."""
		if authz.iam.can(self.owner, self.team, authz.MANAGE):
			return None
		return _("{0} can no longer manage billing for team {1}.").format(
			get_user_display_id(self.owner), self.team
		)

	def run(self) -> None:
		"""Book the credit reserved at request on the receiving team."""
		self.received_amount, received_tax = self.get_received()
		credits.settle_transfer(self.to_team, self.received_amount, self.to_currency, self.name, received_tax)
		transition(self, "Completed", amount=self.amount)
		self.error = None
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
		"""The sender sees the receiving team's ID, not its name or currency. The receiver never sees the reason."""
		context = {
			"from_team": frappe.db.get_value("Team", self.team, "team_name"),
			"amount": frappe.utils.fmt_money(self.amount, currency=self.currency),
			"status": self.status,
			"deadline": frappe.utils.format_datetime(self.objection_deadline),
		}
		received = frappe.utils.fmt_money(self.get_received()[0], currency=self.to_currency)
		receiving_team = frappe.db.get_value("Team", self.to_team, "team_name")
		for team, extra in (
			(self.team, {"to_team": self.to_team, "request_reason": self.reason}),
			(self.to_team, {"to_team": receiving_team, "amount": received}),
		):
			notifications.notify(
				team,
				event_type,
				context={**context, **extra},
				reference_doctype=self.doctype,
				reference_name=self.name,
			)


def is_team_active(team: str) -> bool:
	return frappe.db.get_value("Team", team, "status") == "Active"


def refuse_receiving_team(team: str) -> None:
	"""One message for a missing team, a closed one and one that bills in another currency."""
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
