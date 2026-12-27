# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""An invoice cut before the month ends bills the usage days up to the cut; the month-end invoice bills the rest."""

from unittest.mock import patch

import frappe

from central.billing.payments import corrections
from central.billing.revenue import usage_fold, usage_recount
from central.billing.revenue.invoicing.lifecycle import cancel_invoice, reissue_invoice
from central.billing.revenue.rollup_updates import correct_terms
from central.billing.tests.test_bundled_buckets import SERVER, STORAGE_PLAN, TEAM
from central.billing.tests.test_usage_month_invoicing import StorageMonthsFixture
from central.billing.tests.utils import BillingTestCase
from central.patches.v0_0 import mark_forgiven_invoice_days

CUT = ("2026-06-01", "2026-06-15")
MONTH_END = ("2026-06-01", "2026-06-30")
JULY = ("2026-07-01", "2026-07-31")
# The server's storage over a whole uncut June: 60 GB over its daily bundle at 2.5 a GB-month.
SERVER_MONTH = 150.0


class TestUsageInParts(StorageMonthsFixture, BillingTestCase):
	def setUp(self):
		self.set_up_storage_months()
		# Locked terms, so the team bucket's plan includes 20 GB a month; the backup bucket has a 40 GB bundle each day.
		frappe.db.set_value("Plan Category", "Remote Storage", "pricing_mode", "Grandfathered")
		frappe.db.set_value(
			"Plan Includes", {"parent": STORAGE_PLAN, "resource_type": "Storage"}, "quantity", 20
		)

	def read_days(self, first: int, last: int) -> None:
		for day in range(first, last + 1):
			self.read(f"2026-06-{day:02d}", 100)
			self.read_team_bucket(f"2026-06-{day:02d}", 30)

	def test_each_part_bills_its_days_and_the_monthly_allowance_is_used_in_order(self):
		self.read_days(1, 15)
		cut = self.storage_amounts(CUT)
		self.read_days(16, 30)
		month_end = self.storage_amounts(MONTH_END)

		# Backup bucket: 60 GB over its bundle for 15 of 30 days in each part, at 2.5 a GB-month.
		# Team bucket: 15 GB-months in each part; the first uses 15 of its 20 GB, the second bills 10 above 5.
		self.assertEqual(cut, {SERVER: 75.0})
		self.assertEqual(month_end, {SERVER: 75.0, self.team_subject: 25.0})
		self.assertEqual(self.rated_parts(self.team_subject), [(1, 15.0, 20.0), (16, 15.0, 5.0)])

	def test_a_reading_of_a_cut_day_that_lands_after_the_cut_bills_on_the_next_part(self):
		self.read_days(1, 14)
		cut = self.storage_amounts(CUT)
		self.read_days(15, 30)
		month_end = self.storage_amounts(MONTH_END)

		# 14 days of 60 GB over the bundle on the cut, then 16 days, the late 15th with them.
		self.assertEqual((cut[SERVER], month_end[SERVER]), (70.0, 80.0))
		cut_invoice, end_invoice = self.invoices()
		self.assertEqual(self.billed_days(cut_invoice), list(range(1, 15)))
		self.assertEqual(self.billed_days(end_invoice), list(range(15, 31)))

	def test_a_cut_reissued_before_the_month_end_bills_each_day_once(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		self.read_days(16, 30)
		# The hourly recount rates the later part before the cut is reissued.
		usage_recount.recount_month(self.subscription, "Storage", "2026-06-01")
		self.assertTrue(self.later_parts(invoice=["is", "not set"]))

		reissued = reissue_invoice(self.invoices()[0], reason="test")
		self.storage_amounts(MONTH_END)

		self.assert_each_day_billed_once(reissued)
		self.assertFalse(self.later_parts(invoice=["is", "not set"]))

	def test_a_cut_reissued_after_the_month_end_bills_only_its_own_days_again(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		self.read_days(16, 30)
		self.storage_amounts(MONTH_END)
		month_end_part = self.later_parts()

		reissued = reissue_invoice(self.invoices()[0], reason="test")

		self.assert_each_day_billed_once(reissued)
		self.assertEqual(self.later_parts(), month_end_part)
		# The two parts of the team bucket together use the monthly allowance of 20 GB once.
		self.assertLessEqual(sum(part[2] for part in self.rated_parts(self.team_subject)), 20)

	def test_a_draft_that_ends_on_a_day_a_cut_billed_counts_no_part(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)

		counted = usage_recount.recount_month(
			self.subscription, "Storage", "2026-06-01", drafting=True, through="2026-06-10"
		)

		self.assertIsNone(counted)
		self.assertFalse(self.later_parts())

	def test_a_plan_change_after_the_cut_keeps_the_allowance_of_the_month(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		frappe.db.set_value(
			"Plan Includes", {"parent": STORAGE_PLAN, "resource_type": "Storage"}, "quantity", 0
		)
		self.read_days(16, 30)
		self.storage_amounts(MONTH_END)

		reissued = reissue_invoice(self.invoices()[0], reason="test")

		# Both parts and the reissue use the 20 GB the month was first rated with, not the plan's 0 GB now.
		self.assert_each_day_billed_once(reissued)
		self.assertEqual(self.rated_parts(self.team_subject), [(1, 15.0, 15.0), (16, 15.0, 5.0)])

	def test_an_allowance_correction_covers_every_part_of_the_month(self):
		self.read_days(1, 15)
		usage_recount.recount_month(self.team_bucket.subscription, "Storage", "2026-06-01")
		rated = frappe.db.get_value(
			"Usage Month", {"resource_id": self.team_subject, "counted_at": ["is", "set"]}
		)
		correct_terms(rated, allowance=0, reason="test")
		self.storage_amounts(CUT)
		self.read_days(16, 30)
		self.storage_amounts(MONTH_END)

		# The month-end part gets none of the plan's 20 GB, because the operator set the month to 0 GB.
		self.assertEqual(self.rated_parts(self.team_subject), [(1, 15.0, 0.0), (16, 15.0, 0.0)])

	def test_a_rate_correction_covers_every_part_and_outlives_a_reissued_cut(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		self.read_days(16, 30)
		# The hourly recount rates the later part, and the operator corrects its rate.
		usage_recount.recount_month(self.subscription, "Storage", "2026-06-01")
		correct_terms(self.later_parts(invoice=["is", "not set"])[0].name, rate=5, reason="test")

		reissue_invoice(self.invoices()[0], reason="test")
		self.storage_amounts(MONTH_END)

		# Each part bills 60 GB over the bundle for 15 of 30 days at the corrected 5 a GB-month.
		amounts = [
			frappe.db.get_value(
				"Invoice Line Item",
				{"parent": invoice, "subscription_resource": SERVER, "resource_type": "Storage"},
				"amount",
			)
			for invoice in self.invoices()
		]
		self.assertEqual(amounts, [150.0, 150.0])

	def test_a_folded_straggler_rollup_keeps_an_allowance_the_operator_corrected(self):
		self.read_days(1, 15)
		usage_recount.recount_month(self.team_bucket.subscription, "Storage", "2026-06-01")
		rated = frappe.db.get_value(
			"Usage Month", {"resource_id": self.team_subject, "counted_at": ["is", "set"]}
		)
		correct_terms(rated, allowance=0, reason="test")
		carrier = frappe.db.get_value(
			"Usage Month",
			rated,
			["name", "invoice", "terms_corrected", "resource_id", "cluster", "currency", "locked_rate"],
			as_dict=True,
		)
		# An older worker's rollup for the month still carries the plan's 20 GB.
		straggler = frappe._dict(
			carrier,
			quantity=45,
			locked_allowance=20,
			rate_date=None,
			idempotency_key="straggler",
			modified=frappe.utils.now_datetime(),
		)

		usage_fold._fold_rollup(straggler, carrier)

		kept = frappe.db.get_value(
			"Usage Month", rated, ["locked_allowance", "month_allowance"], as_dict=True
		)
		self.assertEqual((kept.locked_allowance, kept.month_allowance), (0, 0))

	def test_a_correction_of_an_unused_cut_part_also_lowers_the_rated_later_part(self):
		for day in range(1, 16):
			self.read(f"2026-06-{day:02d}", 100)
			self.read_team_bucket(f"2026-06-{day:02d}", 0)
		self.storage_amounts(CUT)
		self.read_days(16, 30)
		# The hourly recount rates the later part with the plan's 20 GB before the operator corrects the month.
		usage_recount.recount_month(self.team_bucket.subscription, "Storage", "2026-06-01")
		cut_part = frappe.db.get_value(
			"Usage Month", {"resource_id": self.team_subject, "from_day": 1, "counted_at": ["is", "set"]}
		)
		correct_terms(cut_part, allowance=5, reason="test")

		# The month-end part bills 10 GB-months above the corrected 5 GB, at 2.5 a GB-month.
		self.assertEqual(self.storage_amounts(MONTH_END)[self.team_subject], 25.0)

	def test_a_correction_of_the_cut_replaces_the_daily_bundle_of_the_rated_later_part(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		self.read_days(16, 30)
		# The hourly recount rates the later part with its own daily bundle before the operator corrects the month.
		usage_recount.recount_month(self.subscription, "Storage", "2026-06-01")
		cut_part = frappe.db.get_value(
			"Usage Month", {"resource_id": SERVER, "from_day": 1, "counted_at": ["is", "set"]}
		)
		correct_terms(cut_part, allowance=30, reason="test")

		# The cut used its 20 GB-month bundle, so the month-end part bills 40 GB-months above the 10 left, at 2.5.
		self.assertEqual(self.storage_amounts(MONTH_END)[SERVER], 100.0)

	def test_a_correction_of_a_later_part_gives_it_only_what_the_cut_left(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		self.read_days(16, 30)
		usage_recount.recount_month(self.team_bucket.subscription, "Storage", "2026-06-01")
		later_part = frappe.db.get_value(
			"Usage Month", {"resource_id": self.team_subject, "from_day": 16, "counted_at": ["is", "set"]}
		)
		correct_terms(later_part, allowance=18, reason="test")
		self.storage_amounts(MONTH_END)

		# The cut used 15 GB of the corrected 18 GB, so the month-end part gets the 3 GB left.
		self.assertEqual(self.rated_parts(self.team_subject), [(1, 15.0, 20.0), (16, 15.0, 3.0)])

	def test_a_cancelled_cut_gives_its_days_to_the_month_end_invoice(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		cancel_invoice(self.invoices()[0], reason="test")
		self.read_days(16, 30)

		self.assertEqual(self.storage_amounts(MONTH_END)[SERVER], SERVER_MONTH)
		self.assertEqual(self.billed_days(self.invoices()[0]), list(range(1, 31)))

	def test_a_refunded_cut_gives_its_days_to_the_month_end_invoice(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		cut = self.invoices()[0]
		frappe.db.set_value("Invoice", cut, "status", "Paid")
		with patch.object(corrections, "enqueue_steps"):
			corrections.cancel_and_refund(cut, "test")
		self.read_days(16, 30)

		self.assertEqual(self.storage_amounts(MONTH_END)[SERVER], SERVER_MONTH)

	def test_a_cut_lost_to_a_dispute_keeps_its_days_off_the_month_end_invoice(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		cut = self.invoices()[0]
		frappe.db.set_value("Invoice", cut, "status", "Paid")
		with patch.object(corrections, "enqueue_steps"):
			corrections.cancel_and_refund(cut, "test", dispute={"id": "dp_test", "payment_id": "pi_test"})
		self.read_days(16, 30)

		month_end = self.storage_amounts(MONTH_END)

		# Neither the plan price nor the usage of the forgiven 1st to 15th is billed again.
		(end_invoice,) = self.invoices()
		self.assertEqual(self.plan_period(end_invoice), ("2026-06-16", 15))
		self.assertEqual(month_end[SERVER], 75.0)
		self.assertEqual(self.billed_days(cut), list(range(1, 16)))

	def test_a_cut_cancelled_before_a_later_cut_keeps_its_days_when_the_later_one_gives_them_back(self):
		self.read_days(1, 8)
		self.storage_amounts(("2026-06-01", "2026-06-08"))
		self.read_days(9, 15)
		self.storage_amounts(CUT)
		first, second = self.invoices()
		# The live second cut keeps the days of the first. Nothing bills after the second, so it gives its days back.
		cancel_invoice(first, reason="test")
		cancel_invoice(second, reason="test")
		self.read_days(16, 30)

		month_end = self.storage_amounts(MONTH_END)

		(end_invoice,) = self.invoices()
		self.assertEqual(self.plan_period(end_invoice), ("2026-06-09", 22))
		self.assertEqual(month_end[SERVER], 110.0)
		self.assertEqual(self.billed_days(end_invoice), list(range(9, 31)))

	def test_invoices_of_a_billed_month_cancelled_later_keep_their_days_off_the_next_invoice(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		self.read_days(16, 30)
		self.storage_amounts(MONTH_END)
		cut, month_end = self.invoices()
		cancel_invoice(cut, reason="test")
		cancel_invoice(month_end, reason="test")
		for day in range(1, 32):
			self.read(f"2026-07-{day:02d}", 100)

		# July bills only its own 31 days of 60 GB over the bundle, not the forgiven days of June.
		self.assertEqual(self.storage_amounts(JULY), {SERVER: SERVER_MONTH})
		self.assertEqual(self.billed_days(cut), list(range(1, 16)))
		self.assertEqual(self.billed_days(month_end), list(range(16, 31)))
		self.assertEqual([part.invoice for part in self.later_parts()], [month_end])

	def test_patch_marks_a_cancelled_invoice_whose_usage_stays_billed_unless_a_live_invoice_bills_it(self):
		self.read_days(1, 15)
		self.storage_amounts(CUT)
		released = self.invoices()[0]
		cancel_invoice(released, reason="test")
		self.storage_amounts(MONTH_END)
		(kept,) = self.invoices()
		cancel_invoice(kept, reason="test")
		for day in range(1, 32):
			self.read(f"2026-07-{day:02d}", 100)
		self.storage_amounts(JULY)
		(overlapped,) = self.invoices()
		# Before the field a plain cancel set no mark, so a live invoice could bill the same period again.
		cancel_invoice(overlapped, reason="test")
		frappe.db.set_value("Invoice", overlapped, "days_forgiven", 0)
		self.storage_amounts(JULY)
		# The invoices as they were before the field.
		frappe.db.set_value("Invoice", {"name": ["in", [released, kept]]}, "days_forgiven", 0)

		mark_forgiven_invoice_days.execute()

		self.assertEqual(frappe.get_all("Invoice", {"team": TEAM, "days_forgiven": 1}, pluck="name"), [kept])

	def assert_each_day_billed_once(self, cut_invoice: str) -> None:
		cut, month_end = self.invoices()
		self.assertEqual(cut, cut_invoice)
		self.assertEqual(self.billed_days(cut), list(range(1, 16)))
		self.assertEqual(self.billed_days(month_end), list(range(16, 31)))
		amounts = frappe.get_all(
			"Invoice Line Item",
			filters={"parent": ["in", [cut, month_end]], "resource_type": "Storage"},
			fields=["subscription_resource", "amount"],
		)
		totals = {}
		for line in amounts:
			totals[line.subscription_resource] = totals.get(line.subscription_resource, 0) + line.amount
		self.assertEqual(totals, {SERVER: SERVER_MONTH, self.team_subject: 25.0})

	def plan_period(self, invoice: str) -> tuple[str, int]:
		"""The first day of the invoice and the days the plan price of the server bills on it."""
		days = frappe.db.get_value(
			"Invoice Line Item",
			{"parent": invoice, "subscription_resource": SERVER, "resource_type": "bundle"},
			"days",
		)
		return str(frappe.db.get_value("Invoice", invoice, "period_start")), days

	def later_parts(self, **filters) -> list:
		return frappe.get_all(
			"Usage Month",
			filters={"resource_id": SERVER, "from_day": 16, **filters},
			fields=["name", "invoice"],
		)

	def rated_parts(self, subject: str) -> list[tuple]:
		rows = frappe.get_all(
			"Usage Month",
			filters={"resource_id": subject, "counted_at": ["is", "set"], "invoice": ["is", "set"]},
			fields=["from_day", "quantity", "locked_allowance"],
			order_by="from_day asc",
		)
		return [(row.from_day, frappe.utils.flt(row.quantity, 2), row.locked_allowance) for row in rows]

	def invoices(self) -> list[str]:
		return frappe.get_all(
			"Invoice",
			filters={"team": TEAM, "status": ["!=", "Cancelled"]},
			pluck="name",
			order_by="period_start",
		)

	def billed_days(self, invoice: str) -> list[int]:
		slots = frappe.get_all(
			"Usage Month",
			filters={"resource_id": SERVER, "from_day": 1, "month": "2026-06-01"},
			pluck="slots",
			limit=1,
		)
		return sorted(
			int(day) for day, slot in frappe.parse_json(slots[0]).items() if slot.get("invoice") == invoice
		)
