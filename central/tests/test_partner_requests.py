from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_months, get_first_day, getdate

from central.api.partners import (
	add_partner,
	answer_partner_request,
	end_partner_link,
	get_partner_requests,
	request_partner_change,
	set_partner_payer,
	set_partner_role,
	set_partner_spending_limit,
)
from central.tests.test_team_management import create_user
from central.tests.utils import central_limit


class TestPartnerRequests(IntegrationTestCase):
	"""A partner asks for Developer access or a budget. Only the customer answers."""

	def setUp(self):
		frappe.set_user("Administrator")
		self.enterContext(central_limit("enable_partners", 1))
		self.dispatch = patch("central.notification.engine.dispatch").start()
		self.addCleanup(patch.stopall)
		suffix = frappe.generate_hash(length=6)
		self.customer_owner = create_user(f"request.customer.{suffix}@example.test")
		self.partner_owner = create_user(f"request.partner.{suffix}@example.test")
		self.partner_developer = create_user(f"request.partner.dev.{suffix}@example.test")
		self.stranger = create_user(f"request.stranger.{suffix}@example.test")

		self.customer_team = self._create_team("Northwind", self.customer_owner)
		self.partner_team = self._create_team(
			"Tridots", self.partner_owner, {self.partner_developer: "Developer"}
		)
		team = frappe.get_doc("Team", self.partner_team)
		team.connect_partner_id = f"PARTNER-{suffix}"
		team.save()
		self.stranger_team = self._create_team("Stranger", self.stranger)

		frappe.set_user(self.customer_owner)
		self.link = add_partner(self.customer_team, team.partner_code)["name"]

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_the_customer_approves_developer_access(self):
		frappe.set_user(self.partner_owner)
		request = request_partner_change(self.link, "Developer Access", "We run the v15 upgrade.")
		self._assert_notified("partner_request_created", self.customer_team)
		with self.assertRaises(frappe.ValidationError):
			request_partner_change(self.link, "Developer Access", "Again")

		frappe.set_user(self.customer_owner)
		answer = answer_partner_request(request["name"], True)
		self.assertEqual(answer["status"], "Approved")
		self.assertEqual(frappe.db.get_value("Partner Link", self.link, "role"), "Developer")
		self._assert_notified("partner_request_answered", self.partner_team)

	def test_the_customer_approves_a_different_budget(self):
		frappe.set_user(self.partner_owner)
		request = request_partner_change(self.link, "Budget", "A staging server.", 25000)

		frappe.set_user(self.customer_owner)
		answer = answer_partner_request(request["name"], True, 15000)
		self.assertEqual((answer["amount"], answer["approved_amount"]), (25000, 15000))
		self.assertEqual(frappe.db.get_value("Partner Link", self.link, "partner_budget"), 15000)

	def test_only_the_partner_asks_and_only_the_customer_answers(self):
		for user in (self.stranger, self.customer_owner, self.partner_developer):
			frappe.set_user(user)
			with self.assertRaises(frappe.PermissionError):
				request_partner_change(self.link, "Budget", "More servers.", 5000)

		frappe.set_user(self.partner_owner)
		request = request_partner_change(self.link, "Budget", "More servers.", 5000)
		with self.assertRaises(frappe.PermissionError):
			answer_partner_request(request["name"], True)

		frappe.set_user(self.customer_owner)
		self.assertEqual(answer_partner_request(request["name"], False)["status"], "Declined")
		self.assertEqual(frappe.db.get_value("Partner Link", self.link, "partner_budget"), 0)

	def test_a_partner_that_pays_does_not_ask_for_a_budget(self):
		frappe.set_user(self.partner_owner)
		request = request_partner_change(self.link, "Budget", "More servers.", 5000)
		frappe.set_user(self.customer_owner)
		set_partner_payer(self.link, "Partner Requested")
		frappe.set_user(self.partner_owner)
		set_partner_payer(self.link, "Partner")
		self.assertEqual(frappe.db.get_value("Partner Link Request", request["name"], "status"), "Withdrawn")

		# Also before the partner starts to pay on the 1st, so no request stays open after it.
		next_month = get_first_day(add_months(getdate(), 1))
		frappe.db.set_value("Partner Link", self.link, "partner_pays_from", next_month)
		with self.assertRaisesRegex(frappe.ValidationError, "set the spending limit yourself"):
			request_partner_change(self.link, "Budget", "More servers.", 5000)

	def test_a_change_the_customer_makes_itself_withdraws_the_request(self):
		frappe.set_user(self.partner_owner)
		access = request_partner_change(self.link, "Developer Access", "We run the upgrade.")["name"]
		budget = request_partner_change(self.link, "Budget", "More servers.", 5000)["name"]

		frappe.set_user(self.customer_owner)
		set_partner_role(self.link, "Developer")
		set_partner_spending_limit(self.link, 3000, "Customer")
		for request in (access, budget):
			self.assertEqual(frappe.db.get_value("Partner Link Request", request, "status"), "Withdrawn")

	def test_ending_the_link_withdraws_its_requests(self):
		frappe.set_user(self.partner_owner)
		request = request_partner_change(self.link, "Developer Access", "We run the upgrade.")
		end_partner_link(self.link, "Project finished")

		self.assertEqual(frappe.db.get_value("Partner Link Request", request["name"], "status"), "Withdrawn")

	def test_only_the_two_teams_see_the_requests(self):
		frappe.set_user(self.partner_owner)
		request_partner_change(self.link, "Developer Access", "We run the upgrade.")

		for user, count in ((self.customer_owner, 1), (self.partner_developer, 1), (self.stranger, 0)):
			frappe.set_user(user)
			self.assertEqual(len(get_partner_requests(self.link)), count)

	def test_a_request_cannot_change_after_it_is_sent(self):
		frappe.set_user(self.partner_owner)
		request = request_partner_change(self.link, "Developer Access", "We run the upgrade.")["name"]

		frappe.client.set_value("Partner Link Request", request, "customer_team", self.stranger_team)
		self.assertEqual(
			frappe.db.get_value("Partner Link Request", request, "customer_team"), self.customer_team
		)
		for field, value in (
			("requested_by", self.stranger),
			("requested_on", "2026-01-01 00:00:00"),
			("request_type", "Budget"),
			("amount", 99999),
			("reason", "Other"),
		):
			with self.assertRaises(frappe.PermissionError):
				frappe.client.set_value("Partner Link Request", request, field, value)

	def _assert_notified(self, event_type: str, team: str) -> None:
		self.assertIn((team, event_type), [call.args[:2] for call in self.dispatch.call_args_list])

	def _create_team(self, team_name: str, owner: str, members: dict[str, str] | None = None) -> str:
		frappe.set_user("Administrator")
		rows = [{"user": owner, "role": "Owner", "status": "Active"}]
		rows += [{"user": user, "role": role, "status": "Active"} for user, role in (members or {}).items()]
		return (
			frappe.get_doc({"doctype": "Team", "team_name": team_name, "owner_user": owner, "members": rows})
			.insert()
			.name
		)
