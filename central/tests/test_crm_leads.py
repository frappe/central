from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, now_datetime
from frappe.utils.password import get_decrypted_password, set_encrypted_password

from central.billing.tests.utils import complete_billing_profile, ensure_team
from central.integrations.crm import CRMClient, CRMRequestFailed, CRMUnavailable
from central.patches.v0_0.remove_crm_api_key import execute as remove_crm_api_key
from central.patches.v0_0.remove_crm_lead_sync_custom_fields import execute as remove_custom_fields
from central.signups.crm_leads import (
	ERPNEXT_ONLY,
	FAILURES_BEFORE_STOP,
	LOOKBACK_DAYS,
	CRMLeadSync,
	get_monthly_amounts,
	record_outcomes,
	retry_failed_crm_calls,
	sync_crm_leads,
)

TEAM = "team-crm-leads"
STAFF_TEAM = "team-crm-leads-staff"
STAGING_TEAM = "team-crm-leads-staging"
# The arguments of `leads.create_from_cloud` in the Bridge app, which refuses a missing or an extra one.
SIGNUP_KEYS = {
	"site",
	"source",
	"app",
	"first_name",
	"last_name",
	"email",
	"phone",
	"country",
	"state",
	"organization",
	"job_title",
	"industry",
	"employees",
	"trial_end_date",
	"agreed_to_partner_consent",
	"is_setup_complete",
}


def make_owner(email: str, first_name: str, last_name: str | None = None) -> str:
	if not frappe.db.exists("User", {"email": email}):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": first_name,
				"last_name": last_name,
				"phone": "+91 99999 00000",
				"send_welcome_email": 0,
			}
		).insert(ignore_permissions=True)

	return frappe.db.get_value("User", {"email": email})


def response(status: int, body: dict | str) -> requests.Response:
	result = requests.Response()
	result.status_code = status
	result._content = (body if isinstance(body, str) else json.dumps(body)).encode()
	return result


class TestCRMClient(IntegrationTestCase):
	def setUp(self):
		self.enterContext(patch("central.integrations.crm.mint_bridge_token", return_value="signed"))
		self.post = self.enterContext(patch("central.integrations.crm.requests.post"))
		self.client = CRMClient("https://crm.test/")

	def test_a_call_sends_a_signed_body_to_bridge_and_returns_the_answer(self):
		self.post.return_value = response(200, {"message": "CRM-LEAD-1"})

		self.assertEqual(self.client.create_lead({"site": "asha.example.test"}), "CRM-LEAD-1")

		self.assertEqual(self.post.call_args.args, ("https://crm.test/api/method/bridge.api.receive",))
		sent = self.post.call_args.kwargs
		self.assertEqual(sent["headers"]["X-Bridge-Token"], "signed")
		self.assertFalse(sent["allow_redirects"])
		self.assertEqual(
			json.loads(sent["data"]),
			{"action": "leads.create_from_cloud", "arguments": {"signup": {"site": "asha.example.test"}}},
		)

	def test_only_a_crm_that_is_down_is_unavailable(self):
		cases = {
			"timeout": (requests.Timeout("read timed out"), True),
			"down": (response(503, {}), True),
			"save conflict": (response(409, {}), True),
			"refused": (response(403, {}), False),
			"error": (response(500, {}), False),
			"redirect": (response(301, ""), False),
			"not from Bridge": (response(200, "<html>"), False),
			"no lead": (response(200, {"message": None}), False),
		}
		for case, (answer, is_unavailable) in cases.items():
			with self.subTest(case):
				self.post.side_effect = [answer]
				with self.assertRaises(CRMRequestFailed) as failure:
					self.client.create_lead({})
				self.assertEqual(isinstance(failure.exception, CRMUnavailable), is_unavailable)


