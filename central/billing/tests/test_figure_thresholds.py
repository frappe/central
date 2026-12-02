# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

from central.billing.tests.utils import BillingTestCase, billing_settings


def level(figure, better, watch_at, act_at):
	return {"figure": figure, "better": better, "watch_at": watch_at, "act_at": act_at}


class TestFigureThresholds(BillingTestCase):
	def test_settings_refuse_levels_that_cannot_be_read(self):
		cases = {
			"act not past watch, higher": {"figure_thresholds": [level("Payment Success", "Higher", 85, 95)]},
			"act not past watch, lower": {"figure_thresholds": [level("Overdue Invoices", "Lower", 5, 1)]},
			"two rows for one figure": {
				"figure_thresholds": [
					level("Overdue Invoices", "Lower", 1, 5),
					level("Overdue Invoices", "Lower", 2, 6),
				]
			},
			"large segment not above medium": {"segment_medium_from": 5000, "segment_large_from": 5000},
		}
		for case, values in cases.items():
			with self.subTest(case), self.assertRaises(frappe.ValidationError):
				with billing_settings(**values):
					pass
