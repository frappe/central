# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""An operator's adjustment charges a team on its next invoice, and every cancel of that invoice gives it back."""

import frappe

from central.billing.doctype.billing_adjustment import billing_adjustment
from central.billing.payments import corrections
from central.billing.revenue import invoicing
from central.billing.revenue.invoicing.lifecycle import cancel_invoice, reissue_invoice
from central.billing.tests.test_billing import CLUSTER, PLAN, TEAM, BillingTestBase
from central.billing.tests.test_corrections import TEAM as PAID_TEAM
from central.billing.tests.test_corrections import CorrectionsTestCase
from central.billing.tests.test_usage_month_invoicing import JULY_PERIOD, JUNE_PERIOD
from central.billing.tests.utils import add_segment, make_billing_subscription, make_user

OTHER_TEAM = "team-adjustment-other"


def adjust(against_invoice, amount=250, team=TEAM):
	return frappe.get_doc(
		{
			"doctype": "Billing Adjustment",
			"team": team,
			"against_invoice": against_invoice,
			"amount": amount,
			"note": "AI usage of 12 June billed at the wrong rate",
		}
	).insert()


def adjustment_lines(invoice):
	return [
		(line.amount, line.description)
		for line in frappe.get_doc("Invoice", invoice).items
		if line.resource_type == billing_adjustment.ADJUSTMENT
	]


class TestBillingAdjustment(BillingTestBase):
	"""The server runs from June at 3000 a month. An adjustment of 250 is against the June invoice."""

	def setUp(self):
		super().setUp()
		add_segment(self.sub, "Created", 3000, "2026-06-01 00:00:00")
		self.june = invoicing.generate_team_invoice(TEAM, *JUNE_PERIOD)
		self.adjustment = adjust(self.june)

	def tearDown(self):
		for team in (TEAM, OTHER_TEAM):
			frappe.db.delete("Billing Adjustment", {"team": team})
		super().tearDown()

	def status(self):
		return frappe.db.get_value("Billing Adjustment", self.adjustment.name, ["status", "invoice"])

	def test_the_next_invoice_bills_it_once_as_its_own_line(self):
		july = invoicing.generate_team_invoice(TEAM, *JULY_PERIOD)

		[(amount, description)] = adjustment_lines(july)
		self.assertEqual(amount, 250)
		self.assertIn(self.june, description)
		self.assertIn("AI Usage", description)
		self.assertEqual(self.status(), ("Billed", july))
		self.assertEqual(self.adjustment.currency, frappe.db.get_value("Invoice", self.june, "currency"))

	def test_a_cancel_reopens_it_and_a_reissue_bills_it_again(self):
		july = invoicing.generate_team_invoice(TEAM, *JULY_PERIOD)

		reissued = reissue_invoice(july, reason="test")

		self.assertEqual(len(adjustment_lines(reissued)), 1)
		self.assertEqual(self.status(), ("Billed", reissued))

	def test_a_cancel_that_forgives_the_days_still_gives_it_back(self):
		july = invoicing.generate_team_invoice(TEAM, *JULY_PERIOD)

		cancel_invoice(july, reason="test", give_days_back=False)

		self.assertEqual(self.status(), ("Open", None))

	def test_a_cancelled_adjustment_is_never_billed(self):
		self.adjustment.cancel_adjustment()

		july = invoicing.generate_team_invoice(TEAM, *JULY_PERIOD)

		self.assertEqual(adjustment_lines(july), [])
		with self.assertRaises(frappe.ValidationError):
			frappe.get_doc("Billing Adjustment", self.adjustment.name).cancel_adjustment()

	def test_only_an_operator_cancels_it(self):
		frappe.set_user(make_user("adjustment.member@example.test"))
		self.addCleanup(frappe.set_user, "Administrator")

		with self.assertRaises(frappe.PermissionError):
			self.adjustment.cancel_adjustment()

	def test_an_insert_always_starts_open(self):
		july = invoicing.generate_team_invoice(TEAM, *JULY_PERIOD)
		adjustment = frappe.get_doc(
			{
				"doctype": "Billing Adjustment",
				"team": TEAM,
				"against_invoice": self.june,
				"amount": 100,
				"note": "x",
				"status": "Billed",
				"invoice": july,
			}
		).insert()

		self.assertEqual((adjustment.status, adjustment.invoice), ("Open", None))

	def test_a_saved_adjustment_cannot_be_changed_or_deleted(self):
		self.adjustment.amount = 1

		with self.assertRaises(frappe.PermissionError):
			self.adjustment.save()
		with self.assertRaises(frappe.PermissionError):
			frappe.delete_doc("Billing Adjustment", self.adjustment.name)

	def test_it_refuses_a_credit_and_another_teams_invoice(self):
		make_billing_subscription(OTHER_TEAM, CLUSTER, PLAN)
		cases = {
			"zero amount": lambda: adjust(self.june, amount=0),
			"negative amount": lambda: adjust(self.june, amount=-50),
			"other team": lambda: adjust(self.june, team=OTHER_TEAM),
		}
		for case, insert in cases.items():
			with self.subTest(case), self.assertRaises(frappe.ValidationError):
				insert()


class TestCancelAndRefundReopensAdjustment(CorrectionsTestCase):
	def test_a_cancel_and_refund_gives_the_adjustment_back(self):
		invoice = self._paid_invoice()
		adjustment = adjust(invoice, team=PAID_TEAM)
		billing_adjustment.bill([adjustment.name], invoice)

		corrections.cancel_and_refund(invoice, "customer asked")

		self.assertEqual(
			frappe.db.get_value("Billing Adjustment", adjustment.name, ["status", "invoice"]), ("Open", None)
		)
