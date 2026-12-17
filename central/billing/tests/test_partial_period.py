# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

from central.billing.platform.invariants import check_no_day_billed_twice
from central.billing.revenue import invoicing
from central.billing.tests.test_billing import TEAM, BillingTestBase
from central.billing.tests.utils import add_segment


class TestPartialPeriod(BillingTestBase):
	"""An invoice can bill part of a month, and no day is billed twice."""

	def setUp(self):
		super().setUp()
		add_segment(self.sub, "Created", 3000, "2026-06-01 00:00:00")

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
