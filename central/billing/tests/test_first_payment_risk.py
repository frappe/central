# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from frappe.utils import add_days, now_datetime

from central.billing.payments import first_payment_risk
from central.billing.payments.setup_lockout import SETUP_FAILED_EVENT
from central.billing.tests.utils import BillingTestCase, insert_bare_row, make_billing_team, make_user


def days_ago(days):
	return add_days(now_datetime(), -days)


def paid_invoice(team, paid_at, amount_paid=100):
	insert_bare_row(
		"Invoice", team=team, status="Paid", invoice_type="Billable", amount_paid=amount_paid, paid_at=paid_at
	)


class TestFirstPaymentsAtRisk(BillingTestCase):
	def _team_that_failed(self, days):
		team = make_billing_team(make_user()).name
		insert_bare_row(
			"Billing Event",
			team=team,
			subject_doctype="Payment Method",
			event_type=SETUP_FAILED_EVENT,
			occurred_at=days_ago(days),
			reason="card_declined",
		)
		return team

	def _listed(self):
		return {a["subject"] for a in first_payment_risk.first_payments_at_risk()}

	def test_a_team_whose_first_failure_is_near_the_end_of_its_window_is_listed(self):
		near_end = self._team_that_failed(22)
		early, lost = self._team_that_failed(5), self._team_that_failed(35)
		insert_bare_row("Payment Attempt", team=lost, status="Failed", creation=days_ago(22))
		# A failed attempt counts from when it completed, not from when it started.
		attempt_failed = make_billing_team(make_user()).name
		insert_bare_row(
			"Payment Attempt",
			team=attempt_failed,
			status="Failed",
			creation=days_ago(35),
			completed_at=days_ago(22),
		)

		listed = self._listed()

		self.assertTrue({near_end, attempt_failed} <= listed)
		self.assertFalse({early, lost} & listed)

	def test_a_team_that_paid_fixed_or_is_ours_is_not_listed(self):
		cases = {
			"validated method": lambda team: insert_bare_row(
				"Payment Method", team=team, validated_at=days_ago(1)
			),
			"paid invoice": lambda team: paid_invoice(team, paid_at=days_ago(1)),
			"paid before the failure": lambda team: paid_invoice(team, paid_at=days_ago(40)),
			"paid-in credit": lambda team: insert_bare_row(
				"Credit Ledger Entry", team=team, entry_type="Credit", paid_in=1, creation=days_ago(1)
			),
			"internal": lambda team: insert_bare_row("Billing Profile", name=team, team=team, is_internal=1),
		}
		for case, settle in cases.items():
			with self.subTest(case):
				team = self._team_that_failed(22)
				settle(team)
				self.assertNotIn(team, self._listed())

	def test_an_invoice_paid_with_no_money_is_not_a_recovery(self):
		team = self._team_that_failed(22)
		paid_invoice(team, paid_at=days_ago(1), amount_paid=0)

		self.assertIn(team, self._listed())
