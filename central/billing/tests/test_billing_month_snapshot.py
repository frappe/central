# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.utils import getdate

from central.billing.doctype.billing_month_snapshot import billing_month_snapshot as snapshots
from central.billing.report import _month_figures
from central.billing.tests.test_month_figures import OURS, PAYER, invoice
from central.billing.tests.utils import BillingTestCase, complete_billing_profile, ensure_team

OPEN_MONTH = "2026-10-01"
LATE = "team-snapshot-late"


class TestBillingMonthSnapshot(BillingTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete("Billing Month Snapshot", {"month": OPEN_MONTH})
		for team in (PAYER, OURS, LATE):
			ensure_team(team)
			complete_billing_profile(team)

	def record(self, today):
		with patch.object(snapshots, "getdate", side_effect=lambda value=None: getdate(value or today)):
			snapshots.record_month_figures(OPEN_MONTH)
		return frappe.get_doc("Billing Month Snapshot", OPEN_MONTH)

	def test_month_figures_update_until_the_freeze_day_then_stay(self):
		invoice(PAYER, 1000, amount_paid=700, credit_applied=300)
		first = self.record("2026-11-05")
		headline = _month_figures.month_figures(OPEN_MONTH)["headline"]
		self.assertEqual(
			(first.billed, first.cash_collected), (headline["billed"], headline["cash_collected"])
		)
		self.assertEqual((first.paid_by_free_credit, first.paying_customers), (300, 1))
		self.assertIsNone(first.month_closed_on)
		self.assertTrue(first.has_month_figures)

		invoice(OURS, 500, amount_paid=500)
		frozen = self.record("2026-11-10")
		self.assertEqual((frozen.billed, frozen.month_closed_on), (1500, getdate("2026-11-10")))

		invoice(LATE, 200, amount_paid=200)
		self.assertEqual(self.record("2026-11-12").billed, 1500)
