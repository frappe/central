# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.utils import add_days, add_months, get_first_day, get_last_day, now_datetime

from central.billing.report import status_figures
from central.billing.tests.utils import BillingTestCase, billing_settings, insert_bare_row


def level(figure, better, watch_at, act_at):
	return {"figure": figure, "better": better, "watch_at": watch_at, "act_at": act_at}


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
		since = [">=", add_days(now_datetime(), -status_figures.PAYMENT_SUCCESS_DAYS)]
		captured, failed = (
			frappe.db.count("Payment Attempt", {"status": status, "creation": since})
			for status in ("Captured", "Failed")
		)
		old = add_days(now_datetime(), -40)
		for status, creation in (("Captured", None), ("Failed", None), ("Initiated", None), ("Failed", old)):
			insert_bare_row("Payment Attempt", status=status, creation=creation or now_datetime())

		# The test adds one Captured and one Failed attempt inside the window.
		expected = 100 * (captured + 1) / (captured + failed + 2)
		self.assertAlmostEqual(status_figures.get_figure_values()["Payment Success"], expected)

	def test_failed_invoices_count_only_the_last_closed_month(self):
		last_month_end = get_last_day(add_months(get_first_day(now_datetime()), -1))
		before = status_figures.get_figure_values()["Failed Invoices"]
		for period_end, outcome in (
			(last_month_end, "Failed"),
			(last_month_end, "Invoiced"),
			(get_last_day(add_months(last_month_end, -1)), "Failed"),
		):
			insert_bare_row("Billing Run Team", period_end=period_end, outcome=outcome)

		self.assertEqual(status_figures.get_figure_values()["Failed Invoices"], before + 1)

	def test_profit_or_loss_has_no_value_before_the_first_month_end(self):
		self.assertIsNone(status_figures._profit_or_loss(None))
