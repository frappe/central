# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import (
	add_days,
	add_months,
	flt,
	fmt_money,
	get_datetime,
	get_first_day,
	get_last_day,
	getdate,
	now,
)

from central.iam import PARTNER_ROLES, can, get_partner_team_of, user_has_operator_bypass
from central.identity.doctype.team.partner import require_partners_enabled

REFERENCE_MAX_LENGTH = 140
END_REASON_MAX_LENGTH = 500
# The daily re-pricing looks back this far, so it catches up after missed runs.
REPRICE_CATCH_UP_DAYS = 7
# Only the link actions change these after the link exists.
ACTION_FIELDS = (
	"status",
	"role",
	"linked_by",
	"linked_on",
	"reference",
	"ended_by",
	"ended_on",
	"end_reason",
	"payer",
	"partner_pays_from",
	"partner_pays_until",
	"spending_limit",
)
# Who may make each change of who pays: the customer side, the partner side, or either.
PAYER_CHANGES = {
	("Customer", "Partner Requested"): "customer",
	("Partner Requested", "Partner"): "partner",
	("Partner Requested", "Customer"): "either",
	("Partner", "Customer"): "either",
}


class PartnerLink(Document):
	"""The relationship between one partner team and one customer team. The customer starts it
	with the partner code and chooses its role, and either side ends it. An ended link never
	becomes active again."""

	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		customer_team: DF.Link
		end_reason: DF.SmallText | None
		ended_by: DF.Link | None
		ended_on: DF.Datetime | None
		linked_by: DF.Link | None
		linked_on: DF.Datetime | None
		partner_pays_from: DF.Date | None
		partner_pays_until: DF.Date | None
		partner_team: DF.Link
		payer: DF.Literal["Customer", "Partner Requested", "Partner"]
		reference: DF.Data | None
		role: DF.Link
		spending_limit: DF.Currency
		status: DF.Literal["Active", "Ended"]
	# end: auto-generated types

	@classmethod
	def add(cls, customer_team: str, partner_code: str, reference: str | None = None) -> "PartnerLink":
		"""Link `customer_team` to the partner that owns `partner_code`."""
		require_partners_enabled()
		link = frappe.get_doc(
			{
				"doctype": "Partner Link",
				"customer_team": customer_team,
				"partner_team": get_partner_team_by_code(partner_code),
				"reference": reference,
			}
		)
		link.flags.from_partner_code = True
		return link.insert()

	def before_insert(self) -> None:
		self.status = "Active"
		self.linked_by = frappe.session.user
		self.linked_on = now()
		self.reference = (self.reference or "").strip()[:REFERENCE_MAX_LENGTH] or None
		self.ended_by = self.ended_on = self.end_reason = None

	def validate(self) -> None:
		if self.role not in PARTNER_ROLES:
			frappe.throw(_("A partner can have the Viewer or the Developer role."))
		if self.is_new():
			self._validate_new_link()
		else:
			self._validate_update()

	def _validate_new_link(self) -> None:
		if not self.flags.from_partner_code and not user_has_operator_bypass():
			frappe.throw(_("Add a partner with its partner code."), frappe.PermissionError)
		if self.partner_team == self.customer_team:
			frappe.throw(_("A team cannot add itself as its partner."))
		if not frappe.db.get_value("Team", self.partner_team, "connect_partner_id"):
			frappe.throw(_("This team is not a Frappe partner."))
		if frappe.db.get_value("Team", self.customer_team, "connect_partner_id"):
			frappe.throw(_("A partner team cannot add a partner."))

		# Lock the customer team, so two requests cannot both add a partner to it.
		frappe.db.get_value("Team", self.customer_team, "name", for_update=True)
		current = frappe.db.get_value(
			"Partner Link", {"customer_team": self.customer_team, "status": "Active"}, "partner_team"
		)
		if current:
			frappe.throw(_("This team already has a partner. End that link before you add another partner."))

	def _validate_update(self) -> None:
		previous = self.get_doc_before_save()
		if previous and previous.status == "Ended":
			frappe.throw(_("An ended partner link cannot change. Add the partner again to start a new link."))
		if self.flags.from_link_action or user_has_operator_bypass():
			return
		if previous and any(self.get(field) != previous.get(field) for field in ACTION_FIELDS):
			frappe.throw(_("Use the partner link actions to change this link."), frappe.PermissionError)

	# Internal; the HTTP surfaces are central.api.partners.end_partner_link and
	# central.api.connect.end_partner_link.
	def end(self, reason: str) -> bool:
		"""End the link. Returns False when it had already ended."""
		if self.status == "Ended":
			return False

		reason = (reason or "").strip()
		if not reason:
			frappe.throw(_("Enter the reason for ending the partner link."))

		self.update(
			{
				"status": "Ended",
				"ended_by": frappe.session.user,
				"ended_on": now(),
				"end_reason": reason[:END_REASON_MAX_LENGTH],
				"payer": "Customer",
			}
		)
		self._set_partner_pays_dates()
		self.flags.from_link_action = True
		self.save()
		self._withdraw_requests()

		return True

	# Internal; the HTTP surface is central.api.partners.set_partner_payer.
	def set_payer(self, payer: str) -> None:
		"""Change who pays the customer team's usage.

		1. The customer asks its partner to pay: Customer to Partner Requested.
		2. The partner accepts: Partner Requested to Partner.
		3. Either side declines a request, or stops partner pays: back to Customer.
		A change takes effect on the 1st of the next month, see _set_partner_pays_dates."""
		side = PAYER_CHANGES.get((self.payer, payer))
		if not side or self.status != "Active":
			frappe.throw(_("Who pays cannot change from {0} to {1}.").format(self.payer, payer))
		if not self._is_on_side(side):
			frappe.throw(_("Your team cannot make this change of who pays."), frappe.PermissionError)
		if payer in ("Partner Requested", "Partner"):
			self._require_paid_invoices(payer)

		owner_changes = (self.payer == "Partner") != (payer == "Partner")
		self.payer = payer
		if owner_changes:
			# The limit belongs to the team that pays, so the new payer starts without one.
			self.spending_limit = 0
		self._set_partner_pays_dates()
		self.flags.from_link_action = True
		self.save()
		if owner_changes:
			# A budget request asks the customer, so it no longer applies once the partner pays.
			self._withdraw_requests("Budget")

	def _require_paid_invoices(self, payer: str) -> None:
		"""A partner starts to pay only for a customer that owes nothing, so it never takes on the
		customer's old bills. Frappe Cloud v1 has the same check."""
		from central.billing.doctype.invoice.invoice import count_unpaid_invoices

		if not count_unpaid_invoices(self.customer_team):
			return
		if payer == "Partner Requested":
			frappe.throw(
				_(
					"Pay your unpaid invoices first. Then ask your partner to pay. Find them in Billing, under Invoices."
				)
			)
		frappe.throw(_("This customer has unpaid invoices. You can pay for it after it pays them."))

	def _withdraw_requests(self, request_type: str | None = None) -> None:
		from central.partners.doctype.partner_link_request.partner_link_request import withdraw_open_requests

		withdraw_open_requests(self.name, request_type)

	def _is_on_side(self, side: str) -> bool:
		user = frappe.session.user
		if user_has_operator_bypass(user):
			return True

		is_customer = can(user, self.customer_team, "team:manage_partners")
		is_partner = can(user, self.partner_team, "team:manage_partners")
		return {"customer": is_customer, "partner": is_partner, "either": is_customer or is_partner}[side]

	def _set_partner_pays_dates(self) -> None:
		"""A partner pays from the 1st of the month after it accepts. When it stops, it pays to
		the end of the current month, so every month has one payer. A stop before the partner
		started paying cancels the payment."""
		today = getdate()
		is_paying = bool(
			self.partner_pays_from
			and getdate(self.partner_pays_from) <= today
			and (not self.partner_pays_until or getdate(self.partner_pays_until) >= today)
		)
		if self.payer == "Partner":
			if is_paying:
				self.partner_pays_until = None
			else:
				self.partner_pays_from, self.partner_pays_until = get_first_day(add_months(today, 1)), None
		elif is_paying:
			self.partner_pays_until = self.partner_pays_until or get_last_day(today)
		elif self.partner_pays_from and getdate(self.partner_pays_from) > today:
			self.partner_pays_from = self.partner_pays_until = None

	# Internal; the HTTP surface is central.api.partners.set_partner_role.
	def set_role(self, role: str) -> None:
		"""Change what the partner can do. Only the customer side decides it."""
		user = frappe.session.user
		if not user_has_operator_bypass(user) and not can(user, self.customer_team, "team:manage_partners"):
			frappe.throw(_("Only the customer team can change the partner's access."), frappe.PermissionError)

		self.role = role
		self.flags.from_link_action = True
		self.save()

	# Internal; the HTTP surface is central.api.partners.set_partner_spending_limit.
	def set_spending_limit(self, amount: float) -> None:
		"""Set the most the partner may commit in the customer team each month. 0 removes it.
		Only the team that pays sets it, see has_partner_limit."""
		amount = flt(amount)
		if amount < 0:
			frappe.throw(_("A spending limit cannot be less than 0."))
		if self.status != "Active":
			frappe.throw(_("An ended partner link has no spending limit."))
		if not self._is_on_side("partner" if self.has_partner_limit else "customer"):
			frappe.throw(_("Only the team that pays can set the spending limit."), frappe.PermissionError)

		self.spending_limit = amount
		self.flags.from_link_action = True
		self.save()

	@property
	def has_partner_limit(self) -> bool:
		"""The partner owns the limit while it pays. Otherwise the customer owns it."""
		return self.payer == "Partner"

	def get_spending_limit_used(self, exclude: str | None = None) -> float:
		"""The committed monthly run rate that the limit counts: the whole customer team while
		the partner pays, and only the subscriptions that partner staff created otherwise."""
		from central.billing.catalog.subscriptions import active_segments

		filters = {"team": self.customer_team, "enabled": 1}
		if not self.has_partner_limit:
			filters["partner_team"] = self.partner_team
		return flt(sum(row.locked_rate for row in active_segments(filters) if row.subscription != exclude))

	def on_update(self) -> None:
		if self.has_value_changed("status") and self.status == "Ended":
			self._notify_end()

	def _notify_end(self) -> None:
		"""Tell the partner managers of both teams why the link ended."""
		from central.notification.engine import dispatch

		names = dict(
			frappe.get_all(
				"Team",
				filters={"name": ("in", (self.customer_team, self.partner_team))},
				fields=["name", "team_name"],
				as_list=True,
			)
		)
		context = {"customer_name": names[self.customer_team], "partner_name": names[self.partner_team]}
		for team in (self.customer_team, self.partner_team):
			dispatch(
				team,
				"partner_link_ended",
				message=self.end_reason,
				context=context,
				reference_doctype=self.doctype,
				reference_name=self.name,
			)

	def get_summary(self) -> dict:
		return summarize_links([self])[0]


