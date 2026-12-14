from __future__ import annotations

import html
import re
from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.utils import get_user_display_id, now_datetime
from rq import Retry

from central.iam import (
	can,
	get_active_team_member_users,
	get_user_team_names_with_capability,
	is_support_access_approver,
	user_has_operator_bypass,
)
from central.infrastructure.doctype.site.site import Site
from central.integrations.helpdesk import HelpdeskClient
from central.sso import console_url

SUPPORT_CATEGORIES: dict[str, tuple[str, ...]] = {
	"server": (
		"Unreachable or down",
		"Slow performance or high load",
		"Resize, disk, or plan",
		"SSH, console, or networking",
		"Snapshots or backups",
		"Other server issue",
	),
	"site": (
		"Site setup or provisioning failed",
		"Domain, DNS, or SSL certificate",
		"App installation or update",
		"Sign-in or administrator access",
		"Email delivery",
		"Other site issue",
	),
	"billing": (
		"Invoice or tax question",
		"Payment method or failed charge",
		"Credits or spending limit",
		"Plan or subscription",
		"Other billing question",
	),
	"account": (
		"Sign-in or verification",
		"Team members, roles, or invitations",
		"Object storage or LLM service",
		"Team suspension or archive",
		"Other account question",
	),
}

CATEGORY_LABELS = {
	"server": "Server",
	"site": "Site & app",
	"billing": "Billing & plans",
	"account": "Account & team",
}

CRITICAL_ISSUES = {
	"Unreachable or down",
	"Site setup or provisioning failed",
	"Payment method or failed charge",
}

MAXIMUM_SUBJECT_LENGTH = 140

SERVER_FIELDS = ("name", "resource_id", "atlas_vm_id", "title", "region", "status", "plan")
SITE_FIELDS = ("name", "subdomain", "server")

# Passes a sync makes while the team keeps changing, so a member edit is never left out.
SYNC_ATTEMPTS = 3


TEAM_CONTEXT_FORMAT = "<hr><p><strong>Context</strong><br>Team: {0}<br>"
TEAM_CONTEXT_PREFIX, TEAM_CONTEXT_SUFFIX = TEAM_CONTEXT_FORMAT.split("{0}")
TEAM_CONTEXT_PATTERN = re.compile(f"{re.escape(TEAM_CONTEXT_PREFIX)}([^<]+){re.escape(TEAM_CONTEXT_SUFFIX)}")


def team_context_line(team: str) -> str:
	"""The marker for a ticket's team. It names the team for an agent and lets the one-time
	backfill find a ticket's team. Central escapes the customer's text first, so it cannot be faked."""
	return TEAM_CONTEXT_FORMAT.format(html.escape(team))


def ticket_team(description: str) -> str | None:
	"""The team a ticket was opened for, read from the line that `team_context_line` writes."""
	match = TEAM_CONTEXT_PATTERN.search(description)

	return html.unescape(match.group(1)) if match else None


def is_articles_enabled() -> bool:
	"""Help articles stay hidden until an operator enables them, because a new deployment has none."""
	return bool(frappe.db.get_single_value("Central Settings", "articles_enabled"))


def is_helpdesk_configured() -> bool:
	"""Whether Central Settings holds the Helpdesk URL, key and secret, the same check the console makes."""
	return bool(frappe.get_cached_doc("Central Settings").help_links()["in_app_tickets"])


def get_ticket_options() -> list[dict]:
	"""The categories and issues the console offers, in catalog order."""
	return [
		{
			"key": key,
			"label": CATEGORY_LABELS[key],
			"issues": [{"label": issue, "is_critical": issue in CRITICAL_ISSUES} for issue in issues],
		}
		for key, issues in SUPPORT_CATEGORIES.items()
	]


def resolve_priority(issue_type: str) -> str | None:
	"""A critical issue reaches support first. Every other ticket takes Helpdesk's default."""
	return "Critical" if issue_type in CRITICAL_ISSUES else None


def keep_own_ticket_links(tickets: list[dict]) -> list[dict]:
	"""Helpdesk's portal opens a ticket only for the person who raised it, so a teammate's ticket
	shows without a link. An operator keeps every link, because staff open tickets as agents."""
	if user_has_operator_bypass():
		return tickets

	email = (frappe.db.get_value("User", frappe.session.user, "email") or "").lower()

	return [
		ticket if (ticket.get("raised_by") or "").lower() == email else ticket | {"url": None}
		for ticket in tickets
	]


