from __future__ import annotations

from collections.abc import Callable

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import now_datetime

from central import support
from central.api.models.teams import (
	PortalResources,
	RelatedHelp,
	SiteAccessState,
	TeamSupportAccess,
	TeamTicket,
	Ticket,
	TicketCategory,
)
from central.iam import is_support_access_approver
from central.identity.doctype.support_access.support_access import REQUEST_LENGTH, Answer, SupportAccess
from central.integrations.helpdesk import HelpdeskClient, HelpdeskUnavailable
from central.utils.guards import require_support_team_member, require_team_member


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=60 * 60, ip_based=False, user_based=True)
@require_support_team_member
def create_ticket(
	team: str | None = None,
	category: str = "",
	issue_type: str = "",
	subject: str = "",
	description: str = "",
	server: str | None = None,
	site: str | None = None,
	allow_support_access: bool = False,
) -> Ticket:
	"""Open a support ticket for the caller's team.
	`category` is a `key` and `issue_type` one of its issue labels from `get_ticket_options`.
	A `server` or `site` is checked against the team first, then attached as context.
	`allow_support_access` lets support access `server` for 7 days, when the caller may allow it.
	A `site` is optional and only gives support the one-click Administrator login."""
	support.validate_ticket(category, issue_type, description)
	server_row, site_row = support.resolve_ticket_targets(team, server, site)
	server_name = server_row["name"] if server_row else None
	site_name = site_row["name"] if site_row else None
	if allow_support_access:
		SupportAccess.require_approver(team, server_name, frappe.session.user)
	support.ensure_helpdesk_customer(team)

	ticket = HelpdeskClient.from_settings().create_ticket(
		subject=support.build_subject(category, issue_type, subject),
		description=support.build_description(description, team, category, issue_type, server_row, site_row),
		raised_by=support.get_user_email(),
		customer=team,
		priority=support.resolve_priority(issue_type),
		server=server_name,
		site=site_name,
	)
	if allow_support_access:
		try:
			SupportAccess.allow_from_console(ticket["name"], server_name, site_name, frappe.session.user)
		except Exception:
			# Helpdesk already has the ticket, so name it and do not let the customer send it again.
			frappe.throw(
				_(
					"Support got ticket {0}, but access to {1} was not allowed. Support can ask you for it on the ticket."
				).format(ticket["name"], server_row["title"] or server_name)
			)
	frappe.enqueue(
		"central.support.add_console_note", ticket=ticket["name"], team=team, enqueue_after_commit=True
	)

	return Ticket(**ticket)


@frappe.whitelist(methods=["GET"])
@require_support_team_member
def get_ticket_options(team: str | None = None) -> list[TicketCategory]:
	"""The categories and issues a ticket can be about."""
	return [TicketCategory(**category) for category in support.get_ticket_options()]


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=60, seconds=60, ip_based=False, user_based=True)
@require_support_team_member
def find_related(team: str | None = None, query: str = "") -> RelatedHelp:
	"""Articles and the team's past tickets that match `query`, before a ticket is opened.
	A query shorter than 3 characters skips Helpdesk, because it matches everything."""
	query = query.strip()
	if len(query) < 3:
		return RelatedHelp(articles=[], tickets=[])

	client = HelpdeskClient.from_settings()
	if support.is_articles_enabled():
		articles, articles_failed = _search_or_empty(client.search_articles, query)
	else:
		articles, articles_failed = [], False
	tickets, tickets_failed = _search_or_empty(
		client.list_related_tickets, team, query, support.get_ticket_owner_filter(team)
	)
	if articles_failed and tickets_failed:
		frappe.throw(_("Support is unavailable right now. Try again in a few minutes."), HelpdeskUnavailable)

	return RelatedHelp(articles=articles, tickets=support.keep_own_ticket_links(tickets))


def _search_or_empty(search: Callable, *args) -> tuple[list, bool]:
	"""One failed source leaves the other visible. Both failing is a real outage.
	The Helpdesk client has already logged the failure."""
	try:
		return search(*args), False
	except frappe.ValidationError:
		return [], True


