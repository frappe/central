# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Paid credit moves between teams after an objection window, with approval above a limit."""

from unittest.mock import patch

import frappe

from central.billing.api.dashboard import credit_transfers as api
from central.billing.doctype.credit_transfer.credit_transfer import process_due_transfers
from central.billing.ingester import credit_transfer as journal
from central.billing.revenue import credits
from central.billing.tests.accounting_fake import (
	FakeAccountingSystem,
	billing_team,
	configure_accounting,
	requires_accounting_system,
	sync_mode,
)
from central.billing.tests.utils import BillingTestCase, complete_billing_profile, ensure_team, make_user

SOURCE, DESTINATION, DOLLAR_TEAM = "team-transfer-from", "team-transfer-to", "team-transfer-usd"


class CreditTransferTestCase(BillingTestCase):
	def setUp(self):
		self.owner = make_user("transfer-owner@example.com")
		self.other_owner = make_user("transfer-other@example.com")
		ensure_team(SOURCE, owner=self.owner)
		ensure_team(DESTINATION, owner=self.other_owner)
		ensure_team(DOLLAR_TEAM, owner=self.owner)
		complete_billing_profile(SOURCE, "INR")
		complete_billing_profile(DESTINATION, "INR")
		complete_billing_profile(DOLLAR_TEAM, "USD")
		self.enterContext(patch("central.billing.ingester.advance.enqueue_sync"))
		self.enterContext(patch.object(journal, "enqueue_journal"))
		with patch.object(credits, "top_up_gst_rate", return_value=0.18):
			credits.purchase(SOURCE, 1180, "INR", gateway_payment_id="pi_transfer", gateway="Stripe")
		credits.grant_promotional_credits(SOURCE, 500, "INR")
		frappe.set_user(self.owner)
		self.addCleanup(frappe.set_user, "Administrator")

	def request(self, amount=400, to_team=DESTINATION):
		return api.request_credit_transfer(SOURCE, to_team, amount, "Settle the April invoice")["name"]

	def close_window(self, name):
		frappe.db.set_value("Credit Transfer", name, "creation", frappe.utils.add_to_date(None, days=-4))
		frappe.set_user("Administrator")
		process_due_transfers()
		return frappe.get_doc("Credit Transfer", name)


class TestRequest(CreditTransferTestCase):
	def test_only_paid_credit_can_move(self):
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 1000)
		with self.assertRaises(frappe.ValidationError):
			self.request(amount=1200)

	def test_teams_must_differ_and_share_a_currency(self):
		with self.assertRaises(frappe.ValidationError):
			self.request(to_team=SOURCE)

	def test_a_missing_team_and_another_currency_read_the_same(self):
		errors = []
		for to_team in (DOLLAR_TEAM, "team-that-does-not-exist"):
			with self.assertRaises(frappe.ValidationError) as caught:
				self.request(to_team=to_team)
			errors.append(str(caught.exception).replace(to_team, "<team>"))
		self.assertEqual(errors[0], errors[1])

	def test_a_request_reserves_the_credit_and_its_gst(self):
		self.request(amount=1000)
		self.assertEqual(credits.get_balance(SOURCE, "INR")["balance"], 500)
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 0)
		self.assertEqual(credits.advance_gst_balance(SOURCE, "INR"), 0)
		with self.assertRaises(credits.InsufficientCredits):
			credits.apply_credit(SOURCE, 600, "INR")

	def test_promotional_credit_never_becomes_transferable(self):
		credits.grant_promotional_credits(SOURCE, 300, "INR", expires_on=frappe.utils.add_days(None, 30))
		self.request(amount=1000)
		with self.assertRaises(frappe.ValidationError):
			self.request(amount=1)

	def test_the_receiving_team_never_sees_the_reason_or_learns_names(self):
		with patch("central.billing.platform.notifications.notify") as notify:
			self.request()
		context = {call.args[0]: call.kwargs["context"] for call in notify.call_args_list}
		self.assertNotIn("request_reason", context[DESTINATION])
		self.assertEqual(context[SOURCE]["to_team"], DESTINATION)

	def test_a_member_without_billing_manage_cannot_request(self):
		frappe.set_user(self.other_owner)
		with self.assertRaises(frappe.PermissionError):
			self.request()


