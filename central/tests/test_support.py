from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from central.api.support import (
	create_ticket,
	find_related,
	get_portal_resources,
	get_ticket_options,
	list_tickets,
)
from central.iam import clear_grants_cache
from central.integrations.helpdesk import HelpdeskUnavailable
from central.sso import console_url
from central.support import add_console_note, team_context_line
from central.tests.test_iam import ensure_user
from central.tests.test_staff_viewer import ensure_staff_viewer
from central.tests.utils import ensure_server, set_helpdesk_caller

SERVER_ISSUE = "Slow performance or high load"
SITE_ISSUE = "Domain, DNS, or SSL certificate"


ARTICLE = {
	"name": "kb-1",
	"title": "Mail",
	"excerpt": "",
	"category": None,
	"url": "https://support.test/kb-1",
}
# What an open ticket row adds to a related ticket.
OPEN_TICKET = {
	"status_category": "Open",
	"priority": None,
	"ticket_type": None,
	"creation": "2026-01-01 00:00:00",
	"modified": "2026-01-01 00:00:00",
}


class SupportTestCase(IntegrationTestCase):
	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.db.rollback)
		frappe.db.set_single_value("Central Settings", "articles_enabled", 1)
		self.suffix = frappe.generate_hash(length=6)

		self.owner = ensure_user("support.owner@example.test")
		self.outsider = ensure_user("support.outsider@example.test")
		self.team = self._team("Support", {})
		self.other_team = self._team("Other support", {})
		self.server = ensure_server(f"support-{self.suffix}", self.team, title="web-1")
		self.site = self._site("chat", self.team, self.server)
		self.foreign_server = ensure_server(f"support-foreign-{self.suffix}", self.other_team, title="web-2")
		self.foreign_site = self._site("foreign", self.other_team, self.foreign_server)
		clear_grants_cache()

		self.helpdesk = self.enterContext(
			patch("central.api.support.HelpdeskClient")
		).from_settings.return_value
		self.helpdesk.create_ticket.return_value = {
			"name": "HD-1",
			"subject": "Slow at noon",
			"status": "Open",
			"priority": None,
			"creation": None,
			"url": "https://support.test/help",
		}
		self.customer_helpdesk = self.enterContext(
			patch("central.support.HelpdeskClient")
		).from_settings.return_value
		self.own_ticket = {
			"name": "HD-9",
			"subject": "Broken mail",
			"status": "Open",
			"raised_by": self.owner,
			"url": "https://support.test/help/HD-9",
		}

	def _team(self, label: str, roles: dict[str, str]) -> str:
		members = [{"user": self.owner, "role": "Owner", "status": "Active"}]
		members += [{"user": user, "role": role, "status": "Active"} for user, role in roles.items()]
		team = frappe.get_doc(
			{
				"doctype": "Team",
				"team_name": f"{label} {self.suffix}",
				"owner_user": self.owner,
				"members": members,
			}
		)

		return team.insert().name

	def _add_member(self, user: str, role: str, status: str = "Active") -> None:
		team = frappe.get_doc("Team", self.team)
		team.append("members", {"user": user, "role": role, "status": status})
		team.save()

	def _custom_role(self, capability: str) -> str:
		role = {"doctype": "Team Role", "role_name": f"{capability} {self.suffix}", "team": self.team}
		return frappe.get_doc(role | {"capabilities": [{"capability": capability}]}).insert().name

	def _grant_server(self, user: str, server: str) -> None:
		"""Make `user` a Developer on `server` only."""
		team = frappe.get_doc("Team", self.team)
		team.append(
			"members",
			{
				"user": user,
				"role": "Developer",
				"resource_type": "Server",
				"resource_name": server,
				"status": "Active",
			},
		)
		team.save()
		clear_grants_cache()

	def _site(self, label: str, team: str, server: str) -> str:
		"""A site record without its lifecycle hooks, which would start a trial."""
		site_name = f"{label}-{self.suffix}.example.test"
		frappe.get_doc(
			{"doctype": "Site", "name": site_name, "site_name": site_name, "team": team, "server": server}
		).db_insert()

		return site_name

	def _route(self, label: str, server: str, **values) -> str:
		"""A site route without its hooks, which would call the regional proxy."""
		domain = f"{label}-{self.suffix}.example.test"
		route = {"route_type": "Site", "status": "Active"} | values
		frappe.get_doc(
			{
				"doctype": "Site Domain",
				"domain": domain,
				"team": self.team,
				"server": server,
				"region": "test",
			}
			| route
		).db_insert()

		return domain


