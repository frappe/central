# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.utils import get_first_day, getdate

from central.billing.doctype.customer_month import customer_month
from central.billing.report import _month_figures
from central.billing.tests.test_month_figures import CLUSTER, PLAN, invoice
from central.billing.tests.utils import (
	BillingTestCase,
	add_segment,
	billing_settings,
	complete_billing_profile,
	ensure_team,
	make_billing_subscription,
	make_plan,
)

GROWER = "team-growth-grower"
LEAVER = "team-growth-leaver"
PAUSER = "team-growth-pauser"
OCTOBER = "2026-10-01"


class TestCustomerMonth(BillingTestCase):
	def setUp(self):
		super().setUp()
		make_plan(PLAN)
		for team in (GROWER, LEAVER, PAUSER):
			ensure_team(team)
			complete_billing_profile(team)

	def subscription(self, team, name, *changes, enabled=1):
		subscription = make_billing_subscription(team, CLUSTER, PLAN, resource_id=f"growth-{name}")
		for change_type, rate, effective_at in changes:
			add_segment(subscription, change_type, rate, effective_at, plan=PLAN)
		frappe.db.set_value("Subscription", subscription, "enabled", enabled)

	def row(self, team, month=OCTOBER):
		return frappe.get_doc("Customer Month", {"team": team, "month": month})

	def test_a_month_splits_mrr_movement_into_new_servers_upgrades_and_churn(self):
		self.subscription(
			GROWER, "upgraded", ("Created", 1000, "2026-09-05"), ("Plan Changed", 1500, "2026-10-10")
		)
		self.subscription(GROWER, "added", ("Created", 400, "2026-10-12"))
		# Ordered but never provisioned: disabled with its segment still open.
		self.subscription(GROWER, "never-live", ("Created", 9000, "2026-10-14"), enabled=0)
		self.subscription(
			LEAVER, "cancelled", ("Created", 2000, "2026-09-03"), ("Cancelled", None, "2026-10-20")
		)
		self.subscription(PAUSER, "paused", ("Created", 800, "2026-09-01"), ("Paused", None, "2026-10-05"))

		with billing_settings(growth_minimum_mrr=1000, segment_medium_from=1500, segment_large_from=3000):
			customer_month.record_month_state(OCTOBER, at="2026-11-01")

		grower = self.row(GROWER)
		self.assertEqual((grower.mrr_last_month, grower.mrr, grower.movement), (1000, 1900, "Expansion"))
		self.assertEqual((grower.new_server_mrr, grower.upgrade_mrr), (400, 500))
		self.assertEqual((grower.segment, grower.subscriptions), ("Medium", 2))

		leaver = self.row(LEAVER)
		self.assertEqual(
			(leaver.movement, leaver.churn_reason, leaver.removed_server_mrr), ("Churned", "Cancelled", 2000)
		)
		self.assertTrue(leaver.is_counted_in_growth)

		pauser = self.row(PAUSER)
		self.assertEqual((pauser.churn_reason, pauser.segment), ("Paused", "Small"))
		self.assertFalse(pauser.is_counted_in_growth)

	def test_the_open_month_mrr_matches_the_mrr_figure(self):
		self.subscription(GROWER, "running", ("Created", 1200, "2026-10-01"))
		self.subscription(LEAVER, "never-live", ("Created", 700, "2026-10-01"), enabled=0)
		this_month = get_first_day(getdate())

		customer_month.record_month_state(this_month)

		recorded = frappe.get_all("Customer Month", filters={"month": this_month}, pluck="mrr")
		self.assertAlmostEqual(sum(recorded), _month_figures.mrr(_month_figures.internal_teams()), places=2)

	def test_money_updates_until_the_freeze_day_then_stays(self):
		invoice(GROWER, 1000, amount_paid=700, credit_applied=300)
		with patch.object(
			customer_month, "getdate", side_effect=lambda value=None: getdate(value or "2026-11-10")
		):
			customer_month.record_month_money(OCTOBER)
		invoice(LEAVER, 500, amount_paid=500)
		customer_month.record_month_money(OCTOBER)

		grower = self.row(GROWER)
		self.assertEqual((grower.billed, grower.cash_paid, grower.paid_by_free_credit), (1000, 700, 300))
		self.assertEqual(
			(grower.first_paid_month, grower.month_closed_on), (getdate(OCTOBER), getdate("2026-11-10"))
		)
		self.assertFalse(frappe.db.exists("Customer Month", {"team": LEAVER, "month": OCTOBER}))
