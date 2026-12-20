# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.utils import add_months, get_first_day, getdate

from central.billing.report.customer_growth import customer_growth
from central.billing.report.customer_lifetime import customer_lifetime
from central.billing.tests.test_month_figures import invoice
from central.billing.tests.utils import BillingTestCase, complete_billing_profile, ensure_team

KEPT = "team-report-kept"
GREW = "team-report-grew"
LEFT = "team-report-left"
TINY = "team-report-tiny"
OCTOBER = "2026-10-01"


def customer_month(team, month=OCTOBER, **values):
	frappe.get_doc({"doctype": "Customer Month", "team": team, "month": month, **values}).insert(
		ignore_permissions=True
	)


class TestCustomerReports(BillingTestCase):
	def setUp(self):
		super().setUp()
		frappe.db.delete("Customer Month", {"team": ["in", [KEPT, GREW, LEFT, TINY]]})
		for team in (KEPT, GREW, LEFT, TINY):
			ensure_team(team)
			complete_billing_profile(team)

	def test_growth_retention_counts_only_teams_that_had_mrr_and_reach_the_minimum(self):
		customer_month(KEPT, mrr=5000, mrr_last_month=5000, movement="Flat")
		customer_month(GREW, mrr=3000, mrr_last_month=2000, movement="Expansion", upgrade_mrr=1000)
		customer_month(LEFT, mrr=0, mrr_last_month=3000, movement="Churned", churn_reason="Cancelled")
		customer_month(TINY, mrr=900, mrr_last_month=100, movement="Expansion")

		_columns, rows, message, chart, summary = customer_growth.execute({"month": OCTOBER})

		cards = {card["label"]: card["value"] for card in summary}
		# (5000 + 3000 + 0) / (5000 + 2000 + 3000); the team below the minimum stays out.
		self.assertEqual(cards["Net Revenue Retention"], 80.0)
		self.assertEqual(cards["Churned Customers"], 1)
		self.assertEqual(rows[0]["team"], LEFT)
		self.assertIn("October 2026", message)
		self.assertEqual(chart["data"]["datasets"][0]["values"][1], 1000)

	def test_lifetime_sums_every_month_and_reads_the_state_now(self):
		this_month = get_first_day(getdate())
		customer_month(KEPT, billed=1000, cash_paid=1000, cost=1500, first_paid_month=OCTOBER)
		customer_month(KEPT, month=add_months(OCTOBER, -1), billed=1000, cost=200)
		customer_month(KEPT, month=this_month, mrr=1000, subscriptions=2)
		invoice(KEPT, 1000, amount_paid=1000, due_date="2026-11-05", paid_at="2026-11-09 10:00:00")

		_columns, rows, _message, _chart, _summary = customer_lifetime.execute({"team": KEPT})

		(row,) = rows
		self.assertEqual((row["billed"], row["cost"], row["profit"]), (2000, 1700, 300))
		self.assertEqual((row["months_paying"], row["first_paid_month"]), (1, getdate(OCTOBER)))
		self.assertEqual((row["mrr"], row["subscriptions"], row["average_days_late"]), (1000, 2, 4))

	def test_days_late_leave_out_a_fully_waived_invoice(self):
		customer_month(KEPT, billed=1000, cash_paid=1000)
		invoice(KEPT, 1000, amount_paid=1000, due_date="2026-11-05", paid_at="2026-11-09 10:00:00")
		# A waiver that covers the whole invoice leaves 0, paid on the day it opens.
		invoice(
			KEPT,
			0,
			period_start="2026-09-01",
			period_end="2026-09-30",
			due_date="2026-10-05",
			paid_at="2026-10-05 10:00:00",
		)

		_columns, rows, _message, _chart, _summary = customer_lifetime.execute({"team": KEPT})

		self.assertEqual(rows[0]["average_days_late"], 4)