LINK_FIELDS = [
	"name",
	"status",
	"role",
	"reference",
	"linked_on",
	"ended_on",
	"customer_team",
	"partner_team",
	"payer",
	"partner_pays_from",
	"partner_pays_until",
	"spending_limit",
]


def summarize_links(links: list) -> list[dict]:
	"""Each link as the consoles and Connect read it, with both teams' names, in one Team query."""
	names = {link.customer_team for link in links} | {link.partner_team for link in links}
	teams = {
		row.name: row
		for row in frappe.get_all(
			"Team",
			filters={"name": ("in", list(names))},
			fields=["name", "team_name", "team_logo", "owner_user"],
		)
	}
	return [
		{
			**{field: link.get(field) for field in LINK_FIELDS},
			"partner_name": teams[link.partner_team].team_name,
			"partner_logo": teams[link.partner_team].team_logo,
			"customer_name": teams[link.customer_team].team_name,
			"customer_logo": teams[link.customer_team].team_logo,
			"customer_email": teams[link.customer_team].owner_user,
		}
		for link in links
	]


def get_partner_team_by_code(partner_code: str) -> str:
	"""The Active partner team that owns `partner_code`."""
	code = (partner_code or "").strip().upper()
	team = (
		frappe.db.get_value(
			"Team",
			{"partner_code": code, "status": "Active", "connect_partner_id": ("is", "set")},
		)
		if code
		else None
	)
	if not team:
		frappe.throw(
			_("No partner has this code. Check the code with your partner."), frappe.DoesNotExistError
		)

	return team


