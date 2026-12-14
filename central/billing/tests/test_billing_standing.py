# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

from central.billing.api.dashboard import get_billing_standing
from central.billing.tests.utils import BillingTestCase, make_billing_team, make_user


class TestBillingStanding(BillingTestCase):
	"""The app-wide banner's feed: overdue invoices, and invoices held for billing details."""

	def setUp(self):
		self.payer = make_user()
		self.team = make_billing_team(self.payer, role="Billing").name
		self.developer = make_user()
		team = frappe.get_doc("Team", self.team)
		team.append("members", {"user": self.developer, "role": "Developer", "status": "Active"})
		team.save(ignore_permissions=True)
		self.addCleanup(frappe.set_user, "Administrator")

	def _invoice(self, month: int, **values) -> None:
		start = frappe.utils.getdate(f"2026-{month:02d}-01")
		frappe.get_doc(
			{
				"doctype": "Invoice",
				"team": self.team,
				"invoice_type": "Billable",
				"period_start": start,
				"period_end": frappe.utils.get_last_day(start),
				"currency": "INR",
				"total": 1000,
				"expected_collection": 1000,
				**values,
			}
		).insert(ignore_permissions=True)

	def test_a_paid_up_team_shows_nothing(self):
		self._invoice(9, status="Paid", due_date="2026-10-08", amount_paid=1000)

		frappe.set_user(self.payer)
		self.assertEqual(
			get_billing_standing(self.team).model_dump(exclude_unset=True), {"overdue": None, "held": None}
		)

	def test_overdue_and_held_invoices_show_their_amounts_to_billing_only(self):
		self._invoice(9, status="Overdue", due_date="2026-10-08", suspends_on="2026-10-15")
		self._invoice(10, status="Overdue", due_date="2026-11-08", suspends_on="2026-11-15")
		self._invoice(11, status="Outstanding", hold_reason="Billing Details", expected_collection=250)
		# A hold that is Central's to fix is not the customer's to act on.
		self._invoice(8, status="Outstanding", hold_reason="GSTIN Check")

		frappe.set_user(self.payer)
		standing = get_billing_standing(self.team)
		self.assertEqual(
			standing.overdue.model_dump(exclude_unset=True),
			{
				"count": 2,
				"amount": 2000,
				"currency": "INR",
				"suspends_on": frappe.utils.getdate("2026-10-15"),
			},
		)
		self.assertEqual(
			standing.held.model_dump(exclude_unset=True),
			{"count": 1, "amount": 250, "currency": "INR", "suspends_on": None},
		)

		frappe.set_user(self.developer)
		standing = get_billing_standing(self.team)
		self.assertEqual((standing.overdue.count, standing.overdue.amount), (2, None))
		self.assertIsNone(standing.held.currency)

	def test_a_user_outside_the_team_is_refused(self):
		frappe.set_user(make_user())
		with self.assertRaises(frappe.PermissionError):
			get_billing_standing(self.team)
