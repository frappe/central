# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt, now

from central.iam import can, user_has_operator_bypass

REASON_MAX_LENGTH = 500


class PartnerLinkRequest(Document):
	"""A partner asks its customer for a change only the customer can make: Developer access,
	or a budget while the customer pays. The customer approves or declines it."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		amount: DF.Currency
		answered_by: DF.Link | None
		answered_on: DF.Datetime | None
		approved_amount: DF.Currency
		customer_team: DF.Link | None
		partner_link: DF.Link
		partner_team: DF.Link | None
		reason: DF.SmallText
		request_type: DF.Literal["Developer Access", "Budget"]
		requested_by: DF.Link | None
		requested_on: DF.Datetime | None
		status: DF.Literal["Open", "Approved", "Declined", "Withdrawn"]
	# end: auto-generated types

	@classmethod
	def ask(
		cls, partner_link: str, request_type: str, reason: str, amount: float = 0
	) -> "PartnerLinkRequest":
		"""Send a request on `partner_link`. The teams are set here, because the create permission
		is checked before Frappe fetches them from the link."""
		teams = frappe.db.get_value(
			"Partner Link", partner_link, ["customer_team", "partner_team"], as_dict=True
		)
		if not teams:
			frappe.throw(_("This partner link does not exist."), frappe.DoesNotExistError)

		return frappe.get_doc(
			{
				"doctype": "Partner Link Request",
				"partner_link": partner_link,
				"customer_team": teams.customer_team,
				"partner_team": teams.partner_team,
				"request_type": request_type,
				"reason": reason,
				"amount": flt(amount),
			}
		).insert()

	def before_insert(self) -> None:
		self.status = "Open"
		self.requested_by = frappe.session.user
		self.requested_on = now()
		self.reason = (self.reason or "").strip()[:REASON_MAX_LENGTH]
		self.answered_by = self.answered_on = None
		self.approved_amount = 0

	def validate(self) -> None:
		if self.is_new():
			self._validate_new_request()
		elif not (self.flags.from_request_action or user_has_operator_bypass()):
			# The checks of a new request ran once, so no field may change after it except by an action.
			if any(self.has_value_changed(field) for field in self.meta.get_fieldnames_with_value()):
				frappe.throw(_("Use the request actions to answer this request."), frappe.PermissionError)

	def _validate_new_request(self) -> None:
		"""1. Only a partner manager of the link's partner team asks.
		2. The link is Active, and has no other Open request of this type.
		3. Developer access while the role is Viewer. A budget while the customer is the payer."""
		link = frappe.get_doc("Partner Link", self.partner_link)
		self.customer_team, self.partner_team = link.customer_team, link.partner_team
		user = frappe.session.user
		if not user_has_operator_bypass(user) and not can(user, link.partner_team, "team:manage_partners"):
			frappe.throw(_("Only the partner team can send this request."), frappe.PermissionError)
		if link.status != "Active":
			frappe.throw(_("An ended partner link cannot get a request."))
		if not self.reason:
			frappe.throw(_("Enter why you need it. The customer reads it before it answers."))

		self._validate_request_type(link)

		# Lock the link, so two requests cannot both be the open one.
		frappe.db.get_value("Partner Link", link.name, "name", for_update=True)
		if frappe.db.exists(
			"Partner Link Request",
			{"partner_link": link.name, "request_type": self.request_type, "status": "Open"},
		):
			frappe.throw(_("This request is already open. Wait for the customer to answer it."))

	def _validate_request_type(self, link) -> None:
		if self.request_type == "Developer Access" and link.role != "Viewer":
			frappe.throw(_("Your team already has Developer access."))
		if self.request_type == "Budget":
			if link.payer == "Partner":
				frappe.throw(_("You pay for this customer, so you set the spending limit yourself."))
			if flt(self.amount) <= 0:
				frappe.throw(_("Enter the monthly amount you need."))

	# Internal; the HTTP surface is central.api.partners.answer_partner_request.
	def answer(self, approve: bool, approved_amount: float | None = None) -> None:
		"""The customer approves or declines. Approval makes the change on the link, and the
		link checks that the caller is on the customer side."""
		if self.status != "Open":
			frappe.throw(_("This request is already answered."))
		user = frappe.session.user
		if not user_has_operator_bypass(user) and not can(user, self.customer_team, "team:manage_partners"):
			frappe.throw(_("Only the customer team can answer this request."), frappe.PermissionError)

		if approve and self.request_type == "Budget":
			self.approved_amount = flt(approved_amount) if approved_amount is not None else self.amount
			if self.approved_amount <= 0:
				frappe.throw(_("Enter the monthly budget to approve."))
		# Close it first: the link change withdraws the Open requests it makes needless.
		self._close("Approved" if approve else "Declined", answered_by=user)
		if approve:
			self._apply()

	def _apply(self) -> None:
		link = frappe.get_doc("Partner Link", self.partner_link)
		if self.request_type == "Developer Access":
			link.set_role("Developer")
		else:
			link.set_spending_limit(self.approved_amount, "Customer")

	# Internal; the Partner Link calls it when the request no longer applies.
	def withdraw(self) -> None:
		if self.status == "Open":
			# The link action that ends the request already checked who may make it.
			self.flags.ignore_permissions = True
			self._close("Withdrawn", answered_by=None)

	def _close(self, status: str, answered_by: str | None) -> None:
		self.update({"status": status, "answered_by": answered_by, "answered_on": now()})
		self.flags.from_request_action = True
		self.save()

	def after_insert(self) -> None:
		self._notify("partner_request_created", self.customer_team)

	def on_update(self) -> None:
		if self.has_value_changed("status") and self.status in ("Approved", "Declined"):
			self._notify("partner_request_answered", self.partner_team)

	def _notify(self, event_type: str, team: str) -> None:
		from central.notification.engine import dispatch

		names = dict(
			frappe.get_all(
				"Team",
				filters={"name": ("in", (self.customer_team, self.partner_team))},
				fields=["name", "team_name"],
				as_list=True,
			)
		)
		dispatch(
			team,
			event_type,
			message=self.reason,
			context={
				"customer_name": names[self.customer_team],
				"partner_name": names[self.partner_team],
				"request_type": self.request_type,
				"status": self.status,
			},
			reference_doctype=self.doctype,
			reference_name=self.name,
		)

	def get_summary(self) -> dict:
		return {field: self.get(field) for field in REQUEST_FIELDS}


REQUEST_FIELDS = [
	"name",
	"partner_link",
	"request_type",
	"status",
	"amount",
	"approved_amount",
	"reason",
	"requested_by",
	"requested_on",
	"answered_by",
	"answered_on",
]


def withdraw_open_requests(partner_link: str, request_type: str | None = None) -> None:
	"""Withdraw the link's Open requests, or only those of `request_type`."""
	filters = {"partner_link": partner_link, "status": "Open"}
	if request_type:
		filters["request_type"] = request_type
	for name in frappe.get_all("Partner Link Request", filters=filters, pluck="name"):
		frappe.get_doc("Partner Link Request", name).withdraw()


def on_doctype_update() -> None:
	# The open-request check and each page look up a link's requests by state.
	frappe.db.add_index("Partner Link Request", ["partner_link", "status"])