class TestObjection(CreditTransferTestCase):
	def test_the_receiving_team_can_hold_a_transfer(self):
		name = self.request()
		frappe.set_user(self.other_owner)
		api.object_to_credit_transfer(name, "We do not know this team")
		self.assertEqual(self.close_window(name).status, "On Hold")
		self.assertEqual(credits.get_balance(DESTINATION, "INR")["balance"], 0)

	def test_a_stranger_cannot_object(self):
		name = self.request()
		frappe.set_user(make_user("transfer-stranger@example.com"))
		with self.assertRaises(frappe.PermissionError):
			api.object_to_credit_transfer(name, "No reason")


class TestRun(CreditTransferTestCase):
	def test_a_small_transfer_moves_credit_and_its_gst_after_the_window(self):
		transfer = self.close_window(self.request(amount=500))
		self.assertEqual(transfer.status, "Completed")
		self.assertEqual(credits.get_balance(SOURCE, "INR")["balance"], 1000)
		self.assertEqual(credits.get_balance(DESTINATION, "INR")["balance"], 500)
		self.assertEqual(credits.advance_gst_balance(SOURCE, "INR"), 90)
		self.assertEqual(credits.advance_gst_balance(DESTINATION, "INR"), 90)
		journal.enqueue_journal.assert_called_once_with(transfer.name)

	def test_a_large_transfer_waits_for_approval(self):
		with patch.dict(
			"central.billing.doctype.credit_transfer.credit_transfer.APPROVAL_LIMITS", {"INR": 100}
		):
			transfer = self.close_window(self.request())
			self.assertEqual(transfer.status, "Awaiting Approval")
			transfer.approve()
		self.assertEqual(transfer.status, "Completed")

	def test_transfers_in_one_day_add_up_to_the_approval_limit(self):
		with patch.dict(
			"central.billing.doctype.credit_transfer.credit_transfer.APPROVAL_LIMITS", {"INR": 500}
		):
			first, second = self.request(), self.request()
			self.assertEqual(self.close_window(first).status, "Completed")
			self.assertEqual(self.close_window(second).status, "Awaiting Approval")

	def test_a_rejected_transfer_gives_back_the_credit_and_its_gst(self):
		name = self.request(amount=1000)
		frappe.set_user("Administrator")
		frappe.get_doc("Credit Transfer", name).reject()
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 1000)
		self.assertEqual(credits.advance_gst_balance(SOURCE, "INR"), 180)
		self.assertEqual(credits.get_balance(DESTINATION, "INR")["balance"], 0)


@requires_accounting_system
class TestJournal(CreditTransferTestCase):
	def test_the_journal_moves_the_advance_between_customers_once(self):
		conf = sync_mode()
		conf.start()
		self.addCleanup(conf.stop)
		configure_accounting()
		remote = FakeAccountingSystem()
		self.enterContext(remote.patches())
		frappe.set_user("Administrator")
		billing_team(SOURCE)
		billing_team(DESTINATION)
		frappe.set_user(self.owner)
		transfer = self.close_window(self.request(amount=500))

		self.assertTrue(
			journal.sync_journal(transfer.name),
			frappe.db.get_value("Credit Transfer", transfer.name, "error"),
		)
		journal.sync_journal(transfer.name)
		[entry] = remote.posts("Journal Entry")
		debit, credit = entry["accounts"]
		self.assertEqual(
			(debit["debit_in_account_currency"], credit["credit_in_account_currency"]), (590, 590)
		)
		self.assertNotEqual(debit["party"], credit["party"])
		self.assertFalse(journal.pending_transfer_credit(DESTINATION))
