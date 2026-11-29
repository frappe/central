# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

from central.billing.tests.utils import BillingTestCase, billing_settings


def level(figure, better, watch_at, act_at):
	return {"figure": figure, "better": better, "watch_at": watch_at, "act_at": act_at}


class TestFigureThresholds(BillingTestCase):
	def test_settings_refuse_levels_that_cannot_be_read(self):
		cases = {
			"act not past watch, higher": [level("Payment Success", "Higher", 85, 95)],
			"act not past watch, lower": [level("Overdue Invoices", "Lower", 5, 1)],
			"two rows for one figure": [
				level("Overdue Invoices", "Lower", 1, 5),
				level("Overdue Invoices", "Lower", 2, 6),
			],
		}
		for case, rows in cases.items():
			with self.subTest(case), self.assertRaises(frappe.ValidationError):
				with billing_settings(figure_thresholds=rows):
					pass
