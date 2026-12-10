# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.utils import add_days, now_datetime

from central.billing.payments import first_payment_risk
from central.billing.payments.setup_lockout import SETUP_FAILED_EVENT
from central.billing.report import status_figures
from central.billing.tests.utils import BillingTestCase, billing_settings, make_billing_team, make_user


def level(figure, better, watch_at, act_at):
	return {"figure": figure, "better": better, "watch_at": watch_at, "act_at": act_at}


def insert(doctype, **values):
	"""A bare row: these checks read the stored fields only, so no controller runs."""
	doc = frappe.get_doc({"doctype": doctype, "name": frappe.generate_hash(10), **values})
	doc.db_insert()
	return doc.name


class TestFiguresAtAct(BillingTestCase):
	def test_only_a_figure_at_its_act_level_is_an_alert(self):
		levels = [
			level("Payment Success", "Higher", 95, 85),
			level("Overdue Invoices", "Lower", 1, 5),
			level("Failed Invoices", "Lower", 1, 3),
		]
		values = {"Payment Success": 57.1, "Overdue Invoices": 2, "Failed Invoices": None}

		with billing_settings(figure_thresholds=levels):
			with patch.object(status_figures, "get_figure_values", return_value=values):
				alerts = status_figures.figures_at_act()

		self.assertEqual([a["subject"] for a in alerts], ["Payment Success"])
		self.assertIn("Failed Payments", alerts[0]["detail"])

	def test_payment_success_counts_settled_attempts_of_the_last_30_days(self):
		old = add_days(now_datetime(), -40)
		for status, creation in (("Captured", None), ("Failed", None), ("Initiated", None), ("Failed", old)):
			insert("Payment Attempt", status=status, creation=creation or now_datetime())

		self.assertEqual(status_figures.get_figure_values()["Payment Success"], 50)


class TestFirstPaymentsAtRisk(BillingTestCase):
	def _team_that_failed(self, days_ago):
		team = make_billing_team(make_user()).name
		insert(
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
		insert("Payment Method", team=fixed, status="Active", validated_at=now_datetime())
		insert("Billing Profile", name=internal, team=internal, is_internal=1)

		listed = self._listed()

		self.assertNotIn(fixed, listed)
		self.assertNotIn(internal, listed)
