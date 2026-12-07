# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""An operator settles one issued invoice now (#234)."""

from unittest.mock import patch

import frappe

from central.billing.payments import operator_settle
from central.billing.revenue import credits
from central.billing.tests.test_charges import TEAM, ChargeTestBase, stub_adapter


class TestOperatorSettle(ChargeTestBase):
	def test_charges_the_chosen_method_now_and_records_who_and_why(self):
		invoice = self._open_invoice()

		with stub_adapter() as adapter:
			result = operator_settle.settle(invoice, self.method, "Team is leaving")

		self.assertTrue(result["charged"])
		adapter.charge.assert_called_once()
		self.assertEqual(frappe.db.count("Payment Attempt", {"invoice": invoice}), 1)
		event = frappe.get_last_doc(
			"Billing Event", {"subject": invoice, "event_type": "Settled by Operator"}
		)
		self.assertEqual(event.reason, "Team is leaving")

	def test_a_second_settle_while_the_charge_is_in_flight_is_refused(self):
		invoice = self._open_invoice()
		with stub_adapter():
			operator_settle.settle(invoice, self.method, "First try")

			with self.assertRaises(frappe.ValidationError):
				operator_settle.settle(invoice, self.method, "Second try")

	def test_a_method_that_cannot_be_charged_now_is_refused(self):
		invoice = self._open_invoice()
		cases = {
			"over the silent limit": ("can_charge_silently", False, False),
			"owes the pre-debit notice": ("can_charge_silently", True, True),
		}
		for case, (attribute, silent, notice_required) in cases.items():
			with (
				self.subTest(case),
				stub_adapter() as adapter,
				patch("central.billing.payments.emandate.is_notice_required", return_value=notice_required),
			):
				getattr(adapter, attribute).return_value = silent
				options = operator_settle.get_settle_options(invoice)
				with self.assertRaises(frappe.ValidationError):
					operator_settle.settle(invoice, self.method, "Try anyway")

				self.assertFalse(options["methods"][0]["is_chargeable"])
				adapter.charge.assert_not_called()

	def test_the_wallet_pays_the_invoice_when_it_covers_it(self):
		invoice = self._open_invoice(total=1000)
		credits.grant_promotional_credits(TEAM, 1500, "INR")

		result = operator_settle.settle(invoice, operator_settle.WALLET, "Paid from credit")

		self.assertEqual(result["status"], "Paid")
		self.assertEqual(frappe.db.get_value("Invoice", invoice, "status"), "Paid")
