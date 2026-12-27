# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.utils import get_first_day, getdate

from central.billing.doctype.customer_month import customer_month
from central.billing.report import _month_figures, _mrr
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
MARCH = "2026-03-01"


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

	def test_a_month_splits_the_run_rate_into_new_servers_upgrades_and_churn(self):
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

		with billing_settings(growth_minimum_mrr=1000):
			customer_month.record_month_state(OCTOBER, at="2026-11-01")

		grower = self.row(GROWER)
		self.assertEqual((grower.run_rate_last_month, grower.run_rate), (1000, 1900))
		self.assertEqual((grower.new_server_mrr, grower.upgrade_mrr), (400, 500))
		self.assertEqual(grower.subscriptions, 2)

		leaver = self.row(LEAVER)
		self.assertEqual((leaver.run_rate, leaver.removed_server_mrr), (0, 2000))

	def test_mrr_moves_with_money_paid_and_churn_names_why_it_stopped(self):
		self.subscription(GROWER, "running", ("Created", 2000, "2026-09-01"))
		self.subscription(
			LEAVER, "cancelled", ("Created", 2000, "2026-09-01"), ("Cancelled", None, "2026-10-20")
		)
		self.subscription(PAUSER, "paused", ("Created", 800, "2026-09-01"), ("Paused", None, "2026-10-05"))
		september = {"period_start": "2026-09-01", "period_end": "2026-09-30"}
		invoice(GROWER, 1000, credit_applied=1000, **september)
		invoice(GROWER, 1000, amount_paid=500, credit_applied=500)
		invoice(LEAVER, 1000, amount_paid=1000, **september)
		invoice(PAUSER, 1000, amount_paid=1000, **september)

		with billing_settings(growth_minimum_mrr=1000):
			customer_month.record_month_state(OCTOBER, at="2026-11-01")

		grower = self.row(GROWER)
		self.assertEqual((grower.mrr_last_month, grower.mrr, grower.movement), (0, 1000, "New"))
		self.assertEqual((grower.payer_state, grower.segment), (_mrr.PAYING, "Small"))

		leaver = self.row(LEAVER)
		self.assertEqual((leaver.movement, leaver.churn_reason), ("Churned", "Cancelled"))
		self.assertTrue(leaver.is_counted_in_growth)

		pauser = self.row(PAUSER)
		self.assertEqual((pauser.churn_reason, pauser.segment), ("Paused", "Small"))
		self.assertFalse(pauser.is_counted_in_growth)

	def test_customer_size_follows_the_plan_prices_customers_buy(self):
		from central.billing.report._customer_growth import customer_size, size_limits

		rates = {"a": {"s1": 500, "s2": 500}, "b": {"s3": 2000}, "c": {"s4": 8000}, "ours": {"s5": 90000}}
		limits = size_limits(rates, internal={"ours"})

		self.assertEqual(limits, (2000, 8000))
		self.assertEqual(
			[customer_size(rate, limits) for rate in (1000, 2000, 8000, 0)],
			["Small", "Medium", "Large", None],
		)
		self.assertEqual(customer_size(9000, size_limits({"a": {"s1": 500}}, set())), "Small")

	def test_the_open_month_matches_the_mrr_figure(self):
		self.subscription(GROWER, "running", ("Created", 1200, "2026-10-01"))
		self.subscription(LEAVER, "never-live", ("Created", 700, "2026-10-01"), enabled=0)
		invoice(GROWER, 1000, amount_paid=1000)
		this_month = get_first_day(getdate())

		customer_month.record_month_state(this_month)

		recorded = frappe.get_all("Customer Month", filters={"month": this_month}, fields=["mrr", "run_rate"])
		figure = _mrr.mrr_now(_month_figures.internal_teams())
		self.assertAlmostEqual(sum(row.mrr for row in recorded), figure["mrr"], places=2)
		self.assertAlmostEqual(sum(row.run_rate for row in recorded), figure["run_rate"], places=2)

	def test_money_updates_until_the_freeze_day_then_stays(self):
		invoice(GROWER, 1000, amount_paid=700, credit_applied=300)
		with patch.object(
			customer_month, "getdate", side_effect=lambda value=None: getdate(value or "2026-11-10")
		):
			customer_month.record_closed_month(OCTOBER)
		invoice(LEAVER, 500, amount_paid=500)
		customer_month.record_closed_month(OCTOBER)

		grower = self.row(GROWER)
		self.assertEqual((grower.billed, grower.cash_paid, grower.paid_by_free_credit), (1000, 700, 300))
		self.assertEqual(
			(grower.first_paid_month, grower.month_closed_on), (getdate(OCTOBER), getdate("2026-11-10"))
		)
		self.assertFalse(frappe.db.exists("Customer Month", {"team": LEAVER, "month": OCTOBER}))

	def test_a_cut_and_the_month_end_invoice_both_count_in_their_month(self):
		invoice(GROWER, 300, credit_applied=300, period_start=MARCH, period_end="2026-03-12")
		invoice(GROWER, 700, amount_paid=700, period_start="2026-03-13", period_end="2026-03-31")

		customer_month.record_closed_month(MARCH)

		grower = self.row(GROWER, MARCH)
		self.assertEqual((grower.billed, grower.cash_paid, grower.paid_by_free_credit), (1000, 700, 300))
		self.assertEqual(grower.first_paid_month, getdate(MARCH))

	def test_last_month_mrr_is_recorded_again_from_its_own_invoice_until_the_freeze(self):
		self.subscription(GROWER, "running", ("Created", 2000, "2026-09-01"))
		invoice(GROWER, 1000, amount_paid=500, credit_applied=500)
		# A newer invoice, not yet paid, must not change last month's MRR.
		invoice(GROWER, 1000, status="Outstanding", period_start="2026-11-01", period_end="2026-11-30")

		with patch.object(
			customer_month, "getdate", side_effect=lambda value=None: getdate(value or "2026-11-05")
		):
			customer_month.record_closed_month(OCTOBER)

		grower = self.row(GROWER)
		self.assertEqual((grower.run_rate, grower.mrr, grower.payer_state), (2000, 1000, _mrr.PAYING))
		self.assertFalse(grower.month_closed_on)
