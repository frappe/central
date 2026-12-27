# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Paid credit moves between teams after an objection window, with approval above a limit."""

from unittest.mock import patch

import frappe

from central import resource_actions
from central.billing.api.dashboard import credit_transfers as api
from central.billing.catalog.subscriptions import create_subscription
from central.billing.doctype.credit_transfer.credit_transfer import process_due_transfers
from central.billing.ingester import credit_transfer as journal
from central.billing.payments import settlement
from central.billing.revenue import credits
from central.billing.tests.accounting_fake import (
	FakeAccountingSystem,
	billing_team,
	configure_accounting,
	requires_accounting_system,
	sync_mode,
)
from central.billing.tests.test_credits import run_workers
from central.billing.tests.utils import (
	BillingTestCase,
	complete_billing_profile,
	ensure_atlas_instance,
	ensure_team,
	make_plan,
	make_user,
	set_team_tier,
)
from central.errors import BillingActionRequired

SOURCE, DESTINATION, DOLLAR_TEAM = "team-transfer-from", "team-transfer-to", "team-transfer-usd"
EURO_TEAM = "team-transfer-eur"
REGION = "ap-south-1"


def make_overdue_invoice(team):
	return frappe.get_doc(
		{
			"doctype": "Invoice",
			"team": team,
			"status": "Overdue",
			"invoice_type": "Billable",
			"period_start": "2099-01-01",
			"period_end": "2099-01-31",
			"currency": "INR",
			"subtotal": 600,
			"total": 600,
			"expected_collection": 600,
			"due_date": "2099-02-06",
		}
	).insert(ignore_permissions=True)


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
		self.enterContext(
			patch.object(
				credits, "top_up_gst_rate", side_effect=lambda team: 0 if team == DOLLAR_TEAM else 0.18
			)
		)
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

	def test_a_missing_team_and_an_unsupported_currency_read_the_same(self):
		ensure_team(EURO_TEAM, owner=self.owner)
		complete_billing_profile(EURO_TEAM, "EUR")
		errors = []
		for to_team in (EURO_TEAM, "team-that-does-not-exist"):
			with self.assertRaises(frappe.ValidationError) as caught:
				self.request(to_team=to_team)
			errors.append(str(caught.exception).replace(to_team, "<team>"))
		self.assertEqual(errors[0], errors[1])

	def test_the_amount_is_reserved_and_kept_in_whole_paise(self):
		transfer = frappe.get_doc("Credit Transfer", self.request(amount=400.005))
		reserved = frappe.db.get_value(
			"Credit Ledger Entry", {"reference_name": transfer.name, "entry_type": "Debit"}, "amount"
		)
		self.assertEqual(transfer.amount, reserved)
		self.assertEqual(transfer.amount, frappe.utils.flt(transfer.amount, 2))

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

	def test_only_the_sender_reads_the_reason_in_the_list(self):
		self.request()
		[sent] = api.list_credit_transfers(SOURCE)["transfers"]
		frappe.set_user(self.other_owner)
		[received] = api.list_credit_transfers(DESTINATION)["transfers"]
		self.assertEqual(sent.reason, "Settle the April invoice")
		self.assertIsNone(received.reason)

	def test_a_team_behind_on_payment_cannot_send(self):
		make_overdue_invoice(SOURCE)
		with self.assertRaises(BillingActionRequired) as refused:
			self.request()
		self.assertEqual(refused.exception.envelope["code"], "PAYMENT_OVERDUE")
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 1000)

	def test_a_team_behind_on_payment_can_still_receive(self):
		make_overdue_invoice(DESTINATION)
		self.assertEqual(self.close_window(self.request()).status, "Completed")

	def test_an_archived_team_cannot_receive(self):
		frappe.db.set_value("Team", DESTINATION, "status", "Archived")
		with self.assertRaisesRegex(frappe.ValidationError, "can't receive this transfer"):
			self.request()
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 1000)

	def test_a_member_without_billing_manage_cannot_request(self):
		frappe.set_user(self.other_owner)
		with self.assertRaises(frappe.PermissionError):
			self.request()


