from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import frappe
import requests
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, now_datetime

from central.billing.tests.utils import complete_billing_profile, ensure_team
from central.integrations.crm import TIMEOUT, CRMClient, CRMRequestFailed
from central.patches.v0_0.remove_crm_lead_sync_custom_fields import execute as remove_custom_fields
from central.signups.crm_leads import (
	ERPNEXT_ONLY,
	LOOKBACK_DAYS,
	CRMLeadSync,
	retry_failed_crm_calls,
	sync_crm_leads,
)

TEAM = "team-crm-leads"
STAFF_TEAM = "team-crm-leads-staff"
STAGING_TEAM = "team-crm-leads-staging"
CENTRAL_USER = "api-v2@crm.test"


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
		self.client = CRMClient("https://crm.test/", "key", "secret")

	def test_create_lead_posts_the_data_and_returns_the_lead_name(self):
		with patch(
			"central.integrations.crm.requests.request",
			return_value=response(200, {"message": "CRM-LEAD-1"}),
		) as request:
			lead = self.client.create_lead({"email": "owner@example.test"})

		self.assertEqual(lead, "CRM-LEAD-1")
		self.assertEqual(request.call_args.args, ("POST", "https://crm.test/api/method/create_lead_from_fc"))
		self.assertEqual(request.call_args.kwargs["headers"], {"Authorization": "token key:secret"})
		self.assertEqual(
			request.call_args.kwargs["data"], {"data": json.dumps({"email": "owner@example.test"})}
		)
		self.assertEqual(request.call_args.kwargs["timeout"], TIMEOUT)

		# The CRM script answers "Error" when it fails to save the lead.
		for message in (None, False, {}, "Error"):
			with (
				self.subTest(message=message),
				patch(
					"central.integrations.crm.requests.request",
					return_value=response(200, {"message": message}),
				),
				self.assertRaises(CRMRequestFailed),
			):
				self.client.create_lead({"email": "owner@example.test"})

	def test_find_deal_looks_only_at_the_deals_of_the_lead(self):
		with patch(
			"central.integrations.crm.requests.request",
			return_value=response(200, {"data": [{"name": "CRM-DEAL-1"}]}),
		) as request:
			deal = self.client.find_deal("CRM-LEAD-1")

		self.assertEqual(deal, "CRM-DEAL-1")
		filters = json.loads(request.call_args.kwargs["params"]["filters"])
		self.assertEqual(filters, [["lead", "=", "CRM-LEAD-1"]])

	def test_the_lead_owner_and_the_api_user_come_from_crm(self):
		answers = [response(200, {"message": CENTRAL_USER}), response(200, {"data": {"owner": CENTRAL_USER}})]
		with patch("central.integrations.crm.requests.request", side_effect=answers) as request:
			self.assertEqual(self.client.get_user(), CENTRAL_USER)
			self.assertEqual(self.client.get_lead_owner("CRM-LEAD-1"), CENTRAL_USER)

		self.assertEqual(
			[call.args[1] for call in request.call_args_list],
			[
				"https://crm.test/api/method/frappe.auth.get_logged_user",
				"https://crm.test/api/resource/CRM Lead/CRM-LEAD-1",
			],
		)

		# A lead with no owner must not read as another user's lead.
		with (
			patch("central.integrations.crm.requests.request", return_value=response(200, {"data": {}})),
			self.assertRaises(CRMRequestFailed),
		):
			self.client.get_lead_owner("CRM-LEAD-1")

	def test_add_comment_posts_to_the_document_as_the_api_user(self):
		answers = [response(200, {"message": CENTRAL_USER}), response(200, {"message": {}})]
		with patch("central.integrations.crm.requests.request", side_effect=answers) as request:
			self.client.add_comment("CRM Deal", "CRM-DEAL-1", "Paid")

		self.assertEqual(
			request.call_args.args,
			("POST", "https://crm.test/api/method/frappe.desk.form.utils.add_comment"),
		)
		self.assertEqual(
			request.call_args.kwargs["json"],
			{
				"reference_doctype": "CRM Deal",
				"reference_name": "CRM-DEAL-1",
				"content": "Paid",
				"comment_email": CENTRAL_USER,
				"comment_by": CENTRAL_USER,
			},
		)

	def test_a_failed_request_raises_crm_request_failed(self):
		failures = {
			"server error": response(500, {"exc": "Traceback"}),
			"not json": response(200, "<html>maintenance</html>"),
			"timeout": requests.Timeout("read timed out"),
		}
		for case, failure in failures.items():
			with self.subTest(case), patch("central.integrations.crm.requests.request") as request:
				if isinstance(failure, Exception):
					request.side_effect = failure
				else:
					request.return_value = failure
				with self.assertRaises(CRMRequestFailed):
					self.client.update("CRM Lead", "CRM-LEAD-1", {"status": "Converted"})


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
		self.client.get_user.return_value = CENTRAL_USER
		self.client.get_lead_owner.return_value = CENTRAL_USER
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
			if call.args[0]["fc_account"] == site.name
		)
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
					(data["source"], data["app"], data["trial_end_date"]), ("FC", "Frappe Cloud", None)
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
		untitled_server = self.add_server(has_site=0)
		server_with_site = self.add_server(title="Bench", has_site=1)

		CRMLeadSync(self.client, ERPNEXT_ONLY).run()
		self.assertIsNone(frappe.db.get_value("Virtual Machine", server, "crm_lead"))

		self.sync.run()
		self.assertEqual(frappe.db.get_value("Virtual Machine", server, "crm_lead"), "CRM-LEAD-1")
		self.assertIsNone(frappe.db.get_value("Virtual Machine", server_with_site, "crm_lead"))
		accounts = {
			call.args[0]["fc_account"]: call.args[0] for call in self.client.create_lead.call_args_list
		}
		self.assertIn(untitled_server, accounts)
		data = accounts["Redis cache"]
		self.assertEqual(data["app"], "Frappe Cloud")

		# A switch to ERPNext Only stops new server leads, not the paid update of one already sent.
		self.add_subscription(server, now_datetime())
		self.client.find_deal.return_value = None
		CRMLeadSync(self.client, ERPNEXT_ONLY).run()
		self.assertEqual(frappe.db.get_value("Virtual Machine", server, "crm_paid_update"), "Lead Converted")
		self.client.update.assert_any_call(
			"CRM Lead", "CRM-LEAD-1", {"status": "Converted", "custom_plan": "Starter"}
		)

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

	def test_a_converted_site_marks_its_deal_won_or_else_its_lead_converted(self):
		cases = {"deal found": ("CRM-DEAL-1", "Won"), "no deal": (None, "Lead Converted")}
		for case, (deal, outcome) in cases.items():
			with self.subTest(case):
				site = self.add_site(
					trial_state="Converted", crm_lead="CRM-LEAD-1", conversion_plan="Starter"
				)
				self.client.reset_mock()
				self.client.find_deal.return_value = deal

				picked = {row.name: row for row in self.sync.get_paid_sites()}

				self.assertEqual(self.sync.update_paid(picked[site.name]), outcome)
				doctype, name, values = self.client.update.call_args.args
				self.assertEqual((doctype, name), ("CRM Deal", deal) if deal else ("CRM Lead", "CRM-LEAD-1"))
				self.assertEqual(values["status"], "Won" if deal else "Converted")
				self.assertEqual(values["custom_plan"], "Starter")

	def test_a_paid_site_only_comments_on_a_lead_that_central_did_not_create(self):
		self.client.get_lead_owner.return_value = "api@crm.test"
		cases = {"deal found": ("CRM Deal", "CRM-DEAL-V1"), "no deal": ("CRM Lead", "CRM-LEAD-V1")}
		for case, target in cases.items():
			with self.subTest(case):
				site = self.add_site(
					trial_state="Converted", crm_lead="CRM-LEAD-V1", conversion_plan="Starter"
				)
				self.client.reset_mock()
				self.client.find_deal.return_value = "CRM-DEAL-V1" if target[0] == "CRM Deal" else None

				picked = {row.name: row for row in self.sync.get_paid_sites()}

				self.assertEqual(self.sync.update_paid(picked[site.name]), "Comment Added")
				self.assertEqual(self.client.add_comment.call_args.args[:2], target)
				self.assertIn(site.name, self.client.add_comment.call_args.args[2])
				self.client.update.assert_not_called()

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
		self.client.create_lead.side_effect = CRMRequestFailed("POST /api/method/create_lead_from_fc: 500")

		self.sync.run()

		crm_lead, diagnostic = frappe.db.get_value("Site", site.name, ["crm_lead", "crm_diagnostic"])
		self.assertEqual(crm_lead, "Error")
		self.assertTrue(diagnostic.startswith("CRM Lead Creation from Central Error\n\n"))
		self.assertIn("POST /api/method/create_lead_from_fc: 500", diagnostic)
		# Error Log lives in the log database, so read it through its controller, not SQL.
		logs = frappe.get_all(
			"Error Log",
			filters={"reference_doctype": "Site", "reference_name": site.name},
			pluck="method",
		)
		self.assertEqual(logs, ["CRM Lead Creation from Central Error"])

	def test_the_sync_touches_no_site_without_credentials(self):
		site = self.add_site()
		with (
			self.change_settings("Central Settings", crm_lead_sync_enabled=1, crm_api_key=None),
			self.assertRaises(frappe.ValidationError),
		):
			sync_crm_leads()

		self.assertIsNone(frappe.db.get_value("Site", site.name, "crm_lead"))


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
