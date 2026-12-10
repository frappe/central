from __future__ import annotations

import hmac
from datetime import timedelta
from typing import Literal, Self
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import escape_html, get_datetime, get_url, now_datetime
from frappe.utils.translations import N_
from frappe.utils.verified_command import get_signed_params

from central.central.doctype.activity_event.activity_event import ActivityEvent
from central.central.doctype.activity_event.tracked import EventKind
from central.iam import (
	OPERATOR_BYPASS_ROLE,
	SUPPORT_OPERATOR_ROLE,
	can_allow_site_access,
	clear_grants_cache,
	is_active_team_member,
)
from central.integrations.helpdesk import HelpdeskClient
from central.notification import create_notification

ACCESS_LENGTH = timedelta(days=7)
# A request nobody answers stops being answerable after this time.
OPEN_STATUSES = ("Pending", "Accepted")
REQUEST_LENGTH = timedelta(days=7)
SUPPORT_ROLES = (OPERATOR_BYPASS_ROLE, SUPPORT_OPERATOR_ROLE)
ACCESS_EVENT = EventKind("support_access", "access", "server:view")
Answer = Literal["accept", "reject", "revoke"]


class SupportAccess(Document):
	"""A customer's permission for support to sign in to one site as Administrator.
	It comes from a Helpdesk ticket: the customer allows access on the ticket, or answers a
	support request by email. Central reads the ticket itself, so a caller cannot invent consent.
	While it is open, a Support Operator holds `server:console` on the site's server."""

	def on_update(self) -> None:
		clear_grants_cache()

	@classmethod
	def record_consent(cls, ticket: str) -> Self:
		"""Accept access from a ticket where its raiser answered Allow Site Access: Yes."""
		client = HelpdeskClient.from_settings()
		details = client.get_ticket(ticket)
		# A ticket gives access once, whatever site it names later.
		if existing := cls.find(ticket):
			return existing
		# Agents can edit both fields, so only the answer the customer gave at creation counts.
		if client.has_ticket_field_changes(ticket, ("custom_allow_database_access", "custom_site_name")):
			frappe.throw(
				_("The ticket's site access answer was changed after the customer raised it."),
				frappe.PermissionError,
			)

		if details.get("custom_allow_database_access") != "Yes":
			frappe.throw(_("The ticket does not allow site access."), frappe.PermissionError)
		# Only the portal form sets the answer when the raiser creates the ticket.
		if details.get("owner") != details.get("raised_by"):
			frappe.throw(_("The ticket was not raised in the support portal."), frappe.PermissionError)

		access = cls.new_access(
			ticket, get_ticket_site(details), "Ticket Consent", _("Allowed on the ticket."), None
		)
		raiser = get_enabled_user(details.get("raised_by"))
		if not access.is_approver(raiser):
			frappe.throw(
				_("The person who raised the ticket cannot allow access to this site."),
				frappe.PermissionError,
			)

		access.accept(raiser)
		return access

	@classmethod
	def allow_from_console(cls, ticket: str, site: str, user: str) -> Self:
		"""Accept access that `user` gave on the console support form when they raised `ticket`."""
		access = cls.new_access(
			ticket, site, "Ticket Consent", _("Allowed on the console support form."), None
		)
		if not access.is_approver(user):
			frappe.throw(_("You cannot allow support to sign in to this site."), frappe.PermissionError)

		access.accept(user)
		return access

	@classmethod
	def request(cls, ticket: str, reason: str, agent: str | None) -> Self:
		"""Ask the ticket's raiser and the team owner to allow access to the ticket's site, by email."""
		reason = (reason or "").strip()
		if not reason:
			frappe.throw(_("Enter why support needs access."))

		details = HelpdeskClient.from_settings().get_ticket(ticket)
		site = get_ticket_site(details)
		existing = cls.find_open(site)
		if existing:
			return existing

		access = cls.new_access(ticket, site, "Support Request", reason, agent or frappe.session.user)
		# The ticket names the site, so only a member of its team may make support email that team.
		raiser = get_enabled_user(details.get("raised_by"))
		if not raiser or not is_active_team_member(raiser, access.team):
			frappe.throw(
				_("The person who raised the ticket is not on the site's team."), frappe.PermissionError
			)

		approvers = access.get_approvers(raiser)
		if not approvers:
			frappe.throw(_("Nobody on the team can allow access to this site."))

		access.insert_as_system()
		access.send_request_email(approvers)
		create_notification(
			access.team,
			_("Support asks to open {0}").format(site),
			category="Server",
			event_type="support_access_requested",
			required_cap="server:console",
			reference_doctype="Support Access",
			reference_name=access.name,
			server=access.server,
			action_route=f"/servers/{access.server}/access",
			template_context={"context": {"site": site, "reason": reason}, "server": access.server},
		)
		return access

	@staticmethod
	def find(ticket: str) -> SupportAccess | None:
		name = frappe.db.get_value(
			"Support Access", {"ticket": str(ticket)}, "name", order_by="creation desc"
		)
		return frappe.get_doc("Support Access", name) if name else None

	@staticmethod
	def find_open(site: str) -> SupportAccess | None:
		"""The site's open request or access. A site has at most one, so support asks only once."""
		name = frappe.db.get_value(
			"Support Access",
			{"site": site, "status": ("in", OPEN_STATUSES)},
			"name",
			order_by="creation desc",
		)
		access = frappe.get_doc("Support Access", name) if name else None
		return access if access and not access.is_expired else None

	@staticmethod
	def new_access(ticket: str, site: str, source: str, reason: str, agent: str | None) -> SupportAccess:
		team, server = frappe.db.get_value("Site", site, ["team", "server"])
		return frappe.get_doc(
			{
				"doctype": "Support Access",
				"ticket": str(ticket),
				"site": site,
				"team": team,
				"server": server,
				"source": source,
				"reason": reason,
				"requested_by": agent,
				"status": "Pending",
			}
		)

	@classmethod
	def from_signed_link(cls, access: str, email: str, signature: str) -> Self:
		params = urlencode({"access": access, "email": email})
		expected = get_signed_params(params).removeprefix(f"{params}&_signature=")
		if not hmac.compare_digest(expected, signature or "") or not frappe.db.exists(
			"Support Access", access
		):
			frappe.throw(_("This link is not valid."), frappe.PermissionError)

		return frappe.get_doc("Support Access", access)

	def get_link(self, email: str) -> str:
		return get_url(f"/support-access?{get_signed_params({'access': self.name, 'email': email})}")

	@property
	def is_expired(self) -> bool:
		if self.status == "Pending":
			return get_datetime(self.creation) + REQUEST_LENGTH <= now_datetime()
		return bool(self.access_allowed_till) and get_datetime(self.access_allowed_till) <= now_datetime()

	@property
	def is_active(self) -> bool:
		return self.status == "Accepted" and not self.is_expired

	def is_approver(self, user: str | None) -> bool:
		return can_allow_site_access(user, self.team, self.server)

	@staticmethod
	def is_link_user_signed_in(email: str) -> bool:
		user = get_enabled_user(email)
		return bool(user) and frappe.session.user == user

	def get_approvers(self, raiser: str) -> list[str]:
		owner = frappe.db.get_value("Team", self.team, "owner_user")
		return list(dict.fromkeys(user for user in (raiser, owner) if self.is_approver(user)))

	def answer(self, email: str, answer: Answer) -> None:
		"""Accept or reject a request, or revoke accepted access, as the person the link was sent to.
		Accept needs that person signed in, because a forwarded link must not grant access.
		The person who allowed access can always revoke it, even after they lose the right to allow it."""
		user = get_enabled_user(email)
		if answer == "accept" and not self.is_link_user_signed_in(email):
			frappe.throw(_("Sign in as {0} to allow access.").format(email), frappe.PermissionError)

		may_revoke = answer == "revoke" and bool(user) and user == self.answered_by
		if not may_revoke and not self.is_approver(user):
			message = (
				_("You cannot end access to this site.")
				if answer == "revoke"
				else _("You cannot allow access to this site.")
			)
			frappe.throw(message, frappe.PermissionError)

		if answer == "revoke":
			self.end_access(user)
		elif self.status != "Pending" or self.is_expired:
			frappe.throw(_("This request has already been answered or has expired."))
		elif answer == "accept":
			self.accept(user)
		else:
			self.close("Rejected", user)

	def accept(self, user: str) -> None:
		now = now_datetime()
		self.update(
			{
				"status": "Accepted",
				"answered_by": user,
				"answered_at": now,
				"access_allowed_till": now + ACCESS_LENGTH,
			}
		)
		self.insert_as_system() if self.is_new() else self.save_as_system()
		self.end_older_access(user)
		self.record_event("site.support_access_allowed", user)
		self.send_confirmation_email(user)
		self.note_on_ticket()

	@frappe.whitelist(methods=["POST"])
	def revoke(self) -> None:
		"""Desk action: support staff end accepted access now."""
		frappe.only_for(SUPPORT_ROLES)
		# Desk posts the whole document, so check the stored record, never the posted fields.
		self.reload()
		self.end_access(frappe.session.user)

	def end_older_access(self, user: str) -> None:
		"""End the site's other open access as Revoked and its open request as Expired, so the site has one."""
		filters = {"site": self.site, "status": ("in", OPEN_STATUSES), "name": ("!=", self.name)}
		for name in frappe.get_all("Support Access", filters=filters, pluck="name"):
			older = frappe.get_doc("Support Access", name)
			if older.is_active:
				older.end_access(user)
			else:
				older.close("Expired", user)

	def end_access(self, user: str) -> None:
		if not self.is_active:
			frappe.throw(_("This access is not active."))

		self.close("Revoked", user)
		self.record_event("site.support_access_revoked", user)

	def close(self, status: str, user: str) -> None:
		self.update({"status": status, "answered_by": user, "answered_at": now_datetime()})
		self.save_as_system()
		self.note_on_ticket()

	@frappe.whitelist(methods=["POST"])
	def open_site(self) -> str:
		"""Desk action: a one-click Administrator login to the site while access is active."""
		from central.integrations.pilot import PilotLoginPending

		frappe.only_for(SUPPORT_ROLES)
		# Desk posts the whole document, so check the stored record, never the posted fields.
		self.reload()
		if not self.is_active:
			frappe.throw(_("This access is not active."), frappe.PermissionError)
		site = frappe.get_doc("Site", self.site)
		if (site.team, site.server) != (self.team, self.server):
			frappe.throw(_("The site moved to another team or server, so this access no longer applies."))

		try:
			url = site.get_login_url()
		except PilotLoginPending:
			url = None
		if not url:
			frappe.throw(_("The site could not create a login yet. Try again in a minute."))

		self.add_comment("Info", _("{0} signed in to the site as Administrator.").format(frappe.session.user))
		self.record_event("site.support_signed_in", frappe.session.user)
		return url

	def record_event(self, event: str, actor: str | None) -> None:
		ActivityEvent.record(
			frappe.get_doc("Site", self.site),
			event,
			ACCESS_EVENT,
			actor=actor,
			reference=(self.doctype, self.name),
		)

	def insert_as_system(self) -> None:
		# Helpdesk and the customer's email link act for the customer, who holds no Desk role.
		self.insert(ignore_permissions=True)

	def save_as_system(self) -> None:
		# Helpdesk and the customer's email link act for the customer, who holds no Desk role.
		self.save(ignore_permissions=True)

	def send_request_email(self, approvers: list[str]) -> None:
		for user in approvers:
			self.send_email(
				user,
				_("Support asks to open {0} and its server").format(self.site),
				[
					_(
						"Frappe Cloud support asks to sign in to site {0} as Administrator and to open its server, for ticket #{1}."
					).format(self.site, self.ticket),
					_("On that server, support can open every site, Pilot, and a root terminal."),
					_("Reason: {0}").format(self.reason),
					_("If you allow it, this access lasts 7 days. You can revoke it from the same link."),
				],
				N_("Review request"),
			)

	def send_confirmation_email(self, user: str) -> None:
		self.send_email(
			user,
			_("Support can open {0} and its server").format(self.site),
			[
				_(
					"You allowed Frappe Cloud support to sign in to site {0} as Administrator and to open its server, for ticket #{1}."
				).format(self.site, self.ticket),
				_("On that server, support can open every site, Pilot, and a root terminal."),
				_("Access ends on {0}. Every sign in shows in your team's activity.").format(
					frappe.format(self.access_allowed_till, {"fieldtype": "Datetime"})
				),
			],
			N_("Revoke access"),
		)

	def send_email(self, user: str, subject: str, paragraphs: list[str], action_label: str) -> None:
		email = frappe.db.get_value("User", user, "email")
		frappe.sendmail(
			recipients=[email],
			subject=subject,
			template="notification",
			args={
				"title": escape_html(subject),
				"paragraphs": [escape_html(paragraph) for paragraph in paragraphs],
				"action_label": _(action_label),
				"action_url": escape_html(self.get_link(email)),
			},
			reference_doctype=self.doctype,
			reference_name=self.name,
		)

	def note_on_ticket(self) -> None:
		frappe.enqueue(
			"central.identity.doctype.support_access.support_access.add_helpdesk_note",
			access=self.name,
			enqueue_after_commit=True,
		)