def get_active_link_name(customer_team: str) -> str | None:
	return frappe.db.get_value("Partner Link", {"customer_team": customer_team, "status": "Active"})


def enforce_partner_spending_limit(team: str, new_rate: float, exclude: str | None = None) -> None:
	"""Refuse a server that would take the team past its partner link's spending limit.

	1. A team with no Active link, or a link with no limit, has no partner limit.
	2. While the partner pays, the limit counts the whole team, whoever adds the server.
	3. While the customer pays, the limit counts only what partner staff created, resized or
	resumed, and only partner staff are checked.
	4. A change that does not raise a server's rate adds nothing, so it passes also over the limit."""
	from central.billing.doctype.billing_profile.billing_profile import get_pricing_currency

	name = frappe.db.get_value(
		"Partner Link", {"customer_team": team, "status": "Active", "spending_limit": (">", 0)}
	)
	if not name:
		return

	link = frappe.get_doc("Partner Link", name)
	is_partner_staff = get_partner_team_of(frappe.session.user, team) == link.partner_team
	if not link.has_partner_limit and not is_partner_staff:
		return
	if exclude and flt(new_rate) <= _get_open_rate(exclude):
		return

	used = link.get_spending_limit_used(exclude)
	if flt(new_rate) <= max(0.0, link.spending_limit - used):
		return

	currency = get_pricing_currency(team)
	amounts = [fmt_money(value, currency=currency) for value in (new_rate, link.spending_limit, used)]
	if link.has_partner_limit and is_partner_staff:
		message = _(
			"This server adds {0} a month before tax. You set a spending limit of {1} a month for this "
			"customer, and {2} is in use. Raise the limit on the customer's page in Customers."
		)
	elif link.has_partner_limit:
		message = _(
			"This server adds {0} a month before tax. Your partner pays for this team and set a spending "
			"limit of {1} a month, and {2} is in use. Ask your partner to raise the limit."
		)
	else:
		message = _(
			"This server adds {0} a month before tax. The customer set a budget of {1} a month for the "
			"servers your team adds, and {2} is in use. Ask the customer for more budget."
		)
	frappe.throw(message.format(*amounts), title=_("Spending limit reached"))


