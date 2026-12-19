# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from central.billing.states import record_event


class BillingWaiver(Document):
	"""An operator takes the charges of some subscriptions of a team off the bill for some days after an incident.

	`revenue.waivers` reads the Active waivers for the plan lines, the usage recount and the invoice."""

	def before_insert(self):
		self.approved_by = frappe.session.user

	def validate(self):
		if not self.is_new():
			self.refuse_change()
			return
		self.validate_dates()
		self.validate_subscriptions()

	def after_insert(self):
		record_event(self, "Charges Waived", reason=self.reason)

	def on_trash(self):
		frappe.throw(_("A waiver cannot be deleted. Cancel it instead."), frappe.ValidationError)

	def refuse_change(self):
		"""1. A saved waiver keeps its team, days, subscriptions and reason: they are set only once.
		2. Its status does not change by hand."""
		if self.has_value_changed("status"):
			frappe.throw(_("The status of a waiver does not change by hand."), frappe.ValidationError)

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


def on_doctype_update() -> None:
	# Every invoice reads the Active waivers of its team by date.
	frappe.db.add_index("Billing Waiver", ["team", "status", "from_date"])