class CreditBehindServersTestCase(CreditTransferTestCase):
	"""The source holds 1,000 of paid credit with its GST, and no payment method."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		ensure_atlas_instance(REGION)
		set_team_tier(SOURCE, level="t0", max_spend=100000)
		frappe.db.delete("Credit Ledger Entry", {"team": SOURCE, "reference_type": "Promotion"})
		entry = frappe.db.get_value("Credit Ledger Entry", {"team": SOURCE}, "name")
		frappe.db.set_value("Credit Wallet", {"team": SOURCE}, {"balance": 1000, "last_entry": entry})
		frappe.set_user(self.owner)

	def run_server(self, rate):
		"""Open billing for a server that the region reports as running."""
		return self.accept_server(rate).enable()

	def accept_server(self, rate):
		"""Open billing for a server that the region accepted and has not started."""
		plan = make_plan(f"bundle-transfer-{rate}", rates=[{"cluster": "", "currency": "INR", "rate": rate}])
		return create_subscription(SOURCE, REGION, plan=plan, resource_id=f"res-transfer-{rate}")

	def request_server(self, rate, **values):
		return frappe.get_doc(
			{
				"doctype": "Resource Action",
				"action": "create",
				"team": SOURCE,
				"region": REGION,
				"title": "web",
				"resource_type": "Server",
				"request_key": frappe.generate_hash(length=12),
				"reserved_monthly_rate": rate,
				**values,
			}
		).insert(ignore_permissions=True)


class TestCreditBehindServers(CreditBehindServersTestCase):
	def test_credit_that_running_servers_need_stays(self):
		self.run_server(900)

		shown = api.list_credit_transfers(SOURCE)
		self.assertEqual((shown["transferable"], shown["needed_by_servers"]), (100, 900))
		with self.assertRaises(frappe.ValidationError) as refused:
			self.request(amount=100.01)
		self.assertIn("no active payment method", str(refused.exception))

		self.request(amount=100)
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 0)
		self.assertEqual(settlement.credit_funded_headroom(SOURCE), 0)
		self.assertEqual(credits.advance_gst_balance(SOURCE, "INR"), 162)

	def test_a_requested_server_counts_until_it_runs(self):
		creation = self.request_server(900)
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 100)

		subscription = self.accept_server(900)
		creation.db_set("server", subscription.server_id)
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 100)
		self.assertEqual(resource_actions.reserved_rate(SOURCE), 900)

		subscription.enable()
		creation.db_set("status", "Succeeded")
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 100)

	def test_promotional_credit_backs_servers_too(self):
		credits.grant_promotional_credits(SOURCE, 590, "INR")  # 500 before GST
		self.run_server(900)

		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 600)

	def test_a_team_with_a_payment_method_sends_all_its_paid_credit(self):
		self.run_server(900)

		with patch.object(resource_actions, "has_active_payment_method", return_value=True):
			self.assertEqual(api.list_credit_transfers(SOURCE)["needed_by_servers"], 0)
			self.request(amount=1000)

	def test_a_rejected_transfer_backs_servers_again(self):
		self.run_server(900)
		name = self.request(amount=100)
		frappe.set_user("Administrator")
		frappe.get_doc("Credit Transfer", name).reject()

		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 100)


class TestConcurrentCreditUse(CreditBehindServersTestCase):
	"""A request that waited for another one must not use credit the first one took."""

	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		frappe.db.commit()  # the other request is on its own connection
		self.addCleanup(self.purge_committed)

	def purge_committed(self):
		frappe.db.rollback()
		for doctype in ("Resource Action", "Credit Ledger Entry", "Credit Wallet"):
			frappe.db.delete(doctype, {"team": SOURCE})
		frappe.db.commit()

	def commit_elsewhere(self, function):
		"""Commit another request after this transaction took its view of the data."""
		frappe.db.count("Credit Ledger Entry", {"team": SOURCE})
		self.assertEqual(run_workers(1, lambda _index: function()), {0: "ok"})

	def reserve(self, amount, name):
		credits.reserve_transfer(SOURCE, amount, "INR", name)

	def assert_refused(self, function):
		"""MariaDB with snapshot isolation refuses the lock itself. Without it, the check refuses."""
		with self.assertRaises((credits.InsufficientCredits, frappe.QueryDeadlockError)):
			function()

	def test_a_create_does_not_count_credit_a_transfer_took(self):
		self.commit_elsewhere(lambda: self.reserve(900, "first"))

		try:
			self.assertFalse(settlement.wallet_funds(SOURCE, 900))
		except frappe.QueryDeadlockError:
			pass

	def test_a_transfer_counts_a_server_requested_before_it(self):
		self.commit_elsewhere(lambda: self.request_server(900))

		self.assert_refused(lambda: self.reserve(1000, "second"))

	def test_a_create_and_a_transfer_at_once_do_not_both_pass(self):
		def create():
			frappe.db.get_value("Team", SOURCE, "name", for_update=True)
			resource_actions.require_payment_method_or_credit(
				SOURCE, 900 + resource_actions.reserved_rate(SOURCE)
			)
			self.request_server(900)

		requests = [create, lambda: self.reserve(900, "race")]
		results = run_workers(2, lambda index: requests[index]())

		self.assertEqual(list(results.values()).count("ok"), 1, results)

	def test_a_second_transfer_does_not_send_credit_the_first_took(self):
		self.commit_elsewhere(lambda: self.request_server(500) and self.reserve(400, "first"))

		self.assert_refused(lambda: self.reserve(200, "second"))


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

	def test_a_second_approval_from_a_stale_copy_moves_nothing(self):
		with patch.dict(
			"central.billing.doctype.credit_transfer.credit_transfer.APPROVAL_LIMITS", {"INR": 100}
		):
			first = self.close_window(self.request())
			stale = frappe.get_doc("Credit Transfer", first.name)
			first.approve()
			frappe.db.savepoint("stale_approval")
			with self.assertRaises(frappe.TimestampMismatchError):
				stale.approve()
			frappe.db.rollback(save_point="stale_approval")
		self.assertEqual(credits.get_balance(DESTINATION, "INR")["balance"], 400)

	def test_a_rejected_transfer_gives_back_the_credit_and_its_gst(self):
		name = self.request(amount=1000)
		frappe.set_user("Administrator")
		frappe.get_doc("Credit Transfer", name).reject()
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 1000)
		self.assertEqual(credits.advance_gst_balance(SOURCE, "INR"), 180)
		self.assertEqual(credits.get_balance(DESTINATION, "INR")["balance"], 0)


RATE = "central.billing.doctype.credit_transfer.credit_transfer.month_rate"


class TestOtherCurrency(CreditTransferTestCase):
	def request_in_dollars(self, rate=0.012):
		with patch(RATE, return_value=frappe._dict(rate=rate)):
			return self.request(amount=500, to_team=DOLLAR_TEAM)

	def test_a_team_without_gst_gets_the_converted_credit_and_gst_as_credit(self):
		name = self.request_in_dollars()
		with patch(RATE, return_value=frappe._dict(rate=0.02)):
			transfer = self.close_window(name)
		self.assertEqual(transfer.status, "Awaiting Approval")
		transfer.approve()
		self.assertEqual((transfer.exchange_rate, transfer.received_amount), (0.012, 7.08))
		self.assertEqual(credits.get_balance(DOLLAR_TEAM, "USD")["balance"], 7.08)
		self.assertEqual(credits.advance_gst_balance(DOLLAR_TEAM, "USD"), 0)
		self.assertEqual(credits.get_balance(SOURCE, "INR")["balance"], 1000)

	def test_no_rate_refuses_without_naming_a_currency(self):
		with (
			patch(RATE, side_effect=frappe.ValidationError("no USD rate")),
			self.assertRaises(frappe.ValidationError) as caught,
		):
			self.request(amount=500, to_team=DOLLAR_TEAM)
		self.assertNotIn("USD", str(caught.exception))
		self.assertEqual(credits.transferable_credit(SOURCE, "INR"), 1000)

	def test_only_the_receiver_sees_the_converted_amount(self):
		self.request_in_dollars()
		[sent] = api.list_credit_transfers(SOURCE)["transfers"]
		[received] = api.list_credit_transfers(DOLLAR_TEAM)["transfers"]
		self.assertEqual((sent.amount, sent.currency), (500, "INR"))
		self.assertNotIn("to_currency", sent)
		self.assertEqual((received.amount, received.currency), (7.08, "USD"))

	def test_the_journal_rows_are_equal_in_the_company_currency(self):
		transfer = frappe.get_doc("Credit Transfer", self.request_in_dollars())
		with patch.object(journal, "advance_account", side_effect=lambda currency: currency):
			for company_currency in ("INR", "USD"):
				sent, got = journal.journal_accounts(transfer, "A", "B", company_currency)
				self.assertEqual(
					frappe.utils.flt(sent["debit_in_account_currency"] * sent.get("exchange_rate", 1), 2),
					frappe.utils.flt(got["credit_in_account_currency"] * got.get("exchange_rate", 1), 2),
				)
			with self.assertRaises(frappe.ValidationError):
				journal.journal_accounts(transfer, "A", "B", "EUR")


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
