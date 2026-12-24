# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Settlement fallback: primary -> backup payment methods (issue #28)."""

import json
from contextlib import contextmanager, suppress
from unittest.mock import MagicMock, patch

import frappe

from central.billing.gateways.base import GatewayError, PaymentResult
from central.billing.gateways.stripe_adapter import StripeAdapter
from central.billing.payments import charges, collection, payments
from central.billing.tests.test_stripe_adapter import make_stripe_gateway
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase
from central.billing.tests.utils import ensure_team, make_plan, read_event_payment, stripe_intent

TEAM = "team-fallback"
PLAN = "bundle-fallback-test"
GATEWAY = "Stripe"


def _result(success, txn_id):
	return PaymentResult(
		success=success,
		status="Captured" if success else "Failed",
		gateway_transaction_id=txn_id if success else None,
		failure_code=None if success else "card_declined",
		failure_reason=None if success else "declined",
	)


@contextmanager
def stub_charges(results):
	"""Patch the adapter so each successive charge() returns the next scripted
	(success, txn_id) result."""
	adapter = MagicMock()
	adapter.prepare_charge.return_value = None  # Stripe-like: no order to store
	adapter.charge.side_effect = [_result(s, t) for s, t in results]
	adapter.verify_payment.side_effect = lambda payment_id: read_event_payment(StripeAdapter, payment_id)
	with patch("central.billing.gateways.registry.get_adapter", return_value=adapter):
		yield adapter