@frappe.whitelist(methods=["GET"])
def get_portal_resources(email: str) -> PortalResources:
	"""The servers and sites a customer may pick in the Helpdesk portal's ticket form.
	Only the Helpdesk Caller in Central Settings, or support staff, may ask."""
	frappe.get_cached_doc("Central Settings").require_helpdesk_caller(frappe.session.user)
	return PortalResources(**support.get_portal_resources(email))


@frappe.whitelist(methods=["GET"])
@require_support_team_member
def list_tickets(team: str | None = None) -> list[TeamTicket]:
	"""The team's open tickets, newest first. Only the caller's own tickets link to the portal."""
	tickets = HelpdeskClient.from_settings().list_open_tickets(team, support.get_ticket_owner_filter(team))
	return [TeamTicket(**ticket) for ticket in support.keep_own_ticket_links(tickets)]


@frappe.whitelist(methods=["GET"])
@require_team_member
def list_support_access(team: str | None = None) -> list[TeamSupportAccess]:
	"""The team's open support requests, then its open access, soonest to end first.
	Members without `server:view` on the access's server get none."""
	now = now_datetime()
	fields = ["name", "site", "server", "ticket", "status", "access_allowed_till", "answered_by"]
	requests = frappe.get_list(
		"Support Access",
		filters={"team": team, "status": "Pending", "creation": (">", now - REQUEST_LENGTH)},
		fields=fields,
		order_by="creation asc",
	)
	accesses = frappe.get_list(
		"Support Access",
		filters={"team": team, "status": "Accepted", "access_allowed_till": (">", now)},
		fields=fields,
		order_by="access_allowed_till asc",
	)
	user = frappe.session.user
	return [
		TeamSupportAccess(
			name=row.name,
			site=row.site,
			server=row.server,
			ticket=row.ticket,
			status=row.status,
			access_allowed_till=str(row.access_allowed_till) if row.access_allowed_till else None,
			can_answer=row.answered_by == user or is_support_access_approver(user, team, row.server),
		)
		for row in requests + accesses
	]


@frappe.whitelist(methods=["POST"])
def answer_support_access(name: str, answer: Answer) -> None:
	"""Allow, decline, or end a Support Access from the console. `SupportAccess.answer` decides who may."""
	access = frappe.get_doc("Support Access", name, for_update=True)
	access.check_permission("read")
	access.answer(frappe.session.user, answer)


@frappe.whitelist(methods=["POST"])
def record_site_access_consent(ticket: str) -> SiteAccessState:
	"""Helpdesk calls this when a customer answers Allow Site Access: Yes on a new ticket.
	Central reads the ticket itself before it gives access, so the caller cannot invent consent.
	Only Helpdesk may call it: support staff must ask the customer with `request_site_access`."""
	frappe.get_cached_doc("Central Settings").require_helpdesk_caller(
		frappe.session.user, allow_support_staff=False
	)
	return _access_state(SupportAccess.record_consent(ticket))


@frappe.whitelist(methods=["POST"])
def request_site_access(ticket: str, reason: str, agent: str | None = None) -> SiteAccessState:
	"""Ask the customer by email to allow support to access the ticket's server."""
	frappe.get_cached_doc("Central Settings").require_helpdesk_caller(frappe.session.user)
	return _access_state(SupportAccess.request(ticket, reason, agent))


# nosemgrep: guest-whitelisted-method -- the signed link is checked in SupportAccess.from_signed_link.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60)
def answer_site_access(access: str, email: str, signature: str, answer: Answer) -> SiteAccessState:
	"""The customer's answer from the emailed link: accept, reject, or revoke."""
	doc = SupportAccess.from_signed_link(access, email, signature)
	doc.answer(email, answer)
	return _access_state(doc)


def _access_state(access: SupportAccess) -> SiteAccessState:
	return SiteAccessState(
		name=access.name,
		status=access.status,
		site=access.site,
		access_allowed_till=access.access_allowed_till,
	)