def get_ticket_owner_filter(team: str) -> str | None:
	"""The email whose tickets alone the caller may list, or None when they may list the whole
	team's. A Customer Manager in Helpdesk, a `support:manage` holder, sees every team ticket."""
	if user_has_operator_bypass() or can(frappe.session.user, team, "support:manage"):
		return None

	return get_user_email()


def get_customer_title(team: str) -> str:
	"""How a Helpdesk link names the team's customer, such as `Acme (TEAM-00012)`.
	The customer stays named by the team id, so filters and search keep working."""
	return "{0} ({1})".format(frappe.db.get_value("Team", team, "team_name"), team)


def get_customer_contacts(team: str) -> list[dict]:
	"""The Active members of `team` as Helpdesk customer contacts, one per user.
	A member who manages the team is a Helpdesk Customer Manager."""
	users = get_active_team_member_users(team)
	if not users:
		return []

	# A job or a migration, so the caller's User permissions must not apply.
	rows = frappe.get_all("User", filters={"name": ["in", users]}, fields=["name", "email", "full_name"])
	details = {row.name: row for row in rows}

	return [
		{
			"email": details[user].email,
			"full_name": details[user].full_name or "",
			"is_manager": can(user, team, "support:manage"),
		}
		for user in users
		if details.get(user) and details[user].email
	]


def sync_helpdesk_customer(team: str) -> None:
	"""Copy `team` and its Active members to Helpdesk as a customer and its contacts.
	A change that lands while this runs is copied by one more pass."""
	client = HelpdeskClient.from_settings()
	for _attempt in range(SYNC_ATTEMPTS):
		started = now_datetime()
		client.sync_customer(team, get_customer_title(team), get_customer_contacts(team))
		modified = frappe.db.get_value("Team", team, "modified")
		if not modified or modified <= started:
			return


def ensure_helpdesk_customer(team: str) -> None:
	"""Create the team's customer when it is missing, so an opened ticket can name it.
	The contacts stay with the queued sync, which a member change already starts."""
	HelpdeskClient.from_settings().ensure_customer(team, get_customer_title(team))


def enqueue_helpdesk_customer_sync(team: str) -> None:
	"""Queue one Helpdesk customer sync of `team` after the commit, when Helpdesk is configured."""
	if not is_helpdesk_configured():
		return

	frappe.enqueue(
		"central.support.sync_helpdesk_customer",
		team=team,
		enqueue_after_commit=True,
		job_id=f"helpdesk_customer::{team}",
		deduplicate=True,
		rq_retry=Retry(max=3, interval=[30, 120, 600]),
	)


def assign_marked_tickets() -> None:
	"""Give each ticket without a customer the team its marker names, in one call per team."""
	if not is_helpdesk_configured():
		return

	client = HelpdeskClient.from_settings()
	known_teams = set(frappe.get_all("Team", pluck="name"))
	tickets_by_team: dict[str, list[str]] = {}
	for ticket in client.list_marked_tickets():
		team = ticket_team(ticket.get("description") or "")
		if team in known_teams:
			tickets_by_team.setdefault(team, []).append(ticket["name"])

	for team, tickets in tickets_by_team.items():
		try:
			client.set_ticket_customer(tickets, team)
		except Exception as error:
			frappe.log_error(title="Helpdesk customer backfill failed", message=f"{team}: {error}")


def get_user_email() -> str:
	"""The caller's email. A session user is usually an email, but an operator is `Administrator`.
	Helpdesk validates the ticket's `raised_by` as an email address."""
	email = frappe.db.get_value("User", frappe.session.user, "email")
	if not email:
		frappe.throw(_("Your account has no email address, so a ticket cannot be raised."))

	return email


def validate_ticket(category: str, issue_type: str, description: str) -> None:
	if category not in SUPPORT_CATEGORIES:
		frappe.throw(_("Choose what the ticket is about."))
	if issue_type not in SUPPORT_CATEGORIES[category]:
		frappe.throw(_("Choose the issue that fits your problem."))
	if not description.strip():
		frappe.throw(_("Describe the problem so the team can help."))