class FallbackTestBase(IntegrationTestCase):
	def setUp(self):
		ensure_team(TEAM)
		make_plan(PLAN)
		make_stripe_gateway()
		self._purge()
		self.primary = self._card("Visa ····0001", "pm_primary", priority=0)
		self.backup = self._card("Visa ····0002", "pm_backup", priority=1)

	def tearDown(self):
		self._purge()

	def _purge(self):
		for dt in ("Payment Attempt", "Invoice"):
			frappe.db.delete(dt, {"team": TEAM})
		frappe.db.delete("Payment Method", {"team": TEAM})
		for we in frappe.get_all("Webhook Event", pluck="name"):
			frappe.db.delete("Webhook Event", {"name": we})
		frappe.db.commit()

	def _card(self, label, gw_id, priority, reauth=0):
		return (
			frappe.get_doc(
				{
					"doctype": "Payment Method",
					"team": TEAM,
					"gateway": GATEWAY,
					"method_type": "Card",
					"status": "Active",
					"display_label": label,
					"gateway_method_id": gw_id,
					"gateway_customer_id": "cus_1",
					"priority": priority,
					"is_default": 1 if priority == 0 else 0,
					"reauth_required": reauth,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _open_invoice(self, total=1000):
		return (
			frappe.get_doc(
				{
					"doctype": "Invoice",
					"team": TEAM,
					"status": "Outstanding",
					"due_date": "2026-12-31",
					"payment_date": "2026-07-01",
					"period_start": "2026-06-01",
					"period_end": "2026-06-30",
					"currency": "INR",
					"subtotal": total,
					"total": total,
					"credit_applied": 0,
					"expected_collection": total,
					"amount_paid": 0,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _failure_event(self, txn_id):
		payload = {
			"id": f"evt_{txn_id}",
			"type": "payment_intent.payment_failed",
			"data": {"object": stripe_intent(txn_id, "payment_intent.payment_failed")},
		}
		return (
			frappe.get_doc(
				{
					"doctype": "Webhook Event",
					"gateway": GATEWAY,
					"gateway_event_id": f"evt_{txn_id}",
					"event_type": "payment_intent.payment_failed",
					"raw_payload": json.dumps(payload),
					"status": "Received",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _attempts(self):
		return frappe.get_all(
			"Payment Attempt",
			filters={"team": TEAM},
			fields=["name", "payment_method", "status", "gateway_transaction_id"],
			order_by="creation asc",
		)


class TestSyncFallback(FallbackTestBase):
	def test_sync_decline_rotates_to_backup_in_same_run(self):
		inv = self._open_invoice()
		with stub_charges([(False, None), (True, "pi_backup")]) as adapter:
			collection.collect_invoice(inv)

		self.assertEqual(adapter.charge.call_count, 2)  # primary then backup
		attempts = self._attempts()
		self.assertEqual([a.payment_method for a in attempts], [self.primary, self.backup])
		self.assertEqual(attempts[0].status, "Failed")
		self.assertEqual(attempts[1].status, "Captured")  # awaiting webhook, but charged

	def test_all_methods_fail_leaves_invoice_open_without_repeat(self):
		inv = self._open_invoice()
		with stub_charges([(False, None), (False, None)]) as adapter:
			result = collection.collect_invoice(inv)

		self.assertEqual(adapter.charge.call_count, 2)  # each method tried exactly once
		self.assertEqual(result["reason"], "no_method")
		self.assertEqual(frappe.db.get_value("Invoice", inv, "status"), "Outstanding")
		# Re-running does not re-charge an already-failed method (escalate, don't repeat).
		with stub_charges([]) as adapter:
			collection.collect_invoice(inv)
		self.assertEqual(adapter.charge.call_count, 0)

	def test_refused_order_rotates_to_backup(self):
		inv = self._open_invoice()
		with stub_charges([(True, "pi_backup")]) as adapter:
			adapter.prepare_charge.side_effect = [GatewayError("order refused"), None]
			collection.collect_invoice(inv)

		self.assertEqual(adapter.charge.call_count, 1)  # the primary never reached a charge
		primary, backup = self._attempts()
		self.assertEqual((primary.payment_method, primary.status), (self.primary, "Failed"))
		self.assertEqual(
			frappe.db.get_value("Payment Attempt", primary.name, "failure_code"), "order_refused"
		)
		self.assertEqual((backup.payment_method, backup.status), (self.backup, "Captured"))

	def test_a_method_awaiting_reauth_is_still_charged(self):
		frappe.db.set_value("Payment Method", self.backup, "reauth_required", 1)
		inv = self._open_invoice()
		with stub_charges([(False, None), (True, "pi_backup")]) as adapter:
			collection.collect_invoice(inv)

		self.assertEqual(adapter.charge.call_count, 2)
		self.assertEqual(self._attempts()[1].payment_method, self.backup)

	def test_a_bill_above_a_flagged_backups_maximum_is_not_charged_on_it(self):
		frappe.db.set_value("Payment Method", self.backup, {"reauth_required": 1, "mandate_max_amount": 500})
		inv = self._open_invoice(total=1000)
		with stub_charges([(False, None)]) as adapter:
			collection.collect_invoice(inv)

		self.assertEqual(adapter.charge.call_count, 1)
		self.assertEqual([a.payment_method for a in self._attempts()], [self.primary])


class TestWebhookFallback(FallbackTestBase):
	def test_async_decline_rotates_to_backup(self):
		inv = self._open_invoice()
		with stub_charges([(True, "pi_primary"), (True, "pi_backup")]):
			collection.collect_invoice(inv)  # primary captured, awaiting webhook
			event = self._failure_event("pi_primary")  # bank reverses the primary
			charges.apply_webhook(event)  # -> rotates to backup

		attempts = {a.gateway_transaction_id: a for a in self._attempts() if a.gateway_transaction_id}
		self.assertIn("pi_backup", attempts)
		self.assertEqual(attempts["pi_backup"].payment_method, self.backup)
		primary_attempt = next(a for a in self._attempts() if a.payment_method == self.primary)
		self.assertEqual(primary_attempt.status, "Failed")


class TestMethodOrdering(FallbackTestBase):
	def test_duplicate_card_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			self._card("Visa ····0001 again", "pm_primary", priority=2)

	def test_make_primary_reorders_and_mirrors_is_default(self):
		payments.set_default_payment_method(self.backup)
		self.assertEqual(frappe.db.get_value("Payment Method", self.backup, "priority"), 0)
		self.assertEqual(frappe.db.get_value("Payment Method", self.backup, "is_default"), 1)
		self.assertEqual(frappe.db.get_value("Payment Method", self.primary, "priority"), 1)
		self.assertEqual(frappe.db.get_value("Payment Method", self.primary, "is_default"), 0)

	def test_reorder_densifies(self):
		payments.reorder_payment_methods(TEAM, json.dumps([self.backup, self.primary]))
		self.assertEqual(frappe.db.get_value("Payment Method", self.backup, "priority"), 0)
		self.assertEqual(frappe.db.get_value("Payment Method", self.primary, "priority"), 1)

	def test_a_filter_in_place_of_a_name_leaves_other_teams_alone(self):
		other_team = ensure_team("team-fallback-other")
		self.addCleanup(frappe.db.delete, "Payment Method", {"team": other_team})
		others = (
			frappe.get_doc(
				{
					"doctype": "Payment Method",
					"team": other_team,
					"gateway": GATEWAY,
					"method_type": "Card",
					"status": "Active",
					"display_label": "Visa ····0009",
					"gateway_method_id": "pm_other_team",
					"gateway_customer_id": "cus_2",
					"priority": 1,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)
		# The caller's own card is the newest row, so a filter's first match passes the team check.
		self._card("Visa ····0003", "pm_newest", priority=2)
		ordered = json.dumps([{"name": ["is", "set"]}])

		with suppress(frappe.ValidationError):
			payments.reorder_payment_methods(TEAM, ordered)

		self.assertEqual(frappe.db.get_value("Payment Method", others, "priority"), 1)
		self.assertRaises(frappe.ValidationError, payments.reorder_payment_methods, TEAM, ordered)

	def test_remove_redensifies(self):
		payments.remove_payment_method(self.primary)
		self.assertEqual(frappe.db.get_value("Payment Method", self.backup, "priority"), 0)
		self.assertEqual(frappe.db.get_value("Payment Method", self.backup, "is_default"), 1)