class TestCRMLeadSync(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_team(TEAM, owner=make_owner("crm-leads-owner@example.test", "Asha Rao Patil"))
		ensure_team(STAFF_TEAM, owner=make_owner("crm-leads-staff@frappe.io", "Staff"))
		ensure_team(STAGING_TEAM, owner=make_owner("crm-leads-staging@example.test", "Staging"))
		frappe.db.set_value("Team", STAGING_TEAM, "is_staging_trial", 1)
		complete_billing_profile(TEAM, currency="INR")

	def setUp(self):
		# The sync commits each site's outcome; the test keeps it inside the rollback.
		self.enterContext(patch("central.signups.crm_leads.frappe.db.commit"))
		# Rows stay until the class ends, and an old Subscription makes the team an existing customer.
		frappe.db.delete("Subscription", {"team": TEAM})
		self.client = MagicMock(spec=CRMClient)
		self.client.create_lead.return_value = "CRM-LEAD-1"
		self.sync = CRMLeadSync(self.client, "All Products")

	def add_site(self, team: str = TEAM, **fields) -> frappe._dict:
		name = f"crm-{frappe.generate_hash(length=8)}.example.test"
		values = {
			"product": "erpnext",
			"trial_state": "Active",
			"trial_ends_on": getdate("2027-01-05"),
			"server": f"server-{name}",
			"creation": now_datetime(),
			**fields,
		}
		frappe.get_doc(
			{"doctype": "Site", "name": name, "site_name": name, "team": team, **values}
		).db_insert()
		return frappe._dict({"name": name, "team": team, "crm_lead": None, "conversion_plan": None, **values})

	def add_direct_site(self, server_created_on=None, **fields) -> frappe._dict:
		"""A site with no product and no trial, on a server created at `server_created_on`."""
		site = self.add_site(product=None, trial_state=None, trial_ends_on=None, **fields)
		self.add_server(site.server, has_site=1, creation=server_created_on or now_datetime())
		return site

	def add_server(self, name: str | None = None, **fields) -> str:
		name = name or f"server-crm-{frappe.generate_hash(length=8)}"
		values = {"team": TEAM, "region": "crm-leads-region", "creation": now_datetime(), **fields}
		frappe.get_doc(
			{"doctype": "Virtual Machine", "name": name, "resource_id": name, **values}
		).db_insert()
		return name

	def add_subscription(self, server: str, created_on, enabled: int = 1) -> None:
		frappe.get_doc(
			{
				"doctype": "Subscription",
				"team": TEAM,
				"server_id": server,
				"enabled": enabled,
				"plan": "Starter",
				"creation": created_on,
			}
		).db_insert()

	def test_a_new_product_site_is_sent_as_a_lead_and_records_it(self):
		site = self.add_site()
		self.client.create_lead.return_value = "CRM-LEAD-1"

		self.sync.run()

		self.assertEqual(frappe.db.get_value("Site", site.name, "crm_lead"), "CRM-LEAD-1")
		data = next(
			call.args[0]
			for call in self.client.create_lead.call_args_list
			if call.args[0]["site"] == site.name
		)
		self.assertEqual(data.keys(), SIGNUP_KEYS)
		self.assertIs(data["agreed_to_partner_consent"], False)
		self.assertEqual((data["first_name"], data["last_name"]), ("Asha", "Rao Patil"))
		self.assertEqual((data["source"], data["app"]), ("SaaS", "ERPNext"))
		self.assertEqual(data["country"], "India")
		self.assertEqual(data["trial_end_date"], "2027-01-05")

	def test_only_new_sites_within_the_window_are_picked(self):
		picked = self.add_site()
		not_picked = {
			"already sent": self.add_site(crm_lead="CRM-LEAD-OLD"),
			"older than the lookback": self.add_site(),
		}
		frappe.db.set_value(
			"Site",
			not_picked["older than the lookback"].name,
			"creation",
			add_days(now_datetime(), -LOOKBACK_DAYS - 1),
		)
		hrms = self.add_site(product="hrms")
		direct = self.add_direct_site()

		names = {site.name for site in self.sync.get_sites_without_lead()}
		self.assertIn(picked.name, names)
		self.assertIn(hrms.name, names)
		self.assertIn(direct.name, names)
		for case, site in not_picked.items():
			with self.subTest(case):
				self.assertNotIn(site.name, names)

		erpnext_only = {site.name for site in CRMLeadSync(self.client, ERPNEXT_ONLY).get_sites_without_lead()}
		self.assertIn(picked.name, erpnext_only)
		self.assertNotIn(hrms.name, erpnext_only)
		self.assertNotIn(direct.name, erpnext_only)

	def test_a_direct_site_is_a_lead_unless_its_team_paid_before_its_server(self):
		server_created_on = add_days(now_datetime(), -1)
		cases = {
			"team never paid": (None, True),
			# A second server of a new team gets its Subscription after this server was created.
			"team paid after this server": (add_days(now_datetime(), -0.5), True),
			"team paid before this server": (add_days(now_datetime(), -30), False),
		}
		for case, (paid_on, is_lead) in cases.items():
			with self.subTest(case):
				frappe.db.delete("Subscription", {"team": TEAM})
				if paid_on:
					self.add_subscription("crm-leads-other-server", paid_on, enabled=0)
				site = self.add_direct_site(server_created_on)
				self.client.reset_mock()
				self.client.create_lead.return_value = "CRM-LEAD-1"

				picked = {row.name: row for row in self.sync.get_sites_without_lead()}

				self.assertEqual(
					self.sync.create_lead(picked[site.name]), "CRM-LEAD-1" if is_lead else "Skipped"
				)
				if not is_lead:
					self.client.create_lead.assert_not_called()
					continue

				data = self.client.create_lead.call_args.args[0]
				self.assertEqual(
					(data["source"], data["app"], data["trial_end_date"]), ("FC", "Frappe Cloud", "")
				)

	def test_a_server_whose_creation_failed_does_not_make_its_team_a_customer(self):
		for status, outcome in (("Failed", "CRM-LEAD-1"), ("Succeeded", "Skipped")):
			with self.subTest(status):
				frappe.db.delete("Subscription", {"team": TEAM})
				first_server = self.add_server(has_site=1, creation=add_days(now_datetime(), -2))
				self.add_subscription(first_server, add_days(now_datetime(), -2), enabled=0)
				frappe.get_doc(
					{
						"doctype": "Resource Action",
						"name": f"action-{first_server}",
						"action": "create",
						"status": status,
						"team": TEAM,
						"server": first_server,
					}
				).db_insert()
				server = self.add_server(has_site=0)

				picked = {row.name: row for row in self.sync.get_servers_without_lead()}

				self.assertEqual(self.sync.create_lead(picked[server]), outcome)

	def test_a_server_with_no_site_is_sent_as_a_lead_then_marked_paid(self):
		server = self.add_server(title="Redis cache", has_site=0)
		same_title = self.add_server(title="Redis cache", has_site=0)
		server_with_site = self.add_server(title="Bench", has_site=1)

		CRMLeadSync(self.client, ERPNEXT_ONLY).run()
		self.assertIsNone(frappe.db.get_value("Virtual Machine", server, "crm_lead"))

		self.sync.run()
		self.assertEqual(frappe.db.get_value("Virtual Machine", server, "crm_lead"), "CRM-LEAD-1")
		self.assertIsNone(frappe.db.get_value("Virtual Machine", server_with_site, "crm_lead"))
		signups = {call.args[0]["site"]: call.args[0] for call in self.client.create_lead.call_args_list}
		# CRM takes a repeated site for the same signup, so two servers must not share a title.
		self.assertLessEqual({server, same_title}, signups.keys())
		self.assertEqual(signups[server]["app"], "Frappe Cloud")

		# A switch to ERPNext Only stops new server leads, not the paid update of one already sent.
		self.add_subscription(server, now_datetime())
		self.client.mark_paid.return_value = None
		CRMLeadSync(self.client, ERPNEXT_ONLY).run()
		self.assertEqual(frappe.db.get_value("Virtual Machine", server, "crm_paid_update"), "Lead Converted")
		self.assertIn(server, {call.args[0]["site"] for call in self.client.mark_paid.call_args_list})

	def test_a_site_that_is_not_a_new_lead_is_skipped(self):
		cases = {
			"team already pays": self.add_site(trial_state="Converted", trial_ends_on=None),
			"staff email": self.add_site(team=STAFF_TEAM),
			"staging team": self.add_site(team=STAGING_TEAM),
		}
		picked = {site.name: site for site in self.sync.get_sites_without_lead()}
		for case, site in cases.items():
			with self.subTest(case):
				self.assertEqual(self.sync.create_lead(picked[site.name]), "Skipped")

		self.client.create_lead.assert_not_called()

	def test_only_a_converted_site_sent_as_a_lead_is_marked_paid(self):
		picked = self.add_site(trial_state="Converted", crm_lead="CRM-LEAD-1")
		# Regression: an empty CRM Lead passed `not in`, so a site never sent to CRM was marked Error.
		not_picked = {
			"never sent": self.add_site(trial_state="Converted"),
			"skipped": self.add_site(trial_state="Converted", crm_lead="Skipped"),
			"lead failed": self.add_site(trial_state="Converted", crm_lead="Error"),
			"trial still active": self.add_site(crm_lead="CRM-LEAD-2"),
			"direct site with no enabled subscription": self.add_direct_site(crm_lead="CRM-LEAD-3"),
		}
		direct = self.add_direct_site(crm_lead="CRM-LEAD-4")
		self.add_subscription(direct.server, now_datetime())
		self.add_subscription(
			not_picked["direct site with no enabled subscription"].server, now_datetime(), enabled=0
		)

		names = {site.name for site in self.sync.get_paid_sites()}
		self.assertIn(picked.name, names)
		self.assertIn(direct.name, names)
		for case, site in not_picked.items():
			with self.subTest(case):
				self.assertNotIn(site.name, names)

	def test_a_paid_site_wins_its_deal_or_else_converts_its_lead(self):
		for deal, outcome in (("CRM-DEAL-1", "Won"), (None, "Lead Converted")):
			with self.subTest(outcome):
				site = self.add_site(
					trial_state="Converted", crm_lead="CRM-LEAD-1", conversion_plan="Starter"
				)
				self.client.mark_paid.return_value = deal

				picked = {row.name: row for row in self.sync.get_paid_sites()}

				self.assertEqual(self.sync.update_paid(picked[site.name]), outcome)
				self.assertEqual(
					self.client.mark_paid.call_args.args[0],
					{
						"lead": "CRM-LEAD-1",
						"site": site.name,
						"team": TEAM,
						"team_owner": "crm-leads-owner@example.test",
						"plan": "Starter",
						"monthly_amount": 0.0,
					},
				)

	def test_the_monthly_amount_is_the_usd_price_of_the_enabled_subscriptions(self):
		segments = [
			frappe._dict(team=TEAM, locked_rate=2000.0, currency="INR"),
			frappe._dict(team=TEAM, locked_rate=25.0, currency="USD"),
		]
		with (
			patch("central.signups.crm_leads.active_segments", return_value=segments) as active_segments,
			self.change_settings("Billing Settings", reporting_usd_to_inr=80),
		):
			self.assertEqual(get_monthly_amounts({TEAM}), {TEAM: 50.0})

		self.assertEqual(active_segments.call_args.args[0], {"team": ["in", [TEAM]], "enabled": 1})

	def test_a_paid_record_sends_the_plan_title(self):
		plan = frappe.generate_hash(length=10)
		frappe.get_doc({"doctype": "Plan", "name": plan, "title": "Early Bird"}).db_insert()
		site = self.add_site(trial_state="Converted", crm_lead="CRM-LEAD-1", conversion_plan=plan)

		plans = {row.name: row.plan for row in self.sync.get_paid_sites()}

		self.assertEqual(plans[site.name], "Early Bird")

	def test_the_daily_retry_clears_only_an_error_that_the_sync_can_send_again(self):
		failed_lead = self.add_site(crm_lead="Error", crm_diagnostic="Traceback")
		failed_paid = self.add_site(crm_lead="CRM-LEAD-1", crm_paid_update="Error", trial_state="Converted")
		failed_server = self.add_server(has_site=0, crm_lead="Error")
		kept = {
			"skipped": (self.add_site(crm_lead="Skipped"), "crm_lead", "Skipped"),
			"paid with no lead": (self.add_site(crm_paid_update="Error"), "crm_paid_update", "Error"),
			"older than the lookback": (
				self.add_site(crm_lead="Error", creation=add_days(now_datetime(), -LOOKBACK_DAYS - 1)),
				"crm_lead",
				"Error",
			),
		}

		with self.change_settings("Central Settings", crm_lead_sync_enabled=0):
			retry_failed_crm_calls()
		self.assertEqual(frappe.db.get_value("Site", failed_lead.name, "crm_lead"), "Error")

		with self.change_settings("Central Settings", crm_lead_sync_enabled=1):
			retry_failed_crm_calls()

		self.assertIn(failed_lead.name, {site.name for site in self.sync.get_sites_without_lead()})
		self.assertIsNone(frappe.db.get_value("Site", failed_lead.name, "crm_diagnostic"))
		self.assertIn(failed_paid.name, {site.name for site in self.sync.get_paid_sites()})
		self.assertIn(failed_server, {server.name for server in self.sync.get_servers_without_lead()})
		for case, (site, field, value) in kept.items():
			with self.subTest(case):
				self.assertEqual(frappe.db.get_value("Site", site.name, field), value)

	def test_a_crm_failure_records_error_and_logs_it_on_the_site(self):
		site = self.add_site()
		self.client.create_lead.side_effect = CRMRequestFailed("CRM answered with status 500.")

		self.sync.run()

		crm_lead, diagnostic = frappe.db.get_value("Site", site.name, ["crm_lead", "crm_diagnostic"])
		self.assertEqual(crm_lead, "Error")
		self.assertTrue(diagnostic.startswith("CRM Lead Creation from Central Error\n\n"))
		self.assertIn("CRM answered with status 500.", diagnostic)
		# Error Log lives in the log database, so read it through its controller, not SQL.
		logs = frappe.get_all(
			"Error Log",
			filters={"reference_doctype": "Site", "reference_name": site.name},
			pluck="method",
		)
		self.assertEqual(logs, ["CRM Lead Creation from Central Error"])

	def test_the_run_stops_when_crm_is_down_and_marks_no_site(self):
		sites = [self.add_site() for _site in range(FAILURES_BEFORE_STOP + 1)]
		self.client.create_lead.side_effect = CRMUnavailable("CRM did not answer.")

		with self.assertRaises(CRMUnavailable):
			self.sync.run()

		self.assertEqual(self.client.create_lead.call_count, FAILURES_BEFORE_STOP)
		self.client.mark_paid.assert_not_called()
		for site in sites:
			self.assertIsNone(frappe.db.get_value("Site", site.name, "crm_lead"))

	def test_lost_calls_that_are_not_in_a_row_do_not_stop_the_run(self):
		sites = [self.add_site(creation=add_days(now_datetime(), -index)) for index in (5, 4, 3, 2, 1)]
		down = CRMUnavailable("503")
		rows = [site for site in self.sync.get_sites_without_lead() if site.name in {s.name for s in sites}]
		self.client.create_lead.side_effect = [down, down, "CRM-LEAD-1", down, down]

		record_outcomes("Site", rows, self.sync.create_lead, "crm_lead", "Test")

		self.assertEqual(
			[frappe.db.get_value("Site", site.name, "crm_lead") for site in sites],
			[None, None, "CRM-LEAD-1", None, None],
		)

	def test_the_sync_touches_no_site_without_a_url(self):
		site = self.add_site()
		with (
			self.change_settings("Central Settings", crm_lead_sync_enabled=1, crm_url=None),
			self.assertRaises(frappe.ValidationError),
		):
			sync_crm_leads()

		self.assertIsNone(frappe.db.get_value("Site", site.name, "crm_lead"))


class TestRemoveCRMAPIKey(IntegrationTestCase):
	def test_the_patch_deletes_the_key_and_the_secret(self):
		settings = "Central Settings"
		frappe.db.delete("Singles", {"doctype": settings, "field": "crm_api_key"})
		frappe.qb.into("Singles").columns("doctype", "field", "value").insert(
			settings, "crm_api_key", "old-key"
		).run()
		set_encrypted_password(settings, settings, "old-secret", "crm_api_secret")
		set_encrypted_password(settings, settings, "kept", "another_secret")

		remove_crm_api_key()

		self.assertFalse(frappe.db.exists("Singles", {"doctype": settings, "field": "crm_api_key"}))
		secrets = [
			get_decrypted_password(settings, settings, field, raise_exception=False)
			for field in ("crm_api_secret", "another_secret")
		]
		self.assertEqual(secrets, [None, "kept"])


class TestRemoveCRMLeadSyncCustomFields(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		ensure_team(TEAM, owner=make_owner("crm-leads-owner@example.test", "Asha Rao Patil"))

	def test_the_patch_removes_the_custom_field_and_keeps_its_values(self):
		site = "crm-patch.example.test"
		frappe.get_doc(
			{"doctype": "Site", "name": site, "site_name": site, "team": TEAM, "server": "server-crm-patch"}
		).db_insert()
		frappe.get_doc(
			{
				"doctype": "Custom Field",
				"name": "Site-crm_lead",
				"dt": "Site",
				"fieldname": "crm_lead",
				"fieldtype": "Data",
				"insert_after": "product",
			}
		).db_insert()
		frappe.db.set_value("Site", site, "crm_lead", "CRM-LEAD-1", update_modified=False)

		remove_custom_fields()
		frappe.clear_cache(doctype="Site")

		self.assertFalse(frappe.db.exists("Custom Field", "Site-crm_lead"))
		self.assertEqual([f.fieldname for f in frappe.get_meta("Site").fields].count("crm_lead"), 1)
		self.assertEqual(frappe.db.get_value("Site", site, "crm_lead"), "CRM-LEAD-1")
