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
	"partner_budget",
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
		partner_budget: DF.Currency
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
		if previous and previous.status == "Ended" and not self.flags.is_limit_after_end:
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

		self.payer = payer
		self._set_partner_pays_dates()
		self.flags.from_link_action = True
		self.save()
		if payer == "Partner":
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
		is_paying = self.is_partner_paying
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
		if role == "Developer":
			self._withdraw_requests("Developer Access")

	# Internal; the HTTP surface is central.api.partners.set_partner_spending_limit.
	def set_spending_limit(self, amount: float, owner: str) -> None:
		"""Set a monthly limit. 0 removes it. Each team that pays has its own limit:
		- Partner: `spending_limit`, on the whole customer team while the partner pays.
		- Customer: `partner_budget`, on what partner staff add while the customer pays.
		A team sets its limit while it pays, and before it starts to pay on the 1st. After the link
		ends, the partner still pays to the end of the month, so its limit can still change."""
		amount = flt(amount)
		if amount < 0:
			frappe.throw(_("A spending limit cannot be less than 0."))
		self._validate_limit_owner(owner)

		if owner == "Partner":
			self.spending_limit = amount
		else:
			self.partner_budget = amount
		self.flags.from_link_action = True
		self.flags.is_limit_after_end = self.status == "Ended"
		self.save()
		if owner == "Customer":
			# The customer answered any open budget request with this change.
			self._withdraw_requests("Budget")

	def _validate_limit_owner(self, owner: str) -> None:
		"""Refuse a limit change by a team that does not pay now, and is not about to."""
		if owner not in ("Partner", "Customer"):
			frappe.throw(_("A spending limit belongs to the partner or to the customer."))
		if self.status != "Active" and not (owner == "Partner" and self.is_partner_paying):
			frappe.throw(_("An ended partner link has no spending limit."))
		if not self._is_on_side(owner.lower()):
			frappe.throw(_("Only the team that pays can set this limit."), frappe.PermissionError)

		if owner == "Partner" and self.payer != "Partner" and not self.is_partner_paying:
			frappe.throw(_("You set a spending limit after you accept to pay for this customer."))
		if owner == "Customer" and self.payer == "Partner" and self.is_partner_paying:
			frappe.throw(_("Your partner pays for your usage, so it sets the spending limit."))

	@property
	def is_partner_paying(self) -> bool:
		"""Whether the partner pays the customer team's usage today, by the billing dates."""
		today = getdate()
		return bool(
			self.partner_pays_from
			and getdate(self.partner_pays_from) <= today
			and (not self.partner_pays_until or getdate(self.partner_pays_until) >= today)
		)

	@property
	def current_limit(self) -> float:
		"""The limit of the team that pays today. 0 is no limit."""
		return flt(self.spending_limit if self.is_partner_paying else self.partner_budget)

	def get_rate_currency(self) -> str:
		"""The currency the customer's servers are priced in, which the limit and its use are shown in.
		When the payer changes, the prices stay in the old payer's currency until the daily job
		reprices them, so this follows the prices, not the payer."""
		from central.billing.catalog.subscriptions import active_segments
		from central.billing.doctype.billing_profile.billing_profile import get_pricing_currency

		segments = active_segments({"team": self.customer_team, "enabled": 1})
		return next((row.currency for row in segments if row.currency), None) or get_pricing_currency(
			self.customer_team
		)

	def get_spending_limit_used(self, exclude: str | None = None) -> float:
		"""The committed monthly run rate that the limit counts: the whole customer team while
		the partner pays, and only the subscriptions that partner staff created otherwise."""
		from central.billing.catalog.subscriptions import active_segments

		filters = {"team": self.customer_team, "enabled": 1}
		if not self.is_partner_paying:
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
	"partner_budget",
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


def get_limit_link_name(customer_team: str) -> str | None:
	"""The link whose limit applies today: the link of the partner that pays today, also after
	the link ended, as get_billing_team finds it. Else the Active link, for the customer's budget."""
	link = frappe.qb.DocType("Partner Link")
	today = getdate()
	paying = (
		frappe.qb.from_(link)
		.select(link.name)
		.where(
			(link.customer_team == customer_team)
			& (link.partner_pays_from <= today)
			& (link.partner_pays_until.isnull() | (link.partner_pays_until >= today))
		)
		.limit(1)
	).run(pluck=True)
	return paying[0] if paying else get_active_link_name(customer_team)


def enforce_partner_spending_limit(team: str, new_rate: float, exclude: str | None = None) -> None:
	"""Refuse a server that would take the team past its partner link's spending limit.

	1. A team with no limit from the team that pays today has no partner limit.
	2. While the partner pays, its limit counts the whole team, whoever adds the server. This
	includes the rest of the month after the link ends.
	3. While the customer pays, its budget counts only what partner staff created, resized or
	resumed, and only partner staff are checked.
	4. A checked change first moves the prices to the new payer's currency, if they are not yet.
	5. A change that does not raise a server's rate adds nothing, so it passes also over the limit."""
	name = get_limit_link_name(team)
	if not name:
		return

	link = frappe.get_doc("Partner Link", name)
	limit = link.current_limit
	is_partner_staff = get_partner_team_of(frappe.session.user, team) == link.partner_team
	if not limit or (not link.is_partner_paying and not is_partner_staff):
		return
	currency = _reprice_for_payer(team)
	if exclude and flt(new_rate) <= _get_open_rate(exclude):
		return

	used = link.get_spending_limit_used(exclude)
	if flt(new_rate) <= max(0.0, limit - used):
		return

	amounts = [fmt_money(value, currency=currency) for value in (new_rate, limit, used)]
	message = _get_limit_message(link, is_partner_staff)
	frappe.throw(message.format(*amounts), title=_("Spending limit reached"))


def _get_limit_message(link: PartnerLink, is_partner_staff: bool) -> str:
	"""The refusal, with the advice that fits who asks and who can raise the limit."""
	if not link.is_partner_paying:
		return _(
			"This server adds {0} a month before tax. The customer set a budget of {1} a month for the "
			"servers your team adds, and {2} is in use. Ask the customer for more budget."
		)
	if link.status == "Ended":
		# The partner no longer sees the customer, so Frappe Cloud support changes the limit.
		return _(
			"This server adds {0} a month before tax. Your former partner pays for this team to the end "
			"of the month and set a spending limit of {1} a month, and {2} is in use. Contact support "
			"to change the limit."
		)
	if is_partner_staff:
		return _(
			"This server adds {0} a month before tax. You set a spending limit of {1} a month for this "
			"customer, and {2} is in use. Raise the limit on the customer's page in Customers."
		)
	return _(
		"This server adds {0} a month before tax. Your partner pays for this team and set a spending "
		"limit of {1} a month, and {2} is in use. Ask your partner to raise the limit."
	)


def _reprice_for_payer(team: str) -> str:
	"""The currency of today's payer, after every running server is priced in it. On the 1st,
	when the payer changes, the daily reprice_paid_customers may not have run yet, and a limit
	cannot add up two currencies. reprice_team is safe to repeat."""
	from central.billing.catalog.subscriptions import active_segments, reprice_team
	from central.billing.doctype.billing_profile.billing_profile import get_pricing_currency

	currency = get_pricing_currency(team)
	if any(row.currency and row.currency != currency for row in active_segments({"team": team})):
		reprice_team(team, get_datetime(get_first_day(getdate())))
	return currency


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
