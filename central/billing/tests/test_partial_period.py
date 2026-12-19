# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from contextlib import contextmanager
from unittest.mock import patch

import frappe

from central.billing import settings
from central.billing.doctype.billing_run_team.billing_run_team import (
	BELOW_MINIMUM,
	FAILED,
	NOTHING_TO_BILL,
	record_outcome,
)
from central.billing.platform.invariants import check_no_day_billed_twice
from central.billing.revenue import credits, invoicing
from central.billing.revenue.invoicing import generate, run
from central.billing.revenue.invoicing.cut import cut_invoice
from central.billing.tests.accounting_fake import sync_mode
from central.billing.tests.test_billing import TEAM, BillingTestBase
from central.billing.tests.test_charges import stub_adapter
from central.billing.tests.utils import add_segment, give_team_a_card

CUT_DAY = "2026-06-18 10:00:00"


class TestPartialPeriod(BillingTestBase):
	"""An invoice can bill part of a month, and no day is billed twice."""

	def setUp(self):
		super().setUp()
		add_segment(self.sub, "Created", 3000, "2026-06-01 00:00:00")

	@contextmanager
	def billing_profile(self, **values):
		"""Change the team's billing profile for the block. tearDown commits, so the old values go back first."""
		old = frappe.db.get_value("Billing Profile", TEAM, list(values), as_dict=True)
		frappe.db.set_value("Billing Profile", TEAM, values)
		try:
			yield
		finally:
			frappe.db.set_value("Billing Profile", TEAM, old)

	def test_part_of_a_month_bills_its_days_and_a_cross_month_period_is_refused(self):
		first = frappe.get_doc("Invoice", invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-16"))
		self.assertEqual(first.subtotal, round(16 * 3000 / 30, 2))

		with self.assertRaises(frappe.ValidationError):
			invoicing.generate_team_invoice(TEAM, "2026-06-20", "2026-07-05")

	def test_the_month_end_invoice_starts_after_the_last_billed_day(self):
		first = invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-16")
		rest = frappe.get_doc("Invoice", invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-30"))

		self.assertEqual(str(rest.period_start), "2026-06-17")
		self.assertEqual(rest.subtotal, round(14 * 3000 / 30, 2))
		self.assertEqual(frappe.db.get_value("Invoice", first, "subtotal") + rest.subtotal, 3000)

	def test_a_retry_after_a_deadlock_starts_after_a_cut_made_meanwhile(self):
		real = generate._generate_team_invoice

		def cut_then_deadlock(team, period_start, period_end, issue_below_minimum):
			generate._generate_team_invoice.side_effect = real
			real(team, "2026-06-01", "2026-06-16")
			raise frappe.QueryDeadlockError("Deadlock found")

		# The rollback is skipped, so the cut stays as if another worker committed it.
		with (
			patch.object(generate, "_generate_team_invoice", side_effect=cut_then_deadlock),
			patch.object(frappe.db, "rollback"),
		):
			rest = frappe.get_doc(
				"Invoice", invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-30")
			)

		self.assertEqual(str(rest.period_start), "2026-06-17")

	def test_an_operator_cut_bills_up_to_today_at_any_total_and_charges_today(self):
		credits.purchase(TEAM, 400, "INR")
		give_team_a_card(TEAM)

		with (
			self.billing_profile(payment_day=25),
			self.freeze_time(CUT_DAY),
			patch.object(settings, "minimum_invoice_amount", return_value=10_000),
			stub_adapter(),
		):
			cut = frappe.get_doc("Invoice", cut_invoice(TEAM, "address change")["invoice"])
			with self.assertRaises(frappe.ValidationError):
				cut_invoice(TEAM, "again")

		self.assertEqual((str(cut.period_start), str(cut.period_end)), ("2026-06-01", "2026-06-18"))
		self.assertEqual((cut.subtotal, cut.credit_applied, cut.expected_collection), (1800, 400, 1400))
		# Charged on the day of the cut, not on the team's payment day.
		self.assertEqual(str(cut.payment_date), "2026-06-18")
		self.assertTrue(
			frappe.db.exists(
				"Billing Event",
				{"subject": cut.name, "event_type": "Invoice Cut", "reason": "address change"},
			)
		)

	def test_a_second_cut_that_gets_the_issued_invoice_of_the_first_is_refused(self):
		credits.purchase(TEAM, 1800, "INR")
		with self.freeze_time(CUT_DAY):
			cut = cut_invoice(TEAM, "address change")["invoice"]
			before = frappe.get_doc("Invoice", cut).as_dict()
			# A cut at the same moment passes this check before the first commits, and gets its invoice.
			with (
				patch("central.billing.revenue.invoicing.cut._refuse_billed_day"),
				self.assertRaises(frappe.ValidationError) as refusal,
			):
				cut_invoice(TEAM, "again")

		self.assertIn("Nothing is cut", str(refusal.exception))
		self.assertEqual(frappe.get_doc("Invoice", cut).as_dict(), before)
		self.assertEqual(frappe.db.count("Billing Event", {"subject": cut, "event_type": "Invoice Cut"}), 1)
		cut_comments = {"reference_name": cut, "content": ["like", "Cut by an operator%"]}
		self.assertEqual(frappe.db.count("Comment", cut_comments), 1)

	def test_a_cut_that_would_be_held_is_refused_and_makes_nothing(self):
		unchecked_gstin = {"gstin": "27AAPFU0939F1ZV", "gst_status": None}
		# Sync mode, the billing details, what the refusal names, and the jobs it queues at once.
		holds = (
			("Off", {"city": ""}, "city", []),
			("Automatic", {"profile_id": None}, "accounting system", []),
			("Manual", unchecked_gstin, "GSTIN", ["central.billing.revenue.gst_status.refresh"]),
		)
		for mode, details, named, jobs in holds:
			with self.subTest(named=named), self.billing_profile(**details):
				with (
					self.freeze_time(CUT_DAY),
					sync_mode(mode),
					patch("frappe.enqueue") as enqueue,
					self.assertRaises(frappe.ValidationError) as refusal,
				):
					cut_invoice(TEAM, "address change")

				self.assertIn(named, str(refusal.exception))
				self.assert_nothing_cut()
				# A job queued at the commit would go with the rollback of the refusal.
				queued = [
					c.args[0] for c in enqueue.call_args_list if not c.kwargs.get("enqueue_after_commit")
				]
				self.assertEqual(queued, jobs)

	def test_a_cut_that_opens_held_after_the_check_is_refused_and_makes_nothing(self):
		# A deadlock retry reads a new snapshot, so the hold can start after the check before the draft.
		frappe.db.savepoint("cut")
		with (
			self.freeze_time(CUT_DAY),
			patch("central.billing.revenue.invoicing.cut.get_hold_reason", return_value=None),
			patch("central.billing.revenue.invoicing.lifecycle._hold_reason", return_value="Billing Details"),
			self.assertRaises(frappe.ValidationError),
		):
			cut_invoice(TEAM, "address change")
		frappe.db.rollback(save_point="cut")

		self.assert_nothing_cut()

	def test_a_cut_without_a_payment_method_is_refused_unless_credits_pay_all_of_it(self):
		credits.purchase(TEAM, 400, "INR")
		frappe.db.savepoint("cut")
		with self.freeze_time(CUT_DAY), self.assertRaises(frappe.ValidationError) as refusal:
			cut_invoice(TEAM, "address change")
		# As the request does. A commit inside the cut would lose the savepoint and fail here.
		frappe.db.rollback(save_point="cut")

		self.assertIn(frappe.utils.fmt_money(1400, currency="INR"), str(refusal.exception))
		self.assert_nothing_cut()

		credits.purchase(TEAM, 1400, "INR")
		with self.freeze_time(CUT_DAY):
			self.assertEqual(cut_invoice(TEAM, "address change")["status"], "Paid")

	def test_a_cut_released_later_is_charged_on_the_day_it_opens(self):
		# A held cut, or one issued again after a cancel, waits as a draft until a release or the run opens it.
		cut = invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-16", issue_below_minimum=True)

		with self.billing_profile(payment_day=8), self.freeze_time("2026-07-03 10:00:00"):
			run.settle_held_drafts(TEAM)

		# Not on the team's payment day, the 8th.
		self.assertEqual(str(frappe.db.get_value("Invoice", cut, "payment_date")), "2026-07-03")

	def assert_nothing_cut(self):
		self.assertFalse(frappe.db.exists("Invoice", {"team": TEAM}))
		self.assertFalse(frappe.db.exists("Credit Ledger Entry", {"team": TEAM, "entry_type": "Debit"}))
		self.assertFalse(frappe.db.exists("Billing Run Team", {"team": TEAM, "period_end": "2026-06-18"}))

	def test_a_reissued_cut_is_issued_below_the_minimum(self):
		cut = invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-16", issue_below_minimum=True)

		with patch.object(settings, "minimum_invoice_amount", return_value=10_000):
			reissued = invoicing.reissue_invoice(cut, reason="wrong address")

		self.assertIsNotNone(reissued)

	def test_a_cut_on_the_last_day_cancelled_before_the_run_leaves_nothing_to_bill(self):
		cut = invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-30", issue_below_minimum=True)
		invoicing.cancel_invoice(cut, reason="test")

		# The cut is not before the month end, so its days stay forgiven and the run bills none of them.
		self.assertIsNone(invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-30"))
		self.assertEqual(
			frappe.db.get_value("Billing Run Team", {"team": TEAM, "period_end": "2026-06-30"}, "outcome"),
			NOTHING_TO_BILL,
		)

	def test_a_cut_cancelled_after_the_month_run_keeps_its_days_unless_the_run_failed(self):
		# A run that skipped the month below the minimum drafted it. A failed run drafts it again.
		for outcome, expected in ((BELOW_MINIMUM, (1, "2026-06-17")), (FAILED, (0, "2026-06-01"))):
			with self.subTest(outcome=outcome):
				frappe.db.savepoint("cut_after_run")
				cut = invoicing.generate_team_invoice(
					TEAM, "2026-06-01", "2026-06-16", issue_below_minimum=True
				)
				record_outcome(TEAM, "2026-06-30", outcome)
				invoicing.cancel_invoice(cut, reason="test")
				forgiven = frappe.db.get_value("Invoice", cut, "days_forgiven")
				start = generate.first_unbilled_day(TEAM, "2026-06-01", "2026-06-30")
				frappe.db.rollback(save_point="cut_after_run")

				self.assertEqual((forgiven, str(start)), expected)

	def test_a_cut_cancelled_before_a_forgiven_later_cut_keeps_its_days(self):
		first = invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-10", issue_below_minimum=True)
		second = invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-16", issue_below_minimum=True)
		invoicing.cancel_invoice(second, reason="test", give_days_back=False)
		invoicing.cancel_invoice(first, reason="test")

		# The month-end invoice starts after the forgiven second cut, so it would never bill days the first gave back.
		self.assertEqual(frappe.db.get_value("Invoice", first, "days_forgiven"), 1)

	def test_a_forgiven_day_refuses_a_cut_and_an_overlapping_invoice(self):
		cut = invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-16", issue_below_minimum=True)
		invoicing.cancel_invoice(cut, reason="test", give_days_back=False)

		with self.freeze_time("2026-06-16 10:00:00"), self.assertRaises(frappe.ValidationError):
			cut_invoice(TEAM, "again")
		with self.assertRaises(frappe.ValidationError):
			invoicing.generate_team_invoice(TEAM, "2026-06-10", "2026-06-20")

	def test_an_invoice_sharing_days_with_a_live_one_is_refused_and_audited(self):
		invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-16")
		with self.assertRaises(frappe.ValidationError):
			invoicing.generate_team_invoice(TEAM, "2026-06-10", "2026-06-20")

		# An overlap that predates the check is what the audit reports.
		overlap = frappe.copy_doc(frappe.get_last_doc("Invoice", {"team": TEAM}))
		overlap.period_start, overlap.period_end = "2026-06-10", "2026-06-20"
		overlap.set_period_key()
		overlap.db_insert()
		found = [v for v in check_no_day_billed_twice() if v.team == TEAM]
		self.assertEqual(len(found), 1)