def _get_open_rate(subscription: str) -> float:
	from central.billing.catalog.subscriptions import active_segments

	segments = active_segments({"name": subscription})
	return flt(segments[0].locked_rate) if segments else 0.0


def reprice_paid_customers() -> None:
	"""Daily: a change of who pays takes effect on the 1st of a month. Price each customer whose
	payer changed in the last week in the new payer's currency, from the day of the change.
	Running it again changes nothing, because a price already in that currency stays."""
	from central.billing.catalog.subscriptions import reprice_team

	today = getdate()
	since = add_days(today, -REPRICE_CATCH_UP_DAYS)
	link = frappe.qb.DocType("Partner Link")
	rows = (
		frappe.qb.from_(link)
		.select(link.customer_team, link.partner_pays_from, link.partner_pays_until)
		.where(
			link.partner_pays_from.between(since, today)
			| link.partner_pays_until.between(add_days(since, -1), add_days(today, -1))
		)
	).run(as_dict=True)

	for row in rows:
		for day in _payer_change_days(row, since, today):
			try:
				reprice_team(row.customer_team, get_datetime(day))
				frappe.db.commit()  # nosemgrep: one team's failure must not undo the others
			except Exception:
				frappe.db.rollback()
				frappe.log_error(title=f"Could not price {row.customer_team} for its new payer")


def _payer_change_days(row, since, today) -> list:
	"""The days in the window on which the team's payer changed."""
	days = []
	if row.partner_pays_from and since <= getdate(row.partner_pays_from) <= today:
		days.append(getdate(row.partner_pays_from))
	if row.partner_pays_until:
		day_after = add_days(getdate(row.partner_pays_until), 1)
		if since <= day_after <= today:
			days.append(day_after)
	return sorted(days)
