# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from frappe.utils import add_days, now_datetime

from central.billing.payments import first_payment_risk
from central.billing.payments.setup_lockout import SETUP_FAILED_EVENT
from central.billing.tests.utils import BillingTestCase, insert_bare_row, make_billing_team, make_user


class TestFirstPaymentsAtRisk(BillingTestCase):
	def _team_that_failed(self, days_ago):
		team = make_billing_team(make_user()).name
		insert_bare_row(
			"Billing Event",
			team=team,
			event_type=SETUP_FAILED_EVENT,
			occurred_at=add_days(now_datetime(), -days_ago),
			reason="card_declined",
		)
		return team

	def _listed(self):
		return {a["subject"] for a in first_payment_risk.first_payments_at_risk()}

	def test_a_team_near_the_end_of_its_window_is_listed(self):
		near_end = self._team_that_failed(days_ago=22)
		early, lost = self._team_that_failed(days_ago=5), self._team_that_failed(days_ago=35)

		listed = self._listed()

		self.assertIn(near_end, listed)
		self.assertNotIn(early, listed)
		self.assertNotIn(lost, listed)

	def test_a_team_that_recovered_or_is_ours_is_not_listed(self):
		fixed, internal = self._team_that_failed(days_ago=22), self._team_that_failed(days_ago=22)
		insert_bare_row("Payment Method", team=fixed, status="Active", validated_at=now_datetime())
		insert_bare_row("Billing Profile", name=internal, team=internal, is_internal=1)

		listed = self._listed()

		self.assertNotIn(fixed, listed)
		self.assertNotIn(internal, listed)
