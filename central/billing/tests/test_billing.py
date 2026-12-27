# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Postpaid two-phase invoice generation (issue #09)."""

import threading
from unittest.mock import MagicMock, patch

import frappe

from central.billing.catalog import subscriptions
from central.billing.platform.records import save_billing_record
from central.billing.revenue import credits, invoicing
from central.billing.revenue.invoicing import lifecycle, run
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase
from central.billing.tests.utils import (
	add_segment,
	ensure_team,
	make_billing_subscription,
	make_plan,
)

TEAM = "team-invoice"
CLUSTER = "ap-south-1"
PLAN = "bundle-invoice-test"


def run_workers(n, fn):
	site = frappe.local.site
	results = {}

	def worker(i):
		frappe.init(site=site)
		frappe.connect()
		frappe.set_user("Administrator")
		try:
			results[i] = fn(i)
			frappe.db.commit()
		except Exception as e:
			frappe.db.rollback()
			results[i] = type(e).__name__
		finally:
			frappe.destroy()

	threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
	for t in threads:
		t.start()
	for t in threads:
		t.join()
	return results


class BillingTestBase(IntegrationTestCase):
	def setUp(self):
		make_plan(PLAN)
		self._purge()
		# VirtualMachine-model subscription; the auto 'Created' segment is cleared so each test
		# authors its own run-segment timeline with add_segment.
		self.sub = make_billing_subscription(TEAM, CLUSTER, PLAN, billing_cycle="Monthly")
		frappe.db.commit()

	def tearDown(self):
		self._purge()

	def _purge(self):
		for dt in ("Invoice", "Credit Ledger Entry", "Project"):
			frappe.db.delete(dt, {"team": TEAM})
		frappe.db.delete("Credit Wallet", {"team": TEAM})
		if waivers := frappe.get_all("Billing Waiver", {"team": TEAM}, pluck="name"):
			frappe.db.delete("Billing Waiver Subscription", {"parent": ["in", waivers]})
			frappe.db.delete("Billing Waiver", {"name": ["in", waivers]})
		for sub in frappe.get_all("Subscription", {"team": TEAM}, pluck="name"):
			frappe.db.delete("Subscription Change", {"subscription": sub})
			frappe.db.delete("Subscription", {"name": sub})
		frappe.db.commit()