class TestSupportTickets(SupportTestCase):
	def test_a_non_member_cannot_create_or_list_tickets(self):
		frappe.set_user(self.outsider)

		with self.assertRaises(frappe.PermissionError):
			create_ticket(self.team, "server", SERVER_ISSUE, description="It broke.")
		with self.assertRaises(frappe.PermissionError):
			list_tickets(self.team)
		self.helpdesk.create_ticket.assert_not_called()
		self.helpdesk.list_open_tickets.assert_not_called()

	def test_a_server_of_another_team_is_refused(self):
		frappe.set_user(self.owner)

		with self.assertRaises(frappe.PermissionError):
			create_ticket(
				self.team, "server", SERVER_ISSUE, description="It broke.", server=self.foreign_server
			)
		self.helpdesk.create_ticket.assert_not_called()

	def test_a_site_of_another_team_is_refused(self):
		frappe.set_user(self.owner)

		with self.assertRaises(frappe.PermissionError):
			create_ticket(self.team, "site", SITE_ISSUE, description="It broke.", site=self.foreign_site)
		self.helpdesk.create_ticket.assert_not_called()

	def test_a_member_scoped_to_one_server_attaches_only_that_server_and_its_sites(self):
		scoped = ensure_user("support.scoped@example.test")
		second_server = ensure_server(f"support-second-{self.suffix}", self.team, title="web-3")
		second_site = self._site("second", self.team, second_server)
		self._grant_server(scoped, self.server)
		self._add_member(scoped, self._custom_role("support:view"))
		frappe.set_user(scoped)

		create_ticket(self.team, "server", SERVER_ISSUE, description="It broke.", server=self.server)
		create_ticket(self.team, "site", SITE_ISSUE, description="It broke.", site=self.site)
		with self.assertRaises(frappe.PermissionError):
			create_ticket(self.team, "server", SERVER_ISSUE, description="It broke.", server=second_server)
		with self.assertRaises(frappe.PermissionError):
			create_ticket(self.team, "site", SITE_ISSUE, description="It broke.", site=second_site)
		self.assertEqual(self.helpdesk.create_ticket.call_count, 2)

	def test_an_unknown_category_or_topic_is_refused(self):
		frappe.set_user(self.owner)

		for category, issue_type in (("help", SERVER_ISSUE), ("server", "Untidy")):
			with self.subTest(category=category, issue_type=issue_type):
				with self.assertRaises(frappe.ValidationError):
					create_ticket(self.team, category, issue_type, description="It broke.")

	def test_an_empty_description_is_refused(self):
		frappe.set_user(self.owner)

		with self.assertRaises(frappe.ValidationError):
			create_ticket(self.team, "server", SERVER_ISSUE, description="   ")
		self.helpdesk.create_ticket.assert_not_called()

	def test_a_member_who_may_allow_access_allows_it_on_the_console_form(self):
		frappe.set_user(self.owner)
		with patch("central.identity.doctype.support_access.support_access.frappe.sendmail"):
			create_ticket(
				self.team,
				"site",
				SITE_ISSUE,
				description="It broke.",
				server=self.server,
				site=self.site,
				allow_support_access=True,
			)

		kwargs = self.helpdesk.create_ticket.call_args.kwargs
		self.assertEqual((kwargs["server"], kwargs["site"]), (self.server, self.site))
		access = frappe.get_doc("Support Access", {"ticket": "HD-1"})
		self.assertEqual(
			(access.status, access.answered_by, access.server, access.site),
			("Accepted", self.owner, self.server, self.site),
		)

	def test_a_member_who_may_allow_access_allows_a_server_without_a_site(self):
		frappe.set_user(self.owner)
		with patch("central.identity.doctype.support_access.support_access.frappe.sendmail"):
			create_ticket(
				self.team,
				"server",
				SERVER_ISSUE,
				description="It broke.",
				server=self.server,
				allow_support_access=True,
			)

		kwargs = self.helpdesk.create_ticket.call_args.kwargs
		self.assertEqual((kwargs["server"], kwargs["site"]), (self.server, None))
		access = frappe.get_doc("Support Access", {"ticket": "HD-1"})
		self.assertEqual((access.status, access.server, access.site), ("Accepted", self.server, None))

	def test_a_failed_allow_tells_the_customer_which_ticket_was_sent(self):
		frappe.set_user(self.owner)
		with (
			patch("central.api.support.SupportAccess.allow_from_console", side_effect=frappe.ValidationError),
			self.assertRaisesRegex(frappe.ValidationError, "ticket HD-1, but access"),
		):
			create_ticket(
				self.team,
				"site",
				SITE_ISSUE,
				description="It broke.",
				server=self.server,
				site=self.site,
				allow_support_access=True,
			)

	def test_only_a_member_who_may_allow_access_allows_it_on_the_console_form(self):
		member = ensure_user("support.member@example.test")
		self._add_member(member, self._custom_role("support:view"))
		clear_grants_cache()

		frappe.set_user(member)
		with self.assertRaises(frappe.PermissionError):
			create_ticket(
				self.team,
				"site",
				SITE_ISSUE,
				description="It broke.",
				server=self.server,
				site=self.site,
				allow_support_access=True,
			)
		frappe.set_user(self.owner)
		with self.assertRaises(frappe.PermissionError):
			create_ticket(self.team, "site", SITE_ISSUE, description="It broke.", allow_support_access=True)
		self.helpdesk.create_ticket.assert_not_called()

	def test_a_ticket_carries_the_team_and_server_context(self):
		frappe.set_user(self.owner)

		ticket = create_ticket(
			self.team,
			"server",
			SERVER_ISSUE,
			subject="Slow at noon",
			description="It lags <badly>\nsince today.",
			server=self.server,
		)

		self.assertEqual(ticket.model_dump(), self.helpdesk.create_ticket.return_value)
		kwargs = self.helpdesk.create_ticket.call_args.kwargs
		self.assertEqual(kwargs["subject"], f"[Server · {SERVER_ISSUE}] Slow at noon")
		self.assertEqual(kwargs["raised_by"], self.owner)
		self.assertEqual(kwargs["customer"], self.team)
		self.assertEqual((kwargs["server"], kwargs["site"]), (self.server, None))
		self.assertEqual(self.customer_helpdesk.ensure_customer.call_args.args[0], self.team)
		self.customer_helpdesk.sync_customer.assert_not_called()
		self.assertIn("It lags &lt;badly&gt;<br>since today.", kwargs["description"])
		self.assertIn(f"Team: {self.team}<br>", kwargs["description"])
		self.assertIn(f"User: {self.owner}<br>", kwargs["description"])
		self.assertIn("Server: web-1 · ", kwargs["description"])
		self.assertIn("<hr><p><strong>Context</strong>", kwargs["description"])

	def test_a_ticket_context_links_to_the_team_and_the_server(self):
		frappe.set_user(self.owner)
		enqueue = self.enterContext(patch("frappe.enqueue"))

		create_ticket(self.team, "server", SERVER_ISSUE, description="It broke.", server=self.server)

		description = self.helpdesk.create_ticket.call_args.kwargs["description"]
		base = frappe.utils.get_url()
		self.assertIn(f'Open in Central: <a href="{base}/app/team/{self.team}">Team</a>', description)
		self.assertIn(f'<a href="{base}/app/virtual-machine/{self.server}">Server</a>', description)
		self.assertNotIn("/app/site/", description)
		self.assertNotIn("view_as", description)

		self.assertEqual(enqueue.call_args.args[0], "central.support.add_console_note")
		add_console_note(enqueue.call_args.kwargs["ticket"], enqueue.call_args.kwargs["team"])
		self.customer_helpdesk.add_ticket_comment.assert_called_once_with(
			"HD-1", f"Open in the console: {console_url(f'/servers?view_as={self.team}&ticket=HD-1')}"
		)

	def test_an_operator_raises_the_ticket_under_their_email(self):
		frappe.set_user("Administrator")

		create_ticket(self.team, "server", SERVER_ISSUE, description="It broke.")

		email = frappe.db.get_value("User", "Administrator", "email")
		self.assertEqual(self.helpdesk.create_ticket.call_args.kwargs["raised_by"], email)

	def test_a_ticket_carries_the_site_context(self):
		frappe.set_user(self.owner)

		create_ticket(self.team, "site", SITE_ISSUE, description="The certificate expired.", site=self.site)

		kwargs = self.helpdesk.create_ticket.call_args.kwargs
		self.assertEqual((kwargs["server"], kwargs["site"]), (self.server, self.site))
		description = kwargs["description"]
		self.assertIn(f"Site: {self.site}", description)
		self.assertIn(f'<a href="{frappe.utils.get_url()}/app/site/{self.site}">Site</a>', description)

	def test_a_site_on_another_server_is_refused_on_the_console_form(self):
		other_server = ensure_server(f"support-other-{self.suffix}", self.team, title="web-3")
		other_site = self._site("other", self.team, other_server)
		frappe.set_user(self.owner)

		with self.assertRaises(frappe.ValidationError):
			create_ticket(
				self.team,
				"site",
				SITE_ISSUE,
				description="It broke.",
				server=self.server,
				site=other_site,
			)
		self.helpdesk.create_ticket.assert_not_called()

	def test_a_long_subject_keeps_the_room_the_label_leaves(self):
		frappe.set_user(self.owner)
		text = "x" * 140

		create_ticket(self.team, "billing", "Credits or spending limit", subject=text, description="Why?")

		subject = self.helpdesk.create_ticket.call_args.kwargs["subject"]
		self.assertLessEqual(len(subject), 140)
		self.assertTrue(subject.startswith("[Billing & plans · Credits or spending limit] "))

	def test_a_blank_subject_falls_back_to_the_issue_type(self):
		frappe.set_user(self.owner)

		create_ticket(self.team, "billing", "Credits or spending limit", subject="  ", description="Why?")

		kwargs = self.helpdesk.create_ticket.call_args.kwargs
		label = "[Billing & plans · Credits or spending limit] Credits or spending limit"
		self.assertEqual(kwargs["subject"], label)

	def test_listing_asks_the_helpdesk_for_the_team(self):
		frappe.set_user(self.owner)

		list_tickets(self.team)

		self.helpdesk.list_open_tickets.assert_called_once_with(self.team, None)

	def test_a_viewer_lists_only_the_tickets_they_raised(self):
		viewer = ensure_user("support.viewer@example.test")
		self._add_member(viewer, "Viewer")
		frappe.set_user(viewer)

		list_tickets(self.team)
		find_related(self.team, "broken mail")

		self.helpdesk.list_open_tickets.assert_called_once_with(self.team, viewer)
		self.helpdesk.list_related_tickets.assert_called_once_with(self.team, "broken mail", viewer)

	def test_a_role_without_support_view_is_refused(self):
		member = ensure_user("support.norole@example.test")
		self._add_member(member, self._custom_role("server:view"))
		frappe.set_user(member)

		with self.assertRaises(frappe.PermissionError):
			list_tickets(self.team)
		self.helpdesk.list_open_tickets.assert_not_called()

	def test_a_teammates_ticket_does_not_link_to_the_portal(self):
		developer = ensure_user("support.developer@example.test")
		self._add_member(developer, "Developer")
		mate = self.own_ticket | {"name": "HD-8", "url": "https://support.test/help/HD-8"}
		mine = self.own_ticket | {"raised_by": developer.upper()}
		self.helpdesk.list_open_tickets.return_value = [ticket | OPEN_TICKET for ticket in (mine, mate)]
		self.helpdesk.list_related_tickets.return_value = [mine, mate]

		frappe.set_user(developer)
		for tickets in (list_tickets(self.team), find_related(self.team, "broken mail").tickets):
			self.assertEqual([ticket.url for ticket in tickets], [mine["url"], None])

		frappe.set_user("Administrator")
		self.assertEqual([ticket.url for ticket in list_tickets(self.team)], [mine["url"], mate["url"]])

	def test_a_suspended_team_member_can_open_and_list_tickets(self):
		team = frappe.get_doc("Team", self.team)
		team.status = "Suspended"
		team.save()

		frappe.set_user(self.owner)
		create_ticket(self.team, "account", "Team suspension or archive", description="Why suspended?")
		list_tickets(self.team)

		self.helpdesk.create_ticket.assert_called_once()
		self.helpdesk.list_open_tickets.assert_called_once_with(self.team, self.owner)

	def test_a_suspended_team_member_without_a_team_argument_resolves_their_only_team(self):
		solo = ensure_user("support.solo@example.test")
		team = (
			frappe.get_doc(
				{
					"doctype": "Team",
					"team_name": f"Solo {self.suffix}",
					"owner_user": solo,
					"members": [{"user": solo, "role": "Owner", "status": "Active"}],
				}
			)
			.insert()
			.name
		)
		doc = frappe.get_doc("Team", team)
		doc.status = "Suspended"
		doc.save()

		frappe.set_user(solo)
		create_ticket(None, "account", "Team suspension or archive", description="Why suspended?")

		description = self.helpdesk.create_ticket.call_args.kwargs["description"]
		self.assertIn(f"Team: {team}<br>", description)

	def test_ticket_options_flag_the_critical_issues(self):
		frappe.set_user(self.owner)

		options = get_ticket_options(self.team)

		self.assertEqual([option.key for option in options], ["server", "site", "billing", "account"])
		server = options[0]
		self.assertEqual(server.label, "Server")
		self.assertEqual(set(server.issues[0].model_dump()), {"label", "is_critical"})
		critical = {issue.label for issue in server.issues if issue.is_critical}
		self.assertEqual(critical, {"Unreachable or down"})
		billing = next(option for option in options if option.key == "billing")
		self.assertIn(
			{"label": "Payment method or failed charge", "is_critical": True},
			[issue.model_dump(exclude_unset=True) for issue in billing.issues],
		)

	def test_a_critical_issue_is_urgent_and_any_other_takes_the_helpdesk_default(self):
		frappe.set_user(self.owner)

		create_ticket(self.team, "server", "Unreachable or down", description="Down.")
		self.assertEqual(self.helpdesk.create_ticket.call_args.kwargs["priority"], "Critical")

		create_ticket(self.team, "server", SERVER_ISSUE, description="Slow.")
		self.assertIsNone(self.helpdesk.create_ticket.call_args.kwargs["priority"])

	def test_find_related_skips_helpdesk_for_a_short_query(self):
		frappe.set_user(self.owner)

		self.assertEqual(
			find_related(self.team, " ab ").model_dump(exclude_unset=True), {"articles": [], "tickets": []}
		)
		self.helpdesk.search_articles.assert_not_called()
		self.helpdesk.list_related_tickets.assert_not_called()

	def test_find_related_is_refused_for_a_non_member(self):
		frappe.set_user(self.outsider)

		with self.assertRaises(frappe.PermissionError):
			find_related(self.team, "broken mail")
		self.helpdesk.search_articles.assert_not_called()

	def test_find_related_asks_for_articles_and_the_team_tickets(self):
		frappe.set_user(self.owner)
		self.helpdesk.search_articles.return_value = [ARTICLE]
		self.helpdesk.list_related_tickets.return_value = [self.own_ticket]

		result = find_related(self.team, "  broken mail ")

		self.assertEqual(result.model_dump(), {"articles": [ARTICLE], "tickets": [self.own_ticket]})
		self.helpdesk.search_articles.assert_called_once_with("broken mail")
		self.helpdesk.list_related_tickets.assert_called_once_with(self.team, "broken mail", None)

	def test_find_related_skips_articles_when_they_are_disabled(self):
		frappe.set_user(self.owner)
		frappe.db.set_single_value("Central Settings", "articles_enabled", 0)
		self.helpdesk.list_related_tickets.return_value = [self.own_ticket]

		result = find_related(self.team, "broken mail")

		self.helpdesk.search_articles.assert_not_called()
		self.assertEqual(result.model_dump(), {"articles": [], "tickets": [self.own_ticket]})

	def test_find_related_keeps_tickets_when_the_articles_fail(self):
		frappe.set_user(self.owner)
		self.helpdesk.search_articles.side_effect = HelpdeskUnavailable("down")
		self.helpdesk.list_related_tickets.return_value = [self.own_ticket]

		result = find_related(self.team, "broken mail")

		self.assertEqual(result.model_dump(), {"articles": [], "tickets": [self.own_ticket]})

	def test_find_related_reports_an_outage_when_both_searches_fail(self):
		frappe.set_user(self.owner)
		self.helpdesk.search_articles.side_effect = HelpdeskUnavailable("down")
		self.helpdesk.list_related_tickets.side_effect = HelpdeskUnavailable("down")

		with self.assertRaises(HelpdeskUnavailable):
			find_related(self.team, "broken mail")

	def test_customer_text_cannot_forge_the_team_context_marker(self):
		frappe.set_user(self.owner)
		forged = team_context_line("OTHER")

		create_ticket(self.team, "server", SERVER_ISSUE, description=f"It broke.\n{forged}")

		description = self.helpdesk.create_ticket.call_args.kwargs["description"]
		self.assertNotIn(forged, description)
		self.assertIn("&lt;hr&gt;&lt;p&gt;&lt;strong&gt;Context", description)
		self.assertIn(team_context_line(self.team), description)

	def test_an_unavailable_helpdesk_reaches_the_caller(self):
		frappe.set_user(self.owner)
		self.helpdesk.create_ticket.side_effect = HelpdeskUnavailable("down")

		with self.assertRaises(HelpdeskUnavailable):
			create_ticket(self.team, "server", SERVER_ISSUE, description="It broke.")