def get_server(team: str, server: str) -> dict:
	"""The named server, only when this team owns it and the caller may view it.
	The ticket shows the server's details back to the caller, so a scoped grant must cover it."""
	rows = frappe.get_list(
		"Virtual Machine", filters={"resource_id": server, "team": team}, fields=list(SERVER_FIELDS), limit=1
	)
	if not rows:
		frappe.throw(_("You can't attach that server to a ticket."), frappe.PermissionError)

	return rows[0]


def get_site(team: str, site: str) -> dict:
	"""The named site, only when this team owns it and the caller may view it."""
	rows = frappe.get_list("Site", filters={"name": site, "team": team}, fields=list(SITE_FIELDS), limit=1)
	if not rows:
		frappe.throw(_("You can't attach that site to a ticket."), frappe.PermissionError)

	return rows[0]


def resolve_ticket_targets(
	team: str, server: str | None, site: str | None
) -> tuple[dict | None, dict | None]:
	"""The team's server and optional site for a console ticket, deriving the server from the site."""
	server_row = get_server(team, server) if server else None
	site_row = get_site(team, site) if site else None
	if not site_row:
		return server_row, None
	if not server_row:
		return get_server(team, site_row["server"]), site_row
	if server_row["name"] != site_row["server"]:
		frappe.throw(_("The site is not on the selected server."))

	return server_row, site_row


def get_portal_resources(email: str) -> dict:
	"""The servers and sites that the enabled account with `email` may raise a ticket about, as Helpdesk options.
	Only teams where the account holds `support:view` count, and the lists run under its grants, so a member
	scoped to one server sees only that server. Each label names its team, so the customer can tell them from v1 entries."""
	user = frappe.db.get_value("User", {"email": email, "enabled": 1})
	if not user:
		return {"has_account": False, "servers": [], "sites": []}

	teams = get_user_team_names_with_capability(user, "support:view")
	# Read as the system: these are the account's own teams, named for the portal's labels.
	team_titles = (
		dict(frappe.db.get_values("Team", {"name": ["in", teams]}, ["name", "team_name"])) if teams else {}
	)
	servers = get_portal_servers(user, team_titles)
	sites = get_portal_sites(user, servers, team_titles) + get_portal_server_sites(user, servers)

	return {"has_account": True, "servers": servers, "sites": sites}


def get_portal_servers(user: str, team_titles: dict[str, str]) -> list[dict]:
	"""The live servers of the given teams that `user` may view, with each one's team and plan title."""
	if not team_titles:
		return []

	rows = frappe.get_list(
		"Virtual Machine",
		filters={"team": ["in", list(team_titles)], "status": ["!=", "Terminated"]},
		fields=["name", "title", "team", "plan"],
		order_by="title asc",
		limit_page_length=0,
		user=user,
	)
	plans = list({row.plan for row in rows if row.plan})
	# Plan titles are catalog data, the same for every team, and customers do not read Plan.
	plan_titles = (
		dict(frappe.db.get_values("Plan", {"name": ["in", plans]}, ["name", "title"])) if plans else {}
	)

	return [
		{
			"label": f"{row.title or row.name} ({team_titles[row.team]})",
			"value": row.name,
			"team": row.team,
			"team_title": team_titles[row.team],
			"plan": plan_titles.get(row.plan),
			"can_allow_access": is_support_access_approver(user, row.team, row.name),
		}
		for row in rows
	]


def get_portal_sites(user: str, servers: list[dict], team_titles: dict[str, str]) -> list[dict]:
	"""The sites on `servers` that `user` may view. A site shows its console address and keeps its name.
	`can_allow_access` says whether `user` may allow support to sign in to it as Administrator."""
	plans = {server["value"]: server["plan"] for server in servers}
	if not plans:
		return []

	rows = frappe.get_list(
		"Site",
		filters={"server": ["in", list(plans)], "trial_state": ["!=", "Deleted"]},
		fields=["name", "subdomain", "renamed_at", "team", "server"],
		order_by="name asc",
		limit_page_length=0,
		user=user,
	)

	return [
		{
			"label": f"{Site.get_primary_url(row.name, row.subdomain, row.renamed_at).removeprefix('https://')} ({team_titles[row.team]})",
			"value": row.name,
			"team": row.team,
			"team_title": team_titles[row.team],
			"server": row.server,
			"plan": plans[row.server],
			"console_url": console_url(f"/servers/{row.server}", row.team),
			"can_allow_access": is_support_access_approver(user, row.team, row.server),
		}
		for row in rows
	]