def get_ticket_site(details: dict) -> str:
	site = details.get("custom_site_name")
	if not site or not frappe.db.exists("Site", site):
		frappe.throw(_("The ticket does not name a site on Frappe Cloud."))
	return site


def get_enabled_user(email: str | None) -> str | None:
	return frappe.db.get_value("User", {"email": email, "enabled": 1}) if email else None


def add_helpdesk_note(access: str) -> None:
	"""Tell the agents on the ticket the customer's answer. Central never writes the ticket's Allow
	Site Access field, so its value stays the customer's. A failure stays on the access."""
	doc = frappe.get_doc("Support Access", access)
	note = _("Site access for {0}: {1} by {2}.").format(doc.site, doc.status, doc.answered_by or "-")
	try:
		HelpdeskClient.from_settings().add_ticket_comment(doc.ticket, note)
	except frappe.ValidationError as error:
		doc.add_comment("Info", _("The Helpdesk ticket was not updated: {0}").format(str(error)))


def expire_support_access() -> None:
	"""Hourly: close requests nobody answered and access past its end."""
	now = now_datetime()
	frappe.db.set_value(
		"Support Access", {"status": "Pending", "creation": ("<=", now - REQUEST_LENGTH)}, "status", "Expired"
	)
	frappe.db.set_value(
		"Support Access", {"status": "Accepted", "access_allowed_till": ("<=", now)}, "status", "Expired"
	)


def on_doctype_update() -> None:
	frappe.db.add_index("Support Access", ["ticket", "site"])
	frappe.db.add_index("Support Access", ["status", "access_allowed_till"])
	frappe.db.add_index("Support Access", ["team"])
	frappe.db.add_index("Support Access", ["site"])
