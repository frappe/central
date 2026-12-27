# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""A transfer waits for Support when a team or its requester changes during the objection window."""

from unittest.mock import patch

import frappe

from central.billing.api.dashboard import credit_transfers as api
from central.billing.payments import settlement
from central.billing.revenue import credits
from central.billing.tests.test_credit_transfer import (
	DESTINATION,
	SOURCE,
	CreditTransferTestCase,
	make_overdue_invoice,
)
from central.billing.tests.utils import complete_billing_profile, ensure_team, make_user
from central.errors import BillingActionRequired


class TestChangedDuringTheWindow(CreditTransferTestCase):
	def assert_held(self, change, reason):
		name = self.request()
		change()
		transfer = self.close_window(name)
		self.assertEqual(transfer.status, "On Hold")
		self.assertIn(reason, transfer.error)
		self.assertFalse(transfer.objection)
		self.assertEqual(credits.get_balance(DESTINATION, "INR")["balance"], 0)
		return transfer

	def test_a_suspended_sender_holds_the_transfer_until_it_is_active(self):
		reason = f"{SOURCE} is not active"
		transfer = self.assert_held(
			lambda: frappe.db.set_value("Team", SOURCE, "status", "Suspended"), reason
		)
		with self.assertRaisesRegex(frappe.ValidationError, reason):
			transfer.approve()

		frappe.db.set_value("Team", SOURCE, "status", "Active")
		transfer.approve()
		self.assertEqual((transfer.status, transfer.error), ("Completed", None))
		self.assertEqual(credits.get_balance(DESTINATION, "INR")["balance"], 400)

	def test_an_archived_receiver_holds_the_transfer_and_a_reject_returns_it(self):
		transfer = self.assert_held(
			lambda: frappe.db.set_value("Team", DESTINATION, "status", "Archived"),
			f"{DESTINATION} is not active",
		)
		transfer.reject()
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 1000)

	def test_a_debt_holds_the_transfer_until_it_is_paid(self):
		transfer = self.assert_held(lambda: make_overdue_invoice(SOURCE), "is behind on payment")
		with self.assertRaisesRegex(frappe.ValidationError, "is behind on payment"):
			transfer.approve()

		frappe.set_user(self.other_owner)
		[received] = api.list_credit_transfers(DESTINATION)["transfers"]
		self.assertNotIn("behind on payment", frappe.as_json(received))

		frappe.set_user("Administrator")
		frappe.db.set_value("Invoice", {"team": SOURCE}, "status", "Paid")
		transfer.approve()
		self.assertEqual((transfer.status, transfer.error), ("Completed", None))

	def test_a_team_suspended_while_support_reviews_is_not_paid_out(self):
		with patch.dict(
			"central.billing.doctype.credit_transfer.credit_transfer.APPROVAL_LIMITS", {"INR": 100}
		):
			transfer = self.close_window(self.request())
			team = frappe.get_doc("Team", SOURCE)
			team.status = "Suspended"
			team.save()
			with self.assertRaisesRegex(frappe.ValidationError, "is not active"):
				transfer.approve()


class TestRequesterLostAccess(CreditTransferTestCase):
	def setUp(self):
		super().setUp()
		self.member = make_user("transfer-member@example.com")
		frappe.set_user("Administrator")
		self.source_team = frappe.get_doc("Team", SOURCE)
		self.source_team.append("members", {"user": self.member, "role": "Billing", "status": "Active"})
		self.source_team.save()
		frappe.set_user(self.member)

	def remove_requester(self):
		frappe.set_user(self.owner)
		self.source_team.reload()
		self.source_team.remove_member(self.member)

	def assert_held_until_support_approves(self, transfer):
		self.assertEqual(transfer.status, "On Hold")
		self.assertIn(frappe.utils.get_user_display_id(self.member), transfer.error)
		self.assertEqual(credits.get_balance(DESTINATION, "INR")["balance"], 0)
		transfer.approve()
		self.assertEqual((transfer.status, transfer.error), ("Completed", None))
		self.assertEqual(credits.get_balance(DESTINATION, "INR")["balance"], 400)

	def test_a_requester_still_in_the_team_changes_nothing(self):
		self.assertEqual(self.close_window(self.request()).status, "Completed")

	def test_a_removed_requester_holds_the_transfer(self):
		name = self.request()
		self.remove_requester()
		self.assert_held_until_support_approves(self.close_window(name))

	def test_a_requester_who_can_only_read_billing_holds_the_transfer(self):
		name = self.request()
		frappe.set_user("Administrator")
		self.source_team.reload()
		next(row for row in self.source_team.members if row.user == self.member).role = "Viewer"
		self.source_team.save()
		self.assert_held_until_support_approves(self.close_window(name))

	def test_a_requester_removed_after_an_objection_needs_a_second_approval(self):
		name = self.request()
		api.object_to_credit_transfer(name, "Please check this")
		self.remove_requester()
		frappe.set_user("Administrator")
		transfer = frappe.get_doc("Credit Transfer", name)
		transfer.approve()
		self.assert_held_until_support_approves(transfer)

	def test_a_requester_removed_while_support_reviews_needs_a_second_approval(self):
		with patch.dict(
			"central.billing.doctype.credit_transfer.credit_transfer.APPROVAL_LIMITS", {"INR": 100}
		):
			name = self.request()
			self.assertEqual(self.close_window(name).status, "Awaiting Approval")
			self.remove_requester()
			frappe.set_user("Administrator")
			transfer = frappe.get_doc("Credit Transfer", name)
			transfer.approve()
			self.assert_held_until_support_approves(transfer)
