# Copyright (c) 2026, frappe and Contributors
# See license.txt

import json
from unittest.mock import patch

import frappe
import requests
from frappe.tests import IntegrationTestCase

from central.errors import MailroomUnavailable
from central.identity.doctype.team.archive import get_archive_checks
from central.services import mail
from central.services.api import mail as api
from central.tests.test_iam import ensure_user
from central.tests.utils import oauth_request

MAILROOM = "https://mailroom.example.test"
TENANT_ID = "0199e1a2-3b4c-7d5e-8f60-123456789abc"
HOSTNAME = "mail.bom.example.test"
DOMAIN = "acme.example.test"
EMAIL = f"jane@{DOMAIN}"
ALIAS = f"j.doe@{DOMAIN}"
PROFILE = {
	"tenant": TENANT_ID,
	"mail_hostname": HOSTNAME,
	"jmap_url": f"https://{HOSTNAME}",
	"limits": {"max_domains": 10, "max_accounts": 500, "send_limits": [50, 250, 500, 1000, 2500]},
	"usage": {"domains": 0, "accounts": 0},
}


def response(status: int, body: dict | None = None) -> requests.Response:
	reply = requests.Response()
	reply.status_code = status
	reply._content = json.dumps(body).encode() if body else b""
	return reply


def answer(data, status: int = 200) -> requests.Response:
	return response(status, {"data": data})


def refusal(status: int, error_type: str, message: str = "Refused.") -> requests.Response:
	return response(status, {"errors": [{"type": error_type, "message": message}]})


