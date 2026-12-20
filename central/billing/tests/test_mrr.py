# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

from central.billing.report import _mrr
from central.billing.tests.test_month_figures import CLUSTER, PLAN, invoice
from central.billing.tests.utils import (
	BillingTestCase,
	add_segment,
	complete_billing_profile,
	ensure_team,
	give_team_a_card,
	make_billing_subscription,
	make_plan,
)

PAYING = "team-mrr-paying"
OWING = "team-mrr-owing"
CARD_ONLY = "team-mrr-card-only"
FREE = "team-mrr-free"


class TestMRR(BillingTestCase):
	def setUp(self):
		super().setUp()
		make_plan(PLAN)
		for team in (PAYING, OWING, CARD_ONLY, FREE):
			ensure_team(team)
			complete_billing_profile(team)
			subscription = make_billing_subscription(team, CLUSTER, PLAN, resource_id=f"mrr-{team}")
			add_segment(subscription, "Created", 1000, "2026-09-01 00:00:00", plan=PLAN)
			frappe.db.set_value("Subscription", subscription, "enabled", 1)

	def test_each_team_takes_its_payer_state_from_its_latest_invoice(self):
		invoice(PAYING, 1000, amount_paid=300, credit_applied=700)
		# A later waived invoice tells nothing about how the team pays.
		invoice(PAYING, 500, status="Waived", period_start="2026-11-01", period_end="2026-11-30")
		invoice(OWING, 1000, status="Overdue", due_date="2026-11-05")
		give_team_a_card(CARD_ONLY)
		invoice(CARD_ONLY, 1000, credit_applied=1000)
		invoice(FREE, 1000, credit_applied=1000)

		payers = _mrr.payer_states({PAYING, OWING, CARD_ONLY, FREE})

		self.assertEqual(payers[PAYING], _mrr.Payer(_mrr.PAYING, 0.3))
		self.assertEqual(payers[OWING], _mrr.Payer(_mrr.OWING, 0.0))
		self.assertEqual(payers[CARD_ONLY], _mrr.Payer(_mrr.NOT_CHARGED_YET, 0.0))
		self.assertEqual(payers[FREE], _mrr.Payer(_mrr.FREE_CREDIT_ONLY, 0.0))

	def test_the_money_share_counts_the_cut_and_the_month_end_invoice(self):
		invoice(PAYING, 6000, credit_applied=6000, period_end="2026-10-19")
		invoice(PAYING, 4000, amount_paid=4000, period_start="2026-10-20")

		self.assertEqual(_mrr.payer_states({PAYING})[PAYING], _mrr.Payer(_mrr.PAYING, 0.4))

	def test_an_overdue_cut_makes_the_team_owing_next_to_a_paid_month_end_invoice(self):
		invoice(OWING, 6000, status="Overdue", due_date="2026-10-24", period_end="2026-10-19")
		invoice(OWING, 4000, amount_paid=4000, period_start="2026-10-20")

		self.assertEqual(_mrr.payer_states({OWING})[OWING], _mrr.Payer(_mrr.OWING, 0.0))

	def test_mrr_counts_money_only_and_the_payer_states_add_up_to_the_run_rate(self):
		before = _mrr.mrr_now(set())
		invoice(PAYING, 1000, amount_paid=300, credit_applied=700)

		after = _mrr.mrr_now(set())

		self.assertEqual(after["mrr"] - before["mrr"], 300)
		self.assertEqual(after["run_rate"], before["run_rate"])
		by_state = sum(after[_mrr.state_field("run_rate", state)] for state in _mrr.PAYER_STATES)
		self.assertAlmostEqual(by_state, after["run_rate"], places=2)
		self.assertEqual(_mrr.mrr_now({PAYING})["mrr"], before["mrr"])