class TestDraftGeneration(BillingTestBase):
	def test_day_weighted_line_items_new_plan_wins_the_day(self):
		# One subscription, two plan changes within June (rates 1000 / 2000 / 1000).
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		add_segment(self.sub, "Plan Changed", 2000, "2026-06-10 00:00:00")
		add_segment(self.sub, "Plan Changed", 1000, "2026-06-22 00:00:00")

		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc("Invoice", name)

		self.assertEqual(inv.status, "Outstanding")
		days = sorted(li.days for li in inv.items)
		self.assertEqual(days, [9, 9, 12])  # Jun1-9, Jun22-30 (9 each), Jun10-21 (12)
		amounts = sorted(li.amount for li in inv.items)
		# 9*1000/30=300, 9*1000/30=300, 12*2000/30=800
		self.assertEqual(amounts, [300.0, 300.0, 800.0])
		self.assertEqual(inv.subtotal, 1400.0)
		self.assertEqual(inv.total, 1400.0)
		self.assertEqual(inv.expected_collection, 1400.0)

	def test_a_server_stopped_on_its_first_day_bills_the_hours_it_ran(self):
		add_segment(self.sub, "Created", 1000, "2026-06-05 09:00:00")
		add_segment(self.sub, "Cancelled", None, "2026-06-05 18:00:00")

		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc("Invoice", name)
		self.assertEqual(len(inv.items), 1)  # cancelled marker is skipped
		li = inv.items[0]
		self.assertEqual((li.unit, li.hours), ("hour", 9.0))
		self.assertEqual(li.amount, round(9 * 1000 / 720, 2))

	def test_a_server_created_resized_and_stopped_on_one_day_bills_the_hours_each_plan_ran(self):
		add_segment(self.sub, "Created", 1000, "2026-06-05 10:00:00")
		add_segment(self.sub, "Plan Changed", 2000, "2026-06-05 11:00:00")
		add_segment(self.sub, "Cancelled", None, "2026-06-05 12:00:00")
		inv = frappe.get_doc(
			"Invoice", invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		)
		self.assertEqual(
			sorted((li.rate, li.unit, li.hours) for li in inv.items),
			[(1000.0, "hour", 1.0), (2000.0, "hour", 1.0)],
		)

	def test_multiple_resizes_in_a_day_bill_that_day_hourly(self):
		# 2000 all month; a bump to 4000 (09:00) then back (18:00) on Jun 15.
		add_segment(self.sub, "Created", 2000, "2026-06-01 00:00:00")
		add_segment(self.sub, "Plan Changed", 4000, "2026-06-15 09:00:00")
		add_segment(self.sub, "Plan Changed", 2000, "2026-06-15 18:00:00")

		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc("Invoice", name)

		daily = [li for li in inv.items if li.unit == "day"]
		hourly = [li for li in inv.items if li.unit == "hour"]
		# Jun 1–14 (14 days) + Jun 16–30 (15 days) at 2000 stay daily.
		self.assertEqual(sorted(li.days for li in daily), [14, 15])
		# Jun 15 itemised by the hour: 9h@2000, 9h@4000, 6h@2000.
		self.assertEqual(
			sorted((li.hours, li.rate) for li in hourly),
			[(6.0, 2000.0), (9.0, 2000.0), (9.0, 4000.0)],
		)
		# 29 daily days + 24 hourly hours = exactly one 30-day month of runtime, with
		# 9h billed at the higher 4000 rate. No double-count, no gap.
		self.assertEqual(inv.subtotal, 2025.0)

	def test_a_resize_on_each_side_of_midnight_bills_both_days_hourly(self):
		add_segment(self.sub, "Created", 2000, "2026-06-01 00:00:00")
		add_segment(self.sub, "Plan Changed", 8000, "2026-06-10 23:00:00")
		add_segment(self.sub, "Plan Changed", 2000, "2026-06-11 01:00:00")

		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc("Invoice", name)

		hourly = [li for li in inv.items if li.unit == "hour"]
		# 8000 ran exactly 1h on each side of midnight.
		self.assertEqual(sorted(li.hours for li in hourly if li.rate == 8000.0), [1.0, 1.0])
		# Jun 10 and Jun 11 are excluded from the daily lines (billed hourly instead).
		daily_days = sum(li.days for li in inv.items if li.unit == "day")
		self.assertEqual(daily_days, 28)  # 30 days − Jun 10 − Jun 11

	def test_a_mid_day_start_bills_that_day_by_the_hour(self):
		add_segment(self.sub, "Created", 3000, "2026-06-05 14:00:00")
		inv = frappe.get_doc(
			"Invoice", invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		)
		self.assertEqual(
			sorted((li.unit, li.days or li.hours) for li in inv.items), [("day", 25), ("hour", 10.0)]
		)
		self.assertEqual(inv.subtotal, round(25 * 3000 / 30, 2) + round(10 * 3000 / 720, 2))

	def test_a_resize_on_the_first_day_bills_each_plan_the_hours_it_ran(self):
		add_segment(self.sub, "Created", 1000, "2026-06-05 14:00:00")
		add_segment(self.sub, "Plan Changed", 2000, "2026-06-05 18:00:00")
		inv = frappe.get_doc(
			"Invoice", invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		)
		self.assertEqual(
			sorted((li.rate, li.unit, li.days or li.hours) for li in inv.items),
			[(1000.0, "hour", 4.0), (2000.0, "day", 25), (2000.0, "hour", 6.0)],
		)

	def test_a_mid_day_stop_bills_that_day_by_the_hour(self):
		add_segment(self.sub, "Created", 3000, "2026-06-01 00:00:00")
		add_segment(self.sub, "Cancelled", None, "2026-06-20 12:00:00")
		inv = frappe.get_doc(
			"Invoice", invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		)
		self.assertEqual(
			sorted((li.unit, li.days or li.hours) for li in inv.items), [("day", 19), ("hour", 12.0)]
		)

	def test_a_mid_day_resize_bills_each_plan_the_hours_it_ran(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		add_segment(self.sub, "Plan Changed", 2000, "2026-06-10 15:00:00")
		inv = frappe.get_doc(
			"Invoice", invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		)
		self.assertEqual(
			sorted((li.rate, li.unit, li.days or li.hours) for li in inv.items),
			[(1000.0, "day", 9), (1000.0, "hour", 15.0), (2000.0, "day", 20), (2000.0, "hour", 9.0)],
		)

	def test_a_mid_day_stop_after_a_resize_bills_that_day_by_the_hour(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		add_segment(self.sub, "Plan Changed", 2000, "2026-06-10 15:00:00")
		add_segment(self.sub, "Cancelled", None, "2026-06-20 12:00:00")
		inv = frappe.get_doc(
			"Invoice", invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		)
		self.assertEqual(
			sorted((li.rate, li.unit, li.days or li.hours) for li in inv.items),
			[
				(1000.0, "day", 9),
				(1000.0, "hour", 15.0),
				(2000.0, "day", 9),
				(2000.0, "hour", 9.0),
				(2000.0, "hour", 12.0),
			],
		)

	def test_partial_first_month_billed_for_join_window(self):
		add_segment(self.sub, "Created", 3000, "2026-06-15 00:00:00")
		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc("Invoice", name)
		self.assertEqual(inv.items[0].days, 16)  # Jun15-30 inclusive
		self.assertEqual(inv.items[0].amount, round(16 * 3000 / 30, 2))

	def test_nothing_invoiced_at_sign_up(self):
		# Creating the subscription must not create any invoice.
		self.assertEqual(frappe.db.count("Invoice", {"team": TEAM}), 0)

	def test_draft_generation_is_idempotent(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		first = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		second = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		self.assertEqual(first, second)
		team = frappe.db.get_value("Subscription", self.sub, "team")
		self.assertEqual(frappe.db.count("Invoice", {"team": team}), 1)

	def test_no_runtime_yields_no_invoice(self):
		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		self.assertIsNone(name)


class TestOneInvoicePerPeriod(BillingTestBase):
	"""A team is billed at most once for a period — enforced, not merely intended.

	`generate_team_invoice` read "does an invoice exist?" and then inserted, with no
	lock and no constraint in between, while `generate_draft_invoices` enqueues one job
	per team. Two workers could both read "no" and both insert. The unique index on
	`Invoice.period_key` is what makes the double bill impossible (ADR 0018, I6).
	"""

	def test_concurrent_generation_bills_the_team_exactly_once(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		frappe.db.commit()  # make the segment visible to the worker connections

		results = run_workers(
			6,
			lambda i: invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-30"),
		)
		frappe.db.rollback()  # refresh this connection's snapshot

		# Every worker returns the SAME invoice: the losers of the race yield to the
		# winner instead of raising, so a concurrent caller is indistinguishable from a
		# sequential one. Without the unique index all six inserted their own.
		self.assertEqual(len(set(results.values())), 1, results)

		live = frappe.get_all(
			"Invoice",
			filters={"team": TEAM, "period_start": "2026-06-01", "status": ["!=", "Cancelled"]},
			pluck="name",
		)
		self.assertEqual(len(live), 1, f"team billed {len(live)}x for one period: {live}")
		self.assertEqual(live, list(set(results.values())))

	def test_cancel_and_reissue_reclaims_the_period_slot(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		first = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")

		second = invoicing.reissue_invoice(first, reason="wrong rate")

		self.assertIsNotNone(second)
		self.assertNotEqual(first, second)
		self.assertEqual(frappe.db.get_value("Invoice", first, "status"), "Cancelled")
		# The cancelled invoice stepped out of the index so the reissue could take
		# the period's slot — but only one invoice is live for it.
		live = frappe.get_all(
			"Invoice",
			filters={"team": TEAM, "period_start": "2026-06-01", "status": ["!=", "Cancelled"]},
			pluck="name",
		)
		self.assertEqual(live, [second])

	def test_several_cancelled_invoices_coexist_for_one_period(self):
		"""Cancelling twice must not trip the unique index.

		The cancelled key is a per-invoice sentinel rather than NULL: Frappe coerces an
		unset Data field to the empty string, and empty strings COLLIDE in a unique
		index — so "null it on cancel" would have let the first cancellation through
		and rejected the second.
		"""
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		first = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		second = invoicing.reissue_invoice(first, reason="one")
		third = invoicing.reissue_invoice(second, reason="two")

		self.assertEqual(len({first, second, third}), 3)
		cancelled = frappe.get_all("Invoice", filters={"team": TEAM, "status": "Cancelled"}, pluck="name")
		self.assertCountEqual(cancelled, [first, second])


class TestOpenAndCollect(BillingTestBase):
	def _draft(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		return invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")

	def test_open_applies_credits_and_transitions(self):
		name = self._draft()  # 30 days * 1000/30 = 1000
		credits.purchase(TEAM, 400, "INR")
		frappe.db.commit()

		result = invoicing.open_and_collect(name)
		inv = frappe.get_doc("Invoice", name)
		self.assertTrue(result["claimed"])
		self.assertEqual(inv.status, "Outstanding")
		self.assertEqual(inv.credit_applied, 400.0)
		self.assertEqual(inv.expected_collection, 600.0)
		self.assertTrue(inv.due_date)
		self.assertEqual(credits.get_balance(TEAM)["balance"], 0)

	def test_credit_debit_uses_invoice_currency(self):
		# Regression: a USD team was credited in USD but debited in INR because
		# open_and_collect didn't pass the invoice currency (apply_credit defaults INR).
		usd_team = "team-invoice-usd"
		for dt in (
			"Credit Ledger Entry",
			"Credit Wallet",
			"Subscription",
			"Virtual Machine",
			"Billing Profile",
			"Invoice",
		):
			frappe.db.delete(dt, {"team": usd_team})
		sub = make_billing_subscription(usd_team, CLUSTER, PLAN, billing_cycle="Monthly", currency="USD")
		add_segment(sub, "Created", 100, "2026-06-01 00:00:00", currency="USD")
		name = invoicing.generate_draft_invoice(sub, "2026-06-01", "2026-06-30")
		credits.purchase(usd_team, 50, "USD")
		frappe.db.commit()

		invoicing.open_and_collect(name)

		inv = frappe.get_doc("Invoice", name)
		self.assertEqual(inv.currency, "USD")
		self.assertEqual(inv.credit_applied, 50.0)
		debit = frappe.get_all("Credit Ledger Entry", {"team": usd_team, "entry_type": "Debit"}, ["currency"])
		self.assertEqual(debit[0].currency, "USD")  # debited in the invoice currency, not INR
		# The USD wallet is drawn to zero; there is no spurious INR balance.
		self.assertEqual(credits.get_balance(usd_team, "USD")["balance"], 0)
		self.assertEqual(credits.get_balance(usd_team, "INR")["balance"], 0)

	def test_parallel_open_processes_invoice_once(self):
		name = self._draft()
		credits.purchase(TEAM, 200, "INR")
		frappe.db.commit()

		results = run_workers(10, lambda i: invoicing.open_and_collect(name)["claimed"])

		claims = [r for r in results.values() if r is True]
		self.assertEqual(len(claims), 1)  # exactly one worker claimed the invoice

		frappe.db.rollback()
		inv = frappe.get_doc("Invoice", name)
		self.assertEqual(inv.status, "Outstanding")
		self.assertEqual(inv.credit_applied, 200.0)  # credit applied exactly once
		# One debit entry for the invoice — no duplicate debit.
		debits = frappe.get_all(
			"Credit Ledger Entry",
			{"team": TEAM, "entry_type": "Debit", "reference_name": name},
		)
		self.assertEqual(len(debits), 1)


class TestInvoiceWaitsForThePaymentDay(BillingTestBase):
	def test_credits_apply_on_opening_and_the_card_waits_for_the_payment_day(self):
		frappe.db.set_value("Billing Profile", TEAM, "payment_day", 10)
		credits.purchase(TEAM, 400, "INR")
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")

		with self.freeze_time("2026-07-01 02:00:00"):
			invoicing.open_and_collect(name)

		inv = frappe.get_doc("Invoice", name)
		self.assertEqual((inv.credit_applied, inv.expected_collection), (400.0, 600.0))
		self.assertEqual(str(inv.payment_date), "2026-07-10")
		self.assertGreaterEqual(str(inv.due_date), "2026-07-10")
		self.assertEqual(frappe.db.count("Payment Attempt", {"invoice": name}), 0)


class TestCreditAddedAfterIssue(BillingTestBase):
	"""Credit that lands after an invoice is issued pays that invoice, not next month's."""

	def _open_invoice(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		invoicing.open_and_collect(name, collect=False)
		return name

	def test_credit_that_covers_the_invoice_settles_it(self):
		name = self._open_invoice()
		credits.purchase(TEAM, 1000, "INR")

		lifecycle.settle_with_new_credit(TEAM)

		inv = frappe.get_doc("Invoice", name)
		self.assertEqual((inv.status, inv.credit_applied, inv.expected_collection), ("Paid", 1000.0, 0.0))
		self.assertEqual(credits.get_balance(TEAM)["balance"], 0)

	def test_part_credit_waits_in_the_wallet_without_a_method(self):
		name = self._open_invoice()
		credits.purchase(TEAM, 400, "INR")

		lifecycle.settle_with_new_credit(TEAM)

		inv = frappe.get_doc("Invoice", name)
		self.assertEqual(
			(inv.status, inv.credit_applied, inv.expected_collection), ("Outstanding", 0.0, 1000.0)
		)
		self.assertEqual(credits.get_balance(TEAM)["balance"], 400)

	def test_part_credit_waits_in_the_wallet_even_with_a_method(self):
		name = self._open_invoice()
		credits.purchase(TEAM, 400, "INR")

		with (
			patch("central.billing.payments.collection_mode.has_chargeable_method", return_value=True),
			patch("central.billing.payments.collection.collect_invoice") as collect,
		):
			lifecycle.settle_with_new_credit(TEAM)

		inv = frappe.get_doc("Invoice", name)
		self.assertEqual(
			(inv.status, inv.credit_applied, inv.expected_collection), ("Outstanding", 0.0, 1000.0)
		)
		self.assertEqual(credits.get_balance(TEAM)["balance"], 400)
		collect.assert_not_called()

	def _attempt(self, invoice: str, hold_until=None, status="Initiated"):
		return frappe.get_doc(
			{
				"doctype": "Payment Attempt",
				"invoice": invoice,
				"team": TEAM,
				"amount": 1000,
				"currency": "INR",
				"status": status,
				"initiated_at": frappe.utils.now_datetime(),
				"gateway_hold_until": hold_until,
				"gateway_transaction_id": "pi_late",
			}
		).insert(ignore_permissions=True)

	def test_credit_settles_an_invoice_with_a_charge_in_flight(self):
		name = self._open_invoice()
		self._attempt(name)
		credits.purchase(TEAM, 1000, "INR")

		lifecycle.settle_with_new_credit(TEAM)

		inv = frappe.get_doc("Invoice", name)
		self.assertEqual((inv.status, inv.credit_applied, inv.expected_collection), ("Paid", 1000.0, 0.0))
		self.assertEqual(credits.get_balance(TEAM)["balance"], 0)

	def test_credit_settles_an_invoice_whose_debit_the_gateway_holds(self):
		name = self._open_invoice()
		self._attempt(name, hold_until=frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=36))
		credits.purchase(TEAM, 1000, "INR")

		lifecycle.settle_with_new_credit(TEAM)

		self.assertEqual(frappe.db.get_value("Invoice", name, "status"), "Paid")

	def test_a_capture_not_yet_settled_keeps_the_credit_in_the_wallet(self):
		name = self._open_invoice()
		self._attempt(name, status="Captured")
		credits.purchase(TEAM, 1000, "INR")

		self.assertEqual(lifecycle.settle_with_new_credit(TEAM), [{"invoice": name, "applied": 0}])
		self.assertEqual(credits.get_balance(TEAM)["balance"], 1000)

	def test_the_charge_in_flight_that_captures_later_is_refunded_once(self):
		from central.billing.gateways.base import RefundResult
		from central.billing.payments import charges

		name = self._open_invoice()
		attempt = self._attempt(name)
		credits.purchase(TEAM, 1000, "INR")
		lifecycle.settle_with_new_credit(TEAM)

		frappe.db.set_value("Payment Attempt", attempt.name, "status", "Captured")
		attempt.reload()
		gateway = MagicMock()
		gateway.refund.return_value = RefundResult(status="Completed", gateway_refund_id="re_late", raw={})
		with patch("central.billing.payments.refunds._adapter", return_value=gateway):
			self.assertFalse(charges._mark_invoice_paid(attempt, 1000, "INR", "pi_late", None))

		inv = frappe.get_doc("Invoice", name)
		self.assertEqual((inv.status, inv.credit_applied, inv.amount_paid), ("Paid", 1000.0, 0.0))
		self.assertEqual(credits.get_balance(TEAM)["balance"], 0)
		self.assertEqual(frappe.db.get_value("Payment Attempt", attempt.name, "status"), "Refunded")
		gateway.refund.assert_called_once()
		refund = frappe.db.get_value("Refund", {"payment_attempt": attempt.name, "late_capture": 1})
		notices = frappe.get_all(
			"Billing Notification Log",
			filters={"event_type": "Payment Refunded", "reference_name": refund},
			pluck="message",
		)
		self.assertEqual(len(notices), 1)
		self.assertIn(name, notices[0])

	def test_booking_a_credit_queues_the_settlement(self):
		with patch("frappe.enqueue") as enqueue:
			credits.purchase(TEAM, 400, "INR")
		self.assertEqual(enqueue.call_args.kwargs["team"], TEAM)


class TestTerminationCancelsBilling(BillingTestBase):
	"""Terminating the VM must close the billing segment, not just pause it."""

	def test_disabled_open_segment_does_not_consume_run_rate(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		frappe.db.set_value("Subscription", self.sub, "enabled", 0)

		self.assertEqual(subscriptions.current_segment_rate(self.sub), 1000)
		self.assertEqual(subscriptions.team_run_rate(TEAM), 0)

	def test_terminate_cancels_segment_and_frees_run_rate(self):
		server_id = frappe.db.get_value("Subscription", self.sub, "server_id")
		# The VM comes up Running — that enables the subscription (VirtualMachine controller).
		server = frappe.get_doc("Virtual Machine", server_id)
		server.status = "Running"
		server.save(ignore_permissions=True)
		self.assertTrue(frappe.db.get_value("Subscription", self.sub, "enabled"))

		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		self.assertEqual(subscriptions.team_run_rate(TEAM), 1000)  # it counts while alive

		# The mirror flips to Terminated (Atlas vm.terminated / reconcile).
		server.reload()
		server.status = "Terminated"
		server.save(ignore_permissions=True)

		# A Cancelled change closed the segment; the sub is disabled and stops counting.
		changes = frappe.get_all("Subscription Change", {"subscription": self.sub}, pluck="change_type")
		self.assertIn("Cancelled", changes)
		self.assertFalse(frappe.db.get_value("Subscription", self.sub, "enabled"))
		self.assertEqual(subscriptions.current_segment_rate(self.sub), 0)
		self.assertEqual(subscriptions.team_run_rate(TEAM), 0)  # headroom freed


class TestStatusSaveKeepsLines(BillingTestBase):
	"""Saving an invoice's status does not write its lines again."""

	def _invoice(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		return frappe.get_doc(
			"Invoice", invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		)

	def test_a_status_save_leaves_the_lines_alone(self):
		inv = self._invoice()
		line_modified = frappe.db.get_value("Invoice Line Item", inv.items[0].name, "modified")
		with self.freeze_time("2030-01-01 10:00:00"):
			inv.due_date = "2026-07-07"
			save_billing_record(inv)
		self.assertEqual(
			frappe.db.get_value("Invoice Line Item", inv.items[0].name, "modified"), line_modified
		)

	def test_a_changed_line_is_still_written(self):
		inv = self._invoice()
		inv.items[0].amount = 1
		save_billing_record(inv)
		self.assertEqual(frappe.db.get_value("Invoice Line Item", inv.items[0].name, "amount"), 1)


class TestServerBillsFromItsStart(BillingTestBase):
	"""A server bills from the moment it was created, not from that day's midnight."""

	def _server_for(self, created, terminated):
		with self.freeze_time(created):
			sub = make_billing_subscription(TEAM, CLUSTER, PLAN, clear_changes=False)
		server = frappe.get_doc("Virtual Machine", frappe.db.get_value("Subscription", sub, "server_id"))
		server.status = "Running"
		server.save(ignore_permissions=True)
		with self.freeze_time(terminated):
			server.reload()
			server.status = "Terminated"
			server.save(ignore_permissions=True)
		return sub

	def test_a_server_that_ran_eight_hours_bills_eight_hours(self):
		sub = self._server_for("2026-06-05 14:30:00", "2026-06-05 22:30:00")

		inv = frappe.get_doc("Invoice", invoicing.generate_draft_invoice(sub, "2026-06-01", "2026-06-30"))
		self.assertEqual([(li.unit, li.hours) for li in inv.items], [("hour", 8.0)])

	def test_a_backdated_start_opens_at_its_date(self):
		with self.freeze_time("2026-06-10 15:00:00"):
			sub = make_billing_subscription(TEAM, CLUSTER, PLAN, start_date="2026-06-05", clear_changes=False)
		opened = frappe.db.get_value("Subscription Change", {"subscription": sub}, "effective_at")
		self.assertEqual(str(opened), "2026-06-05 00:00:00")


class TestMonthlyBillingRun(BillingTestBase):
	"""The scheduled entrypoint that drafts + settles the just-closed month."""

	def test_run_bills_and_settles_previous_month(self):
		# Ran all of June at 1000/mo; the run fires on the 1st of July.
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		credits.purchase(TEAM, 1000, "INR")  # credits cover it → settled in full
		frappe.db.commit()

		result = invoicing.run_monthly_billing(today="2026-07-01")

		self.assertEqual(result["period_start"], "2026-06-01")
		self.assertEqual(result["period_end"], "2026-06-30")

		# The team's June invoice was drafted and opened (here, credits settle it).
		inv = frappe.get_doc("Invoice", {"team": TEAM, "period_end": "2026-06-30"})
		self.assertTrue(inv.due_date or inv.status != "Outstanding")
		self.assertEqual(inv.status, "Paid")
		self.assertEqual(inv.credit_applied, 1000.0)

	def test_run_is_idempotent(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		frappe.db.commit()

		invoicing.run_monthly_billing(today="2026-07-01")
		# A second tick must not double-bill the period.
		invoicing.run_monthly_billing(today="2026-07-01")

		self.assertEqual(frappe.db.count("Invoice", {"team": TEAM, "period_end": "2026-06-30"}), 1)

	def test_run_records_the_billing_run_of_the_month(self):
		frappe.db.delete("Billing Run", {"period_end": "2026-06-30"})
		invoicing.run_monthly_billing(today="2026-07-01")
		self.assertTrue(frappe.db.exists("Billing Run", "2026-06-30"))

	def test_a_rerun_after_collection_keeps_the_run_state(self):
		from central.billing.tests.utils import run_enqueued_inline

		frappe.db.delete("Billing Run", {"period_end": "2026-06-30"})
		invoicing.run_monthly_billing(today="2026-07-01")
		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			run.collect_due_invoices(today="2026-07-01")
		collected = frappe.db.get_value("Billing Run", "2026-06-30", "status")
		self.assertNotEqual(collected, "Drafting")

		invoicing.run_monthly_billing(today="2026-07-01")
		self.assertEqual(frappe.db.get_value("Billing Run", "2026-06-30", "status"), collected)


class TestFanOutRun(IntegrationTestCase):
	"""The monthly run as an orchestrator: paged, fanned out, failure-isolated."""

	CLUSTER = "ap-south-1"
	PLAN = "bundle-fanout-test"
	TEAMS = ("team-fanout-a", "team-fanout-b", "team-fanout-c")

	def setUp(self):
		make_plan(self.PLAN)
		self._purge()
		for team in self.TEAMS:
			sub = make_billing_subscription(team, self.CLUSTER, self.PLAN, billing_cycle="Monthly")
			add_segment(sub, "Created", 1000, "2026-06-01 00:00:00")
		frappe.db.commit()

	def tearDown(self):
		self._purge()

	def _purge(self):
		from central.billing.tests.utils import purge_teams

		purge_teams(self.TEAMS)
		for name in frappe.get_all("Error Log", filters={"method": run.BILLING_RUN_FAILURE}, pluck="name"):
			frappe.delete_doc("Error Log", name, ignore_permissions=True)
		frappe.db.commit()

	def test_one_failing_team_does_not_take_the_run_down(self):
		# Team b blows up mid-run: the team drafted before it must survive (the unit
		# rolls back to its own savepoint, not the whole transaction), and the team
		# after it must still be billed.
		real = run.generate_team_invoice

		def explode(team, *args, **kwargs):
			if team == "team-fanout-b":
				raise ValueError("no rate for this team")
			return real(team, *args, **kwargs)

		with patch.object(run, "generate_team_invoice", side_effect=explode):
			run.generate_draft_invoices("2026-06-01", "2026-06-30")

		self.assertTrue(frappe.db.exists("Invoice", {"team": "team-fanout-a"}))
		self.assertFalse(frappe.db.exists("Invoice", {"team": "team-fanout-b"}))
		self.assertTrue(frappe.db.exists("Invoice", {"team": "team-fanout-c"}))

		# The casualty is logged under the one title an operator can count.
		self.assertTrue(
			frappe.get_all(
				"Error Log",
				limit=1,
				filters={"method": run.BILLING_RUN_FAILURE, "reference_name": "team-fanout-b"},
			)
		)

	def test_a_failed_team_is_redrafted_by_the_next_tick(self):
		# Nothing is re-raised, so the run has to be resumable: the retry drafts the
		# team that failed and does not double-bill the ones that succeeded.
		real = run.generate_team_invoice

		def explode(team, *args, **kwargs):
			if team == "team-fanout-b":
				raise ValueError("transient")
			return real(team, *args, **kwargs)

		with patch.object(run, "generate_team_invoice", side_effect=explode):
			run.generate_draft_invoices("2026-06-01", "2026-06-30")
		run.generate_draft_invoices("2026-06-01", "2026-06-30")

		for team in self.TEAMS:
			self.assertEqual(frappe.db.count("Invoice", {"team": team}), 1)

	def test_the_tick_hands_out_pages_not_one_job_per_team(self):
		# A job per team is a redis round-trip per team: at a million teams the tick
		# never finishes inside its timeout. Pages keep the tick O(teams/page_size).
		with patch("frappe.enqueue") as enqueue, patch.object(run, "PAGE_SIZE", 2):
			run.generate_draft_invoices("2026-06-01", "2026-06-30", enqueue=True)

		calls = enqueue.call_args_list
		self.assertLess(len(calls), frappe.db.count("Subscription"))
		call = calls[0]
		self.assertEqual(call.args[0], "central.billing.revenue.invoicing.draft_team_page")
		self.assertEqual(call.kwargs["queue"], run.billing_queue())
		self.assertTrue(call.kwargs["deduplicate"])
		# Contiguous, non-overlapping slices: every team falls in exactly one page.
		bounds = [(c.kwargs["after"], c.kwargs["until"]) for c in calls]
		self.assertEqual([b[0] for b in bounds[1:]], [b[1] for b in bounds[:-1]])
		self.assertEqual(bounds[0][0], "")
		# The orchestrator hands out work; it must not rate anything itself.
		self.assertFalse(frappe.db.exists("Invoice", {"team": "team-fanout-a"}))

	def test_a_page_covers_every_team_in_its_slice(self):
		covered = run.teams_in_range("team-fanout-a", "team-fanout-c")
		self.assertEqual(covered, ["team-fanout-b", "team-fanout-c"])  # (after, until]

		run.draft_team_page("", "team-fanout-c", "2026-06-01", "2026-06-30")
		for team in self.TEAMS:
			self.assertEqual(frappe.db.count("Invoice", {"team": team}), 1)

	def test_fanned_out_jobs_draft_exactly_what_the_inline_run_would(self):
		from central.billing.tests.utils import run_enqueued_inline

		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			run.generate_draft_invoices("2026-06-01", "2026-06-30", enqueue=True)

		for team in self.TEAMS:
			self.assertEqual(frappe.db.count("Invoice", {"team": team}), 1)

	def test_the_two_ticks_bill_the_closed_month_end_to_end(self):
		from central.billing.tests.utils import run_enqueued_inline

		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			drafting = run.draft_monthly_invoices(today="2026-07-01")
			collecting = run.collect_due_invoices(today="2026-07-01")

		# Both ticks agree on the period: the month that closed, never a live one.
		self.assertEqual(drafting["period_end"], "2026-06-30")
		self.assertEqual(collecting["period_end"], "2026-06-30")
		self.assertGreaterEqual(collecting["pages"], 1)
		self.assertGreaterEqual(drafting["pages"], 1)
		for team in self.TEAMS:
			inv = frappe.get_doc("Invoice", {"team": team, "period_end": "2026-06-30"})
			self.assertTrue(inv.due_date or inv.status != "Outstanding")

	def test_a_sweep_before_the_draft_tick_does_not_stop_the_draft(self):
		from central.billing.tests.utils import run_enqueued_inline

		frappe.db.delete("Billing Run", {"period_end": "2026-06-30"})
		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			run.collect_due_invoices(today="2026-07-01")
			run.draft_monthly_invoices(today="2026-07-01")

		for team in self.TEAMS:
			self.assertEqual(frappe.db.count("Invoice", {"team": team}), 1)

	def test_collection_tick_alone_settles_nothing(self):
		# Order matters: the collect tick only ever touches drafts that already exist,
		# so firing it before drafting is a no-op rather than a half-billed month.
		with patch("frappe.enqueue") as enqueue:
			run.collect_due_invoices(today="2026-07-01")

		fanned = [c.kwargs["invoice"] for c in enqueue.call_args_list]
		mine = frappe.get_all("Invoice", filters={"team": ["in", self.TEAMS]}, pluck="name")
		self.assertEqual(mine, [])
		self.assertEqual([i for i in fanned if i in mine], [])

	def test_a_draft_that_lands_after_a_sweep_is_collected_by_the_next(self):
		# The reviewer's case: drafting is still running when collection first fires. A
		# one-shot collect would settle only what had drafted and orphan the rest with
		# no later pass. The daily sweep re-runs, so a draft that lands after it is
		# collected by the next sweep instead of waiting a month.
		from central.billing.tests.utils import run_enqueued_inline

		# Only team-a has drafted so far.
		run.draft_team_invoice("team-fanout-a", "2026-06-01", "2026-06-30")
		frappe.db.commit()
		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			run.collect_due_invoices(today="2026-07-01")
		self.assertTrue(frappe.db.get_value("Invoice", {"team": "team-fanout-a"}, "due_date"))

		# Drafting catches up after the first sweep — team-b is now a Draft.
		run.draft_team_invoice("team-fanout-b", "2026-06-01", "2026-06-30")
		frappe.db.commit()
		self.assertFalse(frappe.db.get_value("Invoice", {"team": "team-fanout-b"}, "due_date"))

		# The next daily sweep collects it — nothing is stranded.
		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			run.collect_due_invoices(today="2026-07-01")
		self.assertTrue(frappe.db.get_value("Invoice", {"team": "team-fanout-b"}, "due_date"))

	def test_the_sweep_takes_every_closed_period_draft_not_one_exact_month(self):
		# period_end <= cutoff, not ==: a draft an earlier run left behind in an older
		# month stays in scope of a later sweep rather than being orphaned once the tick
		# has moved on; a draft whose month has not closed yet is out of scope.
		run.draft_team_invoice("team-fanout-a", "2026-06-01", "2026-06-30")
		frappe.db.commit()
		draft = frappe.db.get_value("Invoice", {"team": "team-fanout-a"}, "name")

		# A sweep whose cutoff is a LATER month still finds the June draft (orphan case).
		self.assertIn(draft, list(run.drafts_to_settle("2026-07-31")))
		# A sweep whose cutoff predates the draft's closed month does not.
		self.assertNotIn(draft, list(run.drafts_to_settle("2026-05-31")))

	def test_status_shows_a_half_finished_run(self):
		from central.billing.tests.utils import run_enqueued_inline

		# A shared site may already hold invoices for this period, so measure our own run
		# against a baseline rather than assuming the period starts empty.
		before = run.billing_run_status(today="2026-07-01")

		# Drafting only: our teams' invoices are all still waiting to be collected.
		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			run.draft_monthly_invoices(today="2026-07-01")
		mid = run.billing_run_status(today="2026-07-01")
		self.assertEqual(mid["period_end"], "2026-06-30")
		self.assertGreaterEqual(mid["drafted"], len(self.TEAMS))
		self.assertEqual(mid["drafted"] - before["drafted"], len(self.TEAMS))
		self.assertEqual(mid["pending_collection"] - before["pending_collection"], len(self.TEAMS))
		self.assertEqual(mid["collected"], before["collected"])

		with patch("frappe.enqueue", side_effect=run_enqueued_inline):
			run.collect_due_invoices(today="2026-07-01")
		done = run.billing_run_status(today="2026-07-01")
		self.assertEqual(done["pending_collection"], 0)
		self.assertEqual(done["collected"], done["drafted"])

	def test_status_counts_the_teams_a_failed_run_still_owes(self):
		real = run.generate_team_invoice

		def explode(team, *args, **kwargs):
			if team == "team-fanout-b":
				raise ValueError("no rate for this team")
			return real(team, *args, **kwargs)

		before = run.billing_run_status(today="2026-07-01")
		with patch.object(run, "generate_team_invoice", side_effect=explode):
			run.generate_draft_invoices("2026-06-01", "2026-06-30")
		after = run.billing_run_status(today="2026-07-01")

		self.assertEqual(after["failures"], before["failures"] + 1)
		self.assertGreaterEqual(after["pending_draft"], 1)  # team b still owes a bill

	def test_a_lost_savepoint_stops_the_run_instead_of_silencing_it(self):
		# The database restarted (or something committed underneath the unit), so the
		# savepoint is gone and the failure cannot be contained. Swallowing it would
		# leave every remaining team merely "not billed", with no cause recorded.
		def gone(*args, **kwargs):
			raise frappe.db.ProgrammingError("SAVEPOINT billing_run_unit does not exist")

		with (
			patch.object(run, "generate_team_invoice", side_effect=ValueError("the real cause")),
			patch.object(frappe.db, "rollback", side_effect=gone),
			self.assertRaises(ValueError) as raised,
		):
			run.draft_team_invoice("team-fanout-a", "2026-06-01", "2026-06-30")

		# The original cause survives — the rollback failure is its context, not a
		# replacement for it.
		self.assertEqual(str(raised.exception), "the real cause")

	def test_a_contained_failure_is_written_to_the_log_file_too(self):
		# The Error Log row is a database write: a worker killed before its commit
		# loses it. The file line is what remains, so it must always be written.
		with (
			patch.object(run, "generate_team_invoice", side_effect=ValueError("boom")),
			patch.object(frappe.logger("billing"), "error") as logged,
		):
			run.draft_team_invoice("team-fanout-a", "2026-06-01", "2026-06-30")

		self.assertEqual(logged.call_count, 1)
		self.assertIn("team-fanout-a", logged.call_args.args[0])
		self.assertIsInstance(logged.call_args.kwargs["exc_info"], ValueError)

	def test_a_team_that_loses_a_lock_race_is_retried_not_dropped(self):
		# Every Invoice insert takes the `tabSeries` row for its number, so workers do
		# queue behind each other. Treating a lock-wait timeout like bad data would
		# leave the team unbilled until the next tick — which is a MONTH away.
		real = run.generate_team_invoice
		calls = []

		def contended(team, *args, **kwargs):
			calls.append(team)
			if team == "team-fanout-b" and calls.count("team-fanout-b") == 1:
				raise frappe.QueryTimeoutError("Lock wait timeout exceeded")
			return real(team, *args, **kwargs)

		with patch.object(run, "generate_team_invoice", side_effect=contended):
			run.generate_draft_invoices("2026-06-01", "2026-06-30")

		self.assertEqual(calls.count("team-fanout-b"), 2)  # retried, not contained
		for team in self.TEAMS:
			self.assertEqual(frappe.db.count("Invoice", {"team": team}), 1)
		self.assertFalse(
			frappe.get_all(
				"Error Log",
				limit=1,
				filters={"method": run.BILLING_RUN_FAILURE, "reference_name": "team-fanout-b"},
			)
		)

	def test_relentless_contention_gives_up_and_records_it(self):
		# Retrying forever would hold a worker hostage; after the budget the team is
		# recorded as a casualty and the run moves on.
		with (
			patch.object(
				run,
				"generate_team_invoice",
				side_effect=frappe.QueryDeadlockError("Deadlock found"),
			) as blocked,
			patch.object(run, "CONTENTION_BACKOFF", 0),
		):
			self.assertEqual(run.draft_team_invoice("team-fanout-a", "2026-06-01", "2026-06-30"), [])

		self.assertEqual(blocked.call_count, run.CONTENTION_RETRIES)
		self.assertTrue(
			frappe.get_all(
				"Error Log",
				limit=1,
				filters={"method": run.BILLING_RUN_FAILURE, "reference_name": "team-fanout-a"},
			)
		)


class TestRatingIsSeparableFromWriting(BillingTestBase):
	"""The rating half decides; the generate half acts. Nothing may leak across."""

	MONEY = (
		"subtotal",
		"commitment_discount",
		"commitment_clawback",
		"output_tax_type",
		"output_tax_rate",
		"output_tax_amount",
		"tds_applicable",
		"tds_rate",
		"tds_amount",
		"total",
		"expected_collection",
		"currency",
		"invoice_type",
	)

	def _segments(self):
		add_segment(self.sub, "Created", 1000, "2026-06-01 00:00:00")
		add_segment(self.sub, "Plan Changed", 2000, "2026-06-10 00:00:00")

	def test_rated_payload_matches_the_invoice_that_gets_written(self):
		self._segments()
		rated = invoicing.rate_team_period(TEAM, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc("Invoice", invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-30"))

		for field in self.MONEY:
			self.assertEqual(rated.payload[field], inv.get(field), field)
		self.assertEqual(
			sorted(li["amount"] for li in rated.payload["items"]),
			sorted(li.amount for li in inv.items),
		)

	def test_rating_a_period_writes_nothing(self):
		self._segments()
		before = frappe.db.count("Invoice", {"team": TEAM})
		self.assertIsNotNone(invoicing.rate_team_period(TEAM, "2026-06-01", "2026-06-30"))
		self.assertEqual(frappe.db.count("Invoice", {"team": TEAM}), before)

	def test_rating_never_marks_a_commitment_breached(self):
		# mark_breached is the effect half. Reaching it from the rating half would let a
		# projection change real commitments.
		self._segments()
		from central.billing.catalog import commitments

		with patch.object(commitments, "mark_breached") as marked:
			invoicing.rate_team_period(TEAM, "2026-06-01", "2026-06-30")
			self.assertFalse(marked.called)
			invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-30")
			self.assertTrue(marked.called)

	def test_a_period_with_no_runtime_rates_to_nothing(self):
		self.assertIsNone(invoicing.rate_team_period(TEAM, "2026-06-01", "2026-06-30"))

	def test_a_future_period_rates_at_the_locked_rate(self):
		# Nothing has happened in the period yet; the open segment carries forward, which
		# is what lets a projection price a month that has not started.
		add_segment(self.sub, "Created", 3000, "2026-06-01 00:00:00")
		rated = invoicing.rate_team_period(TEAM, "2026-09-01", "2026-09-30")
		self.assertEqual(rated.payload["subtotal"], 3000.0)

	def test_subscription_rating_matches_its_draft(self):
		self._segments()
		rated = invoicing.rate_subscription_period(self.sub, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc(
			"Invoice", invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		)
		for field in self.MONEY:
			self.assertEqual(rated.payload[field], inv.get(field), field)


class TestProjectValidation(BillingTestBase):
	OTHER_TEAM = "team-invoice-other"

	def tearDown(self):
		frappe.db.delete("Project", {"team": self.OTHER_TEAM})
		frappe.db.commit()
		super().tearDown()

	def test_cannot_tag_another_teams_project(self):
		ensure_team(self.OTHER_TEAM)
		foreign = (
			frappe.get_doc({"doctype": "Project", "title": "Someone Else", "team": self.OTHER_TEAM})
			.insert()
			.name
		)

		doc = frappe.get_doc("Subscription", self.sub)
		doc.project = foreign
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_cannot_tag_a_disabled_project(self):
		project = (
			frappe.get_doc({"doctype": "Project", "title": "Archived", "team": TEAM, "enabled": 0})
			.insert()
			.name
		)

		doc = frappe.get_doc("Subscription", self.sub)
		doc.project = project
		with self.assertRaises(frappe.ValidationError):
			doc.save()

	def test_tagging_an_own_active_project_is_allowed(self):
		project = frappe.get_doc({"doctype": "Project", "title": "Customer X", "team": TEAM}).insert().name

		doc = frappe.get_doc("Subscription", self.sub)
		doc.project = project
		doc.save()

		self.assertEqual(frappe.db.get_value("Subscription", self.sub, "project"), project)


class TestProjectSpendingLimit(BillingTestBase):
	"""A Project's `spending_limit` caps the committed run-rate of the subscriptions
	tagged into it (`subscriptions.enforce_project_headroom`, via
	`Subscription.validate_project`). It blocks tagging a NEW server only — an
	already-tagged subscription is never un-tagged or stopped."""

	def _project(self, spending_limit=0):
		return (
			frappe.get_doc(
				{"doctype": "Project", "title": "Customer X", "team": TEAM, "spending_limit": spending_limit}
			)
			.insert()
			.name
		)

	def test_tagging_under_the_limit_succeeds(self):
		# PLAN's locked rate is 3200 INR/mo (DEFAULT_RATES) — comfortably under 5000.
		project = self._project(spending_limit=5000)

		doc = frappe.get_doc("Subscription", self.sub)
		doc.project = project
		doc.save()

		self.assertEqual(frappe.db.get_value("Subscription", self.sub, "project"), project)

	def test_tagging_over_the_limit_raises(self):
		project = self._project(spending_limit=1000)

		doc = frappe.get_doc("Subscription", self.sub)
		doc.project = project
		with self.assertRaises(frappe.ValidationError):
			doc.save()

		# The refused tag never landed.
		self.assertIsNone(frappe.db.get_value("Subscription", self.sub, "project"))

	def test_zero_spending_limit_is_unlimited(self):
		project = self._project(spending_limit=0)

		doc = frappe.get_doc("Subscription", self.sub)
		doc.project = project
		doc.save()  # no cap to exceed, regardless of the subscription's rate

		self.assertEqual(frappe.db.get_value("Subscription", self.sub, "project"), project)

	def test_lowering_the_limit_later_does_not_affect_already_tagged_subscriptions(self):
		project = self._project(spending_limit=5000)
		doc = frappe.get_doc("Subscription", self.sub)
		doc.project = project
		doc.save()

		# Lower the limit well below the already-tagged subscription's committed rate.
		frappe.db.set_value("Project", project, "spending_limit", 100)

		# Re-saving without changing the tag must not raise or un-tag it — the limit
		# only gates a NEW tag / a project change, never an untouched existing one.
		doc.reload()
		doc.save()
		self.assertEqual(frappe.db.get_value("Subscription", self.sub, "project"), project)