class MailTestCase(IntegrationTestCase):
	"""Mailroom is faked at the HTTP boundary: `self.replies` answers by the method's last word,
	and `self.calls` keeps what Central put on the wire."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.addCleanup(frappe.set_user, "Administrator")
		self.addCleanup(frappe.db.rollback)
		# Setup commits so a Pending record outlives a failed call; tests roll back instead.
		self.enterContext(patch.object(frappe.db, "commit"))
		frappe.cache.delete_value(mail.MAIL_REGIONS_CACHE_KEY)
		self.addCleanup(frappe.cache.delete_value, mail.MAIL_REGIONS_CACHE_KEY)

		self.suffix = frappe.generate_hash(length=6)
		frappe.get_single("Mail Settings").update(
			{
				"mailroom_url": MAILROOM,
				"api_key": "client-key",
				"api_secret": "client-secret",
			}
		).save()
		self.owner = ensure_user("mail.owner@example.test")
		self.viewer = ensure_user("mail.viewer@example.test")
		self.developer = ensure_user("mail.developer@example.test")
		self.team = self.new_team("Mail", {self.viewer: "Viewer", self.developer: "Developer"})
		self.other_team = self.new_team("Other mail", {})

		self.calls = []
		self.replies = {
			"list_mail_regions": answer([{"code": "bom", "title": "Mumbai"}]),
			"create_tenant": answer({**PROFILE, "secret": "tenant-secret"}, 201),
			"ping": answer(PROFILE),
			"archive_tenant": answer({"tenant": TENANT_ID, "status": "Archived"}),
			"suspend_tenant": answer({"tenant": TENANT_ID, "status": "Suspended"}),
			"resume_tenant": answer({"tenant": TENANT_ID, "status": "Active"}),
			"list_domains": answer([{"domain": DOMAIN, "enabled": True, "is_verified": True}]),
			"create_account": answer({"email": EMAIL, "app_password": "minted-by-mailroom"}, 201),
		}
		self.enterContext(patch("central.integrations.mailroom.requests.request", side_effect=self.request))

	def request(self, verb: str, url: str, **options) -> requests.Response:
		method = url.split("mailroom.api.", 1)[1]
		payload = options.get("params") or options.get("json") or {}
		self.calls.append((verb, method, payload, options["headers"]["Authorization"]))
		return self.replies[method.rsplit(".", 1)[1]]

	def sent(self, method: str) -> list[tuple]:
		return [call for call in self.calls if call[1] == method]

	def new_team(self, label: str, members: dict[str, str]) -> str:
		rows = [{"user": self.owner, "role": "Owner", "status": "Active"}]
		rows += [{"user": user, "role": role, "status": "Active"} for user, role in members.items()]
		team = {
			"doctype": "Team",
			"team_name": f"{label} {self.suffix}",
			"owner_user": self.owner,
			"members": rows,
		}
		return frappe.get_doc(team).insert().name

	def enable(self, team: str | None = None) -> str:
		frappe.set_user(self.owner)
		return api.enable_mail("bom", team or self.team)["name"]

	def tenant(self, name: str):
		return frappe.get_doc("Team Mail Tenant", name)


class TestMailTenantLifecycle(MailTestCase):
	def test_enable_creates_the_tenant_once_and_keeps_its_secret_to_itself(self):
		name = self.enable()
		self.assertEqual(self.enable(), name)

		[(verb, _method, payload, authorization)] = self.sent("client.tenants.create_tenant")
		self.assertEqual((verb, authorization), ("POST", "token client-key:client-secret"))
		self.assertEqual(
			payload,
			{
				"reference": name,
				"title": f"Mail {self.suffix}",
				"contact_email": self.owner,
				"mail_region": "bom",
				"client_type": "Frappe Cloud",
			},
		)
		tenant = self.tenant(name)
		self.assertEqual((tenant.status, tenant.tenant_id), ("Active", TENANT_ID))
		self.assertEqual(tenant.get_password("tenant_secret"), "tenant-secret")

		self.enable(self.other_team)
		frappe.set_user(self.viewer)
		[listed] = api.get_mail(self.team)["tenants"]
		self.assertEqual((listed.name, listed.mail_hostname), (name, HOSTNAME))
		# The region is Mailroom's own: its code and the title Mailroom gave it.
		self.assertEqual((listed.mail_region, listed.mail_region_title), ("bom", "Mumbai"))
		self.assertNotIn("tenant_secret", listed)

	def test_a_setup_mailroom_did_not_answer_stays_pending_and_a_retry_finishes_it(self):
		self.replies["create_tenant"] = response(503)
		with self.assertRaisesRegex(MailroomUnavailable, "not available right now"):
			self.enable()

		[pending] = frappe.get_all("Team Mail Tenant", {"team": self.team}, ["name", "status", "last_error"])
		self.assertEqual(pending.status, "Pending")
		self.assertIn("503", pending.last_error)

		self.replies["create_tenant"] = answer({**PROFILE, "secret": "tenant-secret"}, 201)
		self.assertEqual(self.enable(), pending.name)

		# The same reference again, so Mailroom answers with the tenant it may already hold.
		references = [call[2]["reference"] for call in self.sent("client.tenants.create_tenant")]
		self.assertEqual(references, [pending.name, pending.name])
		tenant = self.tenant(pending.name)
		self.assertEqual((tenant.status, tenant.last_error), ("Active", None))

	def test_turning_off_a_pending_setup_closes_the_tenant_mailroom_may_hold(self):
		self.replies["create_tenant"] = response(503)
		cases = (
			# The answer was lost on the way back: Mailroom holds a tenant the record does not name.
			(self.team, answer(PROFILE), [{"tenant": TENANT_ID, "delete_data": True}]),
			(self.other_team, refusal(404, "DoesNotExistError"), []),
		)
		for team, reply, archived in cases:
			with self.subTest(team=team):
				self.assertRaises(MailroomUnavailable, self.enable, team)
				name = frappe.db.get_value("Team Mail Tenant", {"team": team})
				self.replies["get_tenant"] = reply
				self.calls.clear()

				api.disable_mail(name, team)

				self.assertEqual(
					[call[2] for call in self.sent("client.tenants.get_tenant")], [{"reference": name}]
				)
				self.assertEqual([call[2] for call in self.sent("client.tenants.archive_tenant")], archived)
				self.assertEqual(self.tenant(name).status, "Archived")

	def test_mail_is_refused_where_mailroom_does_not_serve_the_region(self):
		frappe.set_user(self.owner)
		with self.assertRaisesRegex(frappe.ValidationError, "not available in"):
			api.enable_mail("fra", self.team)
		frappe.set_user("Administrator")

		# Mailroom would put the tenant on its default cluster, in another region, without saying so.
		self.assertFalse(self.sent("client.tenants.create_tenant"))
		self.assertFalse(frappe.db.exists("Team Mail Tenant", {"team": self.team}))

	def test_mail_is_turned_off_only_once_its_domains_are_gone(self):
		name = self.enable()
		self.assertEqual(self.archive_check(), 1)

		self.replies["ping"] = answer({**PROFILE, "usage": {"domains": 2}})
		with self.assertRaisesRegex(frappe.ValidationError, "Delete the domains"):
			api.disable_mail(name, self.team)
		self.assertFalse(self.sent("client.tenants.archive_tenant"))

		self.replies["ping"] = answer(PROFILE)
		api.disable_mail(name, self.team)

		[(_verb, _method, payload, _authorization)] = self.sent("client.tenants.archive_tenant")
		self.assertEqual(payload, {"tenant": TENANT_ID, "delete_data": True})
		tenant = self.tenant(name)
		self.assertEqual((tenant.status, tenant.get_password("tenant_secret", False)), ("Archived", None))
		self.assertEqual(self.archive_check(), 0)
		# An archived reference is spent at Mailroom, so mail turned on again is a new tenant.
		self.assertNotEqual(self.enable(), name)

	def test_a_suspended_team_has_its_tenants_suspended_and_resumed(self):
		name = self.enable()
		frappe.set_user("Administrator")

		mail.set_team_suspended(self.team, True)
		self.assertEqual(self.tenant(name).status, "Suspended")
		with self.assertRaisesRegex(frappe.ValidationError, "suspended"):
			mail.get_client(self.team, name)

		mail.set_team_suspended(self.team, False)
		self.assertEqual(self.tenant(name).status, "Active")
		for method in ("client.tenants.suspend_tenant", "client.tenants.resume_tenant"):
			self.assertEqual([call[2] for call in self.sent(method)], [{"tenant": TENANT_ID}])

	def test_a_mail_operator_runs_the_actions_on_the_saved_tenant_only(self):
		name = self.enable()
		frappe.set_user("Administrator")
		operator = ensure_user("mail.operator@example.test")
		frappe.get_doc("User", operator).add_roles("Mail Operator")
		frappe.set_user(operator)

		self.assertIn(name, frappe.get_list("Team Mail Tenant", pluck="name"))
		self.assertFalse(frappe.has_permission("Team Mail Tenant", "write", name))

		# The browser sends the whole document with a button, so it can name another tenant or team.
		tenant = self.tenant(name)
		tenant.update({"tenant_id": "another-tenant", "team": self.other_team})
		tenant.suspend()

		[(_verb, _method, payload, _authorization)] = self.sent("client.tenants.suspend_tenant")
		self.assertEqual(payload, {"tenant": TENANT_ID})
		saved = self.tenant(name)
		self.assertEqual((saved.status, saved.tenant_id, saved.team), ("Suspended", TENANT_ID, self.team))
		for action in ("rotate_secret", "archive"):
			with self.subTest(action=action), self.assertRaises(frappe.PermissionError):
				getattr(self.tenant(name), action)()

	def test_only_mail_staff_run_the_actions(self):
		name = self.enable()

		for action in ("provision", "suspend", "resume"):
			with self.subTest(action=action), self.assertRaises(frappe.PermissionError):
				getattr(self.tenant(name), action)()

	def archive_check(self) -> int:
		return next(check["count"] for check in get_archive_checks(self.team) if check["key"] == "mail")


class TestMailApi(MailTestCase):
	def setUp(self):
		super().setUp()
		self.name = self.enable()
		self.calls.clear()

	def test_only_a_member_who_manages_mail_changes_it(self):
		changes = (
			lambda: api.enable_mail("bom", self.team),
			lambda: api.disable_mail(self.name, self.team),
			lambda: api.update_tenant(self.name, default_disk_quota_gb=5, team=self.team),
			lambda: api.check_domain(self.name, DOMAIN, self.team),
			lambda: api.create_domain(self.name, DOMAIN, self.team),
			lambda: api.verify_domain(self.name, DOMAIN, self.team),
			lambda: api.update_domain(self.name, DOMAIN, enabled=False, team=self.team),
			lambda: api.delete_domain(self.name, DOMAIN, self.team),
			lambda: api.create_account(self.name, EMAIL, team=self.team),
			lambda: api.update_account(self.name, EMAIL, enabled=False, team=self.team),
			lambda: api.add_alias(self.name, EMAIL, ALIAS, self.team),
			lambda: api.remove_alias(self.name, EMAIL, ALIAS, self.team),
			lambda: api.delete_account(self.name, EMAIL, self.team),
			lambda: api.create_credential(self.name, EMAIL, "app_password", "Phone", team=self.team),
			lambda: api.delete_credential(self.name, EMAIL, "api_key", "b", self.team),
		)
		# A Developer runs servers. A mailbox credential reads the mailbox, so it is not theirs to mint.
		for user in (self.viewer, self.developer):
			frappe.set_user(user)
			for index, change in enumerate(changes):
				with self.subTest(user=user, change=index), self.assertRaises(frappe.PermissionError):
					change()
			self.assertEqual(api.list_domains(self.name, self.team)[0]["domain"], DOMAIN)

		self.assertEqual({call[1] for call in self.calls}, {"mail.domains.list_domains"})

	def test_a_website_user_can_call_every_mail_route(self):
		self.assertEqual(frappe.db.get_value("User", self.owner, "user_type"), "Website User")
		routes = [value for value in vars(api).values() if callable(value) and value in frappe.whitelisted]
		self.assertTrue(routes)

		frappe.set_user(self.owner)
		for route in routes:
			with self.subTest(route=route.__name__):
				frappe.is_whitelisted(route)

	def test_another_teams_tenant_is_not_found_and_a_non_member_is_refused(self):
		theirs = self.enable(self.other_team)
		self.calls.clear()

		with self.assertRaises(frappe.DoesNotExistError):
			api.list_domains(theirs, self.team)
		with self.assertRaises(frappe.DoesNotExistError):
			api.create_credential(theirs, EMAIL, "api_key", "CI", team=self.team)

		frappe.set_user(self.viewer)
		with self.assertRaises(frappe.PermissionError):
			api.get_mail(self.other_team)
		self.assertFalse(self.calls)

	def test_each_route_calls_mailroom_as_the_tenant_with_the_verb_of_its_method(self):
		self.replies.update(
			{
				"update_domain": answer({"domain": DOMAIN}),
				"delete_api_key": response(204),
				"create_app_password": answer({"id": "c", "secret": "minted"}, 201),
				"list_accounts": answer({"items": [], "total": 0}),
				"update_account": answer({"email": EMAIL, "daily_send_limit": 250}),
				"add_alias": answer({"email": EMAIL, "aliases": [{"email": ALIAS}]}),
				"remove_alias": answer({"email": EMAIL, "aliases": []}),
				"update_tenant_profile": answer(PROFILE),
			}
		)
		cases = (
			(
				lambda: api.update_domain(self.name, DOMAIN, catch_all_address="", team=self.team),
				("PATCH", "mail.domains.update_domain", {"domain": DOMAIN, "catch_all_address": ""}),
			),
			(
				lambda: api.delete_credential(self.name, EMAIL, "api_key", "b", self.team),
				("DELETE", "mail.accounts.delete_api_key", {"email": EMAIL, "id": "b"}),
			),
			(
				lambda: api.create_credential(
					self.name,
					EMAIL,
					"app_password",
					" Phone ",
					allowed_ips=["203.0.113.0/24"],
					team=self.team,
				),
				(
					"POST",
					"mail.accounts.create_app_password",
					{"email": EMAIL, "description": "Phone", "allowed_ips": ["203.0.113.0/24"]},
				),
			),
			(
				lambda: api.list_accounts(self.name, search="jane", team=self.team),
				("GET", "mail.accounts.list_accounts", {"search": "jane", "start": 0, "limit": 50}),
			),
			(
				lambda: api.update_account(
					self.name, EMAIL, daily_send_limit=250, disable_receiving=False, team=self.team
				),
				(
					"PATCH",
					"mail.accounts.update_account",
					{"email": EMAIL, "daily_send_limit": 250, "disable_receiving": False},
				),
			),
			(
				lambda: api.add_alias(self.name, EMAIL, ALIAS, self.team),
				("POST", "mail.accounts.add_alias", {"email": EMAIL, "alias": ALIAS}),
			),
			(
				lambda: api.remove_alias(self.name, EMAIL, ALIAS, self.team),
				("DELETE", "mail.accounts.remove_alias", {"email": EMAIL, "alias": ALIAS}),
			),
			(
				lambda: api.update_tenant(self.name, 500, 5, self.team),
				(
					"PATCH",
					"tenant.update_tenant_profile",
					{"default_daily_send_limit": 500, "default_disk_quota_gb": 5},
				),
			),
		)
		for call, expected in cases:
			with self.subTest(method=expected[1]):
				call()
				self.assertEqual(self.calls[-1], (*expected, f"Tenant {TENANT_ID}:tenant-secret"))

	def test_a_credential_kind_that_mailroom_does_not_know_is_refused_before_any_call(self):
		for call in (
			lambda: api.create_credential(self.name, EMAIL, "account", "Phone", team=self.team),
			lambda: api.delete_credential(self.name, EMAIL, "account", "b", self.team),
		):
			with self.assertRaisesRegex(frappe.ValidationError, "app password or an API key"):
				call()

		self.assertFalse(self.calls)

	def test_a_connected_app_cannot_create_a_credential(self):
		with oauth_request(self.owner):
			for kind in ("app_password", "api_key"):
				with self.assertRaisesRegex(frappe.PermissionError, "connected app"):
					api.create_credential(self.name, EMAIL, kind, "Phone", team=self.team)

		self.assertFalse(self.calls)

	def test_an_account_is_created_without_a_password(self):
		account = api.create_account(self.name, EMAIL, display_name="Jane", team=self.team)

		[(_verb, _method, payload, _authorization)] = self.sent("mail.accounts.create_account")
		self.assertEqual(payload, {"email": EMAIL, "display_name": "Jane"})
		self.assertEqual(account, {"email": EMAIL})

	def test_a_customer_reads_mailrooms_refusal_and_never_its_failure(self):
		sentence = f"Domain {DOMAIN} is not verified. Publish its ownership record first."
		cases = (
			(refusal(422, "DomainNotVerifiedError", sentence), frappe.ValidationError, sentence),
			(refusal(409, "DuplicateEntryError", sentence), frappe.DuplicateEntryError, sentence),
			(refusal(404, "DoesNotExistError", sentence), frappe.DoesNotExistError, sentence),
			(
				refusal(401, "AuthenticationError", "Bad secret."),
				MailroomUnavailable,
				"not available right now",
			),
			(
				refusal(502, "ClusterFailedError", "Node c1 failed."),
				MailroomUnavailable,
				"not available right now",
			),
			(response(504), MailroomUnavailable, "not available right now"),
		)
		for reply, exception, message in cases:
			self.replies["create_domain"] = reply
			with self.subTest(status=reply.status_code), self.assertRaises(exception) as raised:
				api.create_domain(self.name, DOMAIN, self.team)
			self.assertIn(message, str(raised.exception))
