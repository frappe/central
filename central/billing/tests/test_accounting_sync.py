# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The sync modes, and an operator sending one record to the accounting system by hand."""

import json
from unittest.mock import Mock, patch

import frappe

from central.billing.api.admin import accounting
from central.billing.ingester import advance, connection, customer, erpnext_sync, push
from central.billing.revenue import credits, gst_status
from central.billing.tests.accounting_fake import (
	FakeAccountingSystem,
	billing_team,
	configure_accounting,
	requires_accounting_system,
	sync_mode,
)
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase

TEAM = "team-acct-push"
GSTIN = "27AABCT1111T1Z5"


@requires_accounting_system
class AccountingPushTestCase(IntegrationTestCase):
	def setUp(self):
		configure_accounting()
		self.remote = FakeAccountingSystem()
		self.enterContext(self.remote.patches())
		# The customer module holds its own names for the transport.
		self.enterContext(patch("central.billing.ingester.customer.post", self.remote.post))
		self.put = self.enterContext(patch("central.billing.ingester.customer.put"))
		billing_team(TEAM, gstin=GSTIN)

	def _without_customer(self):
		frappe.db.set_value(
			"Billing Profile", TEAM, {"profile_id": None, "address_id": None, "contact_id": None}
		)

	def _top_up(self, payment_id="pi_push_1") -> str:
		return credits.purchase(TEAM, 11800, "INR", gateway_payment_id=payment_id, gateway="Stripe")[
			"ledger_entry"
		]

	def _invoice(self, paid_at=None, month=8) -> str:
		return (
			frappe.get_doc(
				{
					"doctype": "Invoice",
					"team": TEAM,
					"invoice_type": "Billable",
					"status": "Paid",
					"period_start": f"2026-{month:02d}-01",
					"period_end": str(frappe.utils.get_last_day(f"2026-{month:02d}-01")),
					"currency": "INR",
					"subtotal": 1000,
					"output_tax_amount": 180,
					"total": 1180,
					"credit_applied": 1000,
					"advance_applied": 1000,
					"advance_tax_applied": 180,
					"paid_at": paid_at or frappe.utils.now_datetime(),
					"items": [
						{"plan": "Business VM", "subscription_resource": "vm-1", "rate": 1000, "amount": 1000}
					],
				}
			)
			.insert(ignore_permissions=True)
			.name
		)


class TestManualMode(AccountingPushTestCase):
	def test_nothing_is_sent_without_an_operator_but_lookups_run(self):
		self.enterContext(sync_mode("Manual"))
		self._without_customer()
		with patch("frappe.enqueue") as enqueue:
			customer.enqueue_for(TEAM)
			advance.enqueue_sync("any")
			erpnext_sync.enqueue_invoice_sync("any")
			self.assertFalse(customer.awaiting_records(TEAM))  # so issuing is not held
			self.assertEqual(erpnext_sync.retry_failed_syncs(), [])
		enqueue.assert_not_called()
		self.assertTrue(gst_status.lookups_enabled())