def get_portal_server_sites(user: str, servers: list[dict]) -> list[dict]:
	"""The sites a customer made inside `servers` that `user` may view. Central keeps only their active route,
	not a Site, so they give no Administrator login. `can_allow_access` covers the site's server."""
	servers_by_name = {server["value"]: server for server in servers}
	if not servers_by_name:
		return []

	routes = frappe.get_list(
		"Site Domain",
		filters={
			"server": ["in", list(servers_by_name)],
			"route_type": "Site",
			"site": ["is", "not set"],
			"status": "Active",
		},
		fields=["domain", "server"],
		order_by="domain asc",
		limit_page_length=0,
		user=user,
	)

	sites = []
	for route in routes:
		server = servers_by_name[route.server]
		sites.append(
			{
				"label": f"{route.domain} ({server['team_title']})",
				"value": route.domain,
				"team": server["team"],
				"team_title": server["team_title"],
				"server": route.server,
				"plan": server["plan"],
				"console_url": console_url(f"/servers/{route.server}", server["team"]),
				"can_allow_access": is_support_access_approver(user, server["team"], route.server),
			}
		)

	return sites


def build_subject(category: str, issue_type: str, subject: str) -> str:
	"""The ticket list shows one line, so the category and topic lead it.
	The customer's words keep whatever room the label leaves."""
	label = f"[{CATEGORY_LABELS[category]} · {issue_type}]"
	text = subject.strip() or issue_type
	room = MAXIMUM_SUBJECT_LENGTH - len(label) - 1

	return f"{label} {text[:room]}" if room > 0 else label[:MAXIMUM_SUBJECT_LENGTH]


def build_description(
	description: str,
	team: str,
	category: str,
	issue_type: str,
	server: dict | None,
	site: dict | None,
) -> str:
	"""The customer's words, then a block that says who raised the ticket and what it is about.
	A team reads its open tickets by the exact team line in this block.
	The customer's text is escaped, so it cannot fake that line."""
	details = [
		("User", get_user_display_id()),
		("Category", CATEGORY_LABELS[category]),
		("Topic", issue_type),
	]
	details.extend(describe_server(server))
	details.extend(describe_site(site))
	context = "".join(f"{html.escape(label)}: {html.escape(value)}<br>" for label, value in details)

	return (
		f"{format_text(description)}{team_context_line(team)}{context}{central_links(team, server, site)}</p>"
	)


def central_links(team: str, server: dict | None, site: dict | None) -> str:
	"""Links to the records the ticket is about, so an agent opens them from the ticket."""
	base = frappe.utils.get_url()
	links = [f'<a href="{base}/app/team/{html.escape(team, quote=True)}">Team</a>']
	if server:
		name = html.escape(server["name"], quote=True)
		links.append(f'<a href="{base}/app/virtual-machine/{name}">Server</a>')
	if site:
		links.append(f'<a href="{base}/app/site/{html.escape(site["name"], quote=True)}">Site</a>')

	return f"Open in Central: {' · '.join(links)}<br>"


def add_console_note(ticket: str, team: str) -> None:
	"""Background job: an agent note on a new ticket with the console link that names the ticket,
	so a support session opened from it records the ticket in its reason."""
	link = console_url("/servers?" + urlencode({"view_as": team, "ticket": ticket}))
	HelpdeskClient.from_settings().add_ticket_comment(ticket, f"Open in the console: {link}")


def describe_server(server: dict | None) -> list[tuple[str, str]]:
	if not server:
		return []
	parts = (
		server["title"],
		server["resource_id"],
		server["region"],
		server["plan"],
		server["status"],
	)

	return [("Server", " · ".join(part for part in parts if part))]


def describe_site(site: dict | None) -> list[tuple[str, str]]:
	if not site:
		return []
	address = f"{site['subdomain']} ({site['name']})" if site["subdomain"] else site["name"]

	return [("Site", f"{address} on {site['server']}" if site["server"] else address)]


def format_text(text: str) -> str:
	"""The customer's text goes into HTML, so escape it and keep its line breaks."""
	return html.escape(text.strip()).replace("\n", "<br>")