class TestPortalResources(SupportTestCase):
	def setUp(self):
		super().setUp()
		self.staff = ensure_staff_viewer("support.staff@example.test")
		set_helpdesk_caller(self, self.staff)

	def _resources_as_staff(self, email: str) -> dict:
		frappe.set_user(self.staff)
		return get_portal_resources(email)

	def test_only_the_helpdesk_caller_reads_an_accounts_resources(self):
		other_staff = ensure_staff_viewer("support.other.staff@example.test")
		for user in (self.owner, other_staff):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError, msg=user):
				get_portal_resources(self.outsider)

	def test_a_member_gets_the_live_servers_and_their_sites_of_every_team(self):
		terminated = ensure_server(f"support-gone-{self.suffix}", self.team, status="Terminated")
		self._site("gone", self.team, terminated)

		resources = self._resources_as_staff(self.owner)

		team_title = f"Support {self.suffix}"
		servers = {server.value: server for server in resources.servers}
		self.assertEqual(set(servers), {self.server, self.foreign_server})
		self.assertEqual(
			(servers[self.server].label, servers[self.server].team, servers[self.server].team_title),
			(f"web-1 ({team_title})", self.team, team_title),
		)
		self.assertTrue(servers[self.server].can_allow_access)
		sites = {site.value: site for site in resources.sites}
		self.assertEqual(set(sites), {self.site, self.foreign_site})
		site = sites[self.site]
		self.assertTrue(site.label.endswith(f" ({team_title})"))
		self.assertEqual((site.team, site.server), (self.team, self.server))
		self.assertTrue(site.console_url.endswith(f"/dashboard/servers/{self.server}?team={self.team}"))
		self.assertTrue(site.can_allow_access)

	def test_a_site_made_inside_a_server_is_listed_from_its_active_route(self):
		inside = self._route("inside", self.server)
		self._route("pending", self.server, status="Pending")
		self._route("chat", self.server, site=self.site)
		self._route("shop", self.server, route_type="Domain")

		resources = self._resources_as_staff(self.owner)

		sites = {site.value: site for site in resources.sites}
		self.assertEqual(set(sites), {self.site, self.foreign_site, inside})
		site = sites[inside]
		team_title = f"Support {self.suffix}"
		self.assertEqual(site.label, f"{inside} ({team_title})")
		self.assertEqual((site.team, site.team_title, site.server), (self.team, team_title, self.server))
		self.assertTrue(site.console_url.endswith(f"/dashboard/servers/{self.server}?team={self.team}"))
		self.assertTrue(site.can_allow_access)

	def test_only_a_member_with_console_access_can_allow_support_access(self):
		billing = ensure_user("support.portal.billing@example.test")
		self._add_member(billing, "Billing")
		clear_grants_cache()

		resources = self._resources_as_staff(billing)

		self.assertEqual([server.label for server in resources.servers], [f"web-1 (Support {self.suffix})"])
		self.assertFalse(resources.servers[0].can_allow_access)
		self.assertEqual([site.value for site in resources.sites], [self.site])
		self.assertFalse(resources.sites[0].can_allow_access)

	def test_a_team_without_support_access_is_left_out(self):
		member = ensure_user("support.portal.nosupport@example.test")
		self._add_member(member, self._custom_role("server:view"))
		clear_grants_cache()

		resources = self._resources_as_staff(member)

		self.assertEqual(
			resources.model_dump(exclude_unset=True), {"has_account": True, "servers": [], "sites": []}
		)

	def test_a_member_scoped_to_one_server_gets_only_that_server_and_its_sites(self):
		scoped = ensure_user("support.portal.scoped@example.test")
		second_server = ensure_server(f"support-portal-second-{self.suffix}", self.team, title="web-3")
		self._site("portal-second", self.team, second_server)
		self._route("portal-inside", second_server)
		self._grant_server(scoped, self.server)
		self._add_member(scoped, self._custom_role("support:view"))
		clear_grants_cache()

		resources = self._resources_as_staff(scoped)

		self.assertEqual([server.label for server in resources.servers], [f"web-1 (Support {self.suffix})"])
		self.assertEqual([site.value for site in resources.sites], [self.site])
		self.assertTrue(resources.sites[0].can_allow_access)

	def test_an_account_outside_every_team_gets_no_resources(self):
		resources = self._resources_as_staff(self.outsider)

		self.assertEqual(
			resources.model_dump(exclude_unset=True), {"has_account": True, "servers": [], "sites": []}
		)

	def test_an_unknown_email_has_no_account(self):
		resources = self._resources_as_staff("nobody@example.test")

		self.assertFalse(resources.has_account)