class TestPush(AccountingPushTestCase):
	def setUp(self):
		super().setUp()
		self.enterContext(sync_mode("Manual"))
		# A push commits after each step, which ends its locks. A test never commits.
		for path in ("push", "erpnext_sync", "locks"):
			self.enterContext(
				patch(f"central.billing.ingester.{path}.hold_until_transaction_ends", return_value=True)
			)

	def test_an_invoice_is_sent_after_its_customer_and_advances(self):
		self._without_customer()
		entry = self._top_up()
		invoice = self._invoice()

		push.push("Invoice", invoice)

		self.assertEqual(
			[doctype for doctype, _name, _payload in self.remote.posted],
			["Customer", "Address", "Contact", "Payment Entry", "Sales Invoice"],
		)
		self.assertTrue(frappe.db.get_value("Credit Ledger Entry", entry, "advance_id"))
		self.assertEqual(frappe.db.get_value("Invoice", invoice, "erpnext_sync_status"), "Synced")

	def test_a_push_stops_at_the_first_failure_and_keeps_what_was_made(self):
		self._without_customer()
		self._top_up()
		invoice = self._invoice()
		self.remote.fail_on.add("Payment Entry")

		outcome = push.push("Invoice", invoice)

		self.assertTrue(outcome["failed"].startswith("Advance for"))
		self.assertIn("Payment Entry refused", outcome["error"])
		self.assertNotIn("Sales Invoice", [doctype for doctype, _name, _payload in self.remote.posted])
		self.assertTrue(frappe.db.get_value("Billing Profile", TEAM, "contact_id"))

	def test_a_team_send_sends_every_pending_record_in_order_within_its_step_cap(self):
		self._without_customer()
		entries = [self._top_up("pi_push_1"), self._top_up("pi_push_2")]
		invoices = [self._invoice(month=8), self._invoice(month=9)]
		pending = push.get_pending(TEAM)
		self.assertFalse(pending["customer"]["is_sent"])
		self.assertEqual([row.name for row in pending["top_ups"]], entries)
		self.assertEqual([row.name for row in pending["invoices"]], invoices)
		self.enterContext(patch.object(push, "PENDING_STEPS", 5))

		def posted():
			return [doctype for doctype, _name, _payload in self.remote.posted]

		first = push.push("Billing Profile", TEAM, push.PENDING)

		self.assertEqual(len(first["sent"]), 5)  # four customer steps and the first advance
		self.assertEqual(posted(), ["Customer", "Address", "Contact", "Payment Entry"])

		second = push.push("Billing Profile", TEAM, push.PENDING)

		self.assertIsNone(second["failed"])
		self.assertEqual(
			posted(),
			[
				"Customer",
				"Address",
				"Contact",
				"Payment Entry",
				"Payment Entry",
				"Sales Invoice",
				"Sales Invoice",
			],
		)
		pending = push.get_pending(TEAM)
		self.assertTrue(pending["customer"]["is_sent"])
		self.assertEqual((pending["top_ups"], pending["invoices"]), ([], []))

	def _refunded(self, invoice: str, sales_invoice: str) -> None:
		"""Cancel a sent invoice with a completed wallet refund, so it owes a credit note."""
		frappe.db.set_value("Invoice", invoice, {"status": "Cancelled", "erpnext_invoice": sales_invoice})
		self.remote.records[("Sales Invoice", sales_invoice)] = {}
		frappe.get_doc(
			{
				"doctype": "Refund",
				"invoice": invoice,
				"team": TEAM,
				"destination": "Wallet",
				"status": "Completed",
			}
		).insert(ignore_permissions=True)

	def test_a_refund_without_its_credit_note_is_pending(self):
		invoice = self._invoice()
		self._refunded(invoice, "SINV-1")

		self.assertEqual(push.get_pending(TEAM)["refunds"], [invoice])

	def test_a_failed_refund_step_stops_a_team_send_with_its_error(self):
		invoices = [self._invoice(month=8), self._invoice(month=9)]
		for number, invoice in enumerate(invoices, 1):
			self._refunded(invoice, f"SINV-{number}")
		self.remote.fail_on.add("Sales Invoice")
		# The failed step's rollback is to a savepoint, so its lock stays held, as in a real push.
		held = set()

		def hold(key):
			is_free = key not in held
			held.add(key)
			return is_free

		self.enterContext(patch("central.billing.ingester.locks.hold_until_transaction_ends", hold))

		outcome = push.push("Billing Profile", TEAM, push.PENDING)

		self.assertEqual(outcome["failed"], f"Refund step 1 for {invoices[0]}")
		self.assertEqual(outcome["error"], "Sales Invoice refused")
		self.assertEqual(self.remote.posted, [])

	def test_a_preview_sends_and_records_nothing(self):
		self._without_customer()
		invoice = self._invoice()
		self._top_up()

		with patch("central.billing.ingester.erpnext_sync._advances", return_value=[]):
			sent = push.preview("Invoice", invoice)

		self.assertEqual(sent["Sales Invoice"]["customer"], push.NEW_CUSTOMER)
		self.assertEqual(self.remote.posted, [])
		self.assertFalse(frappe.db.get_value("Invoice", invoice, "gst_state_recorded"))

	def test_only_an_operator_may_push(self):
		frappe.set_user("Guest")
		self.addCleanup(frappe.set_user, "Administrator")
		with self.assertRaises(frappe.PermissionError):
			accounting.send_to_accounting("Invoice", self._invoice())
		with self.assertRaises(frappe.PermissionError):
			accounting.get_accounting_status(TEAM)
		self.assertEqual(self.remote.posted, [])


class TestRefusal(IntegrationTestCase):
	def test_a_refusal_shows_only_what_the_accounting_system_said(self):
		said = {
			"message": "Could not find Company: <strong>Test Co</strong>",
			"indicator": "red",
			"__frappe_exc_id": "abc",
		}
		refused = Mock(
			response=Mock(json=Mock(return_value={"_server_messages": json.dumps([json.dumps(said)])}))
		)

		self.assertEqual(connection.error_text(refused), "Could not find Company: Test Co")

	def test_a_refusal_body_that_is_not_an_object_is_shown_as_it_is(self):
		refused = Mock(response=Mock(json=Mock(return_value=["Not permitted"])))

		self.assertEqual(connection.error_text(refused), "['Not permitted']")


class TestNeverSent(AccountingPushTestCase):
	def test_automatic_mode_sends_paid_invoices_no_sync_tried(self):
		now = frappe.utils.now_datetime()
		old = self._invoice(paid_at=frappe.utils.add_to_date(now, hours=-2))
		just_paid = self._invoice(paid_at=now, month=9)  # its own job is queued

		never_sent = erpnext_sync._never_sent(now)

		self.assertIn(old, never_sent)
		self.assertNotIn(just_paid, never_sent)
