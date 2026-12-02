# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.utils import add_days, getdate, today

from central.billing.report.credit_book import credit_book
from central.billing.revenue import credits
from central.billing.tests.utils import BillingTestCase, complete_billing_profile, ensure_team

GRANTED = "team-credit-book-granted"
BOUGHT = "team-credit-book-bought"
OURS = "team-credit-book-ours"


def top_up(team, amount):
	credits._book_entry(team, "Credit", amount, "INR", reference_type="Top-up", extra={"paid_in": 1})


class TestCreditBook(BillingTestCase):
	def setUp(self):
		super().setUp()
		for team in (GRANTED, BOUGHT, OURS):
			ensure_team(team)
			complete_billing_profile(team)
		frappe.db.set_value("Billing Profile", OURS, {"is_internal": 1, "internal_reason": "Ours"})

	def test_each_wallet_splits_into_bought_free_and_expiring_credit(self):
		top_up(GRANTED, 500)
		credits.grant_promotional_credits(GRANTED, 300, "INR", expires_on=add_days(today(), 20))
		credits.grant_promotional_credits(GRANTED, 200, "INR", expires_on=add_days(today(), 50))
		# A bill spends the credit that expires first.
		credits.apply_credit(GRANTED, 100, "INR")
		top_up(BOUGHT, 100)
		top_up(OURS, 100)

		_columns, rows, _message, _chart, summary = credit_book.execute({})
		by_team = {row["team"]: row for row in rows}

		granted = by_team[GRANTED]
		self.assertEqual((granted["bought_left"], granted["free_left"]), (500, 400))
		self.assertEqual(
			(granted["free_expiring_in_30_days"], granted["free_expiring_in_60_days"]), (200, 400)
		)
		self.assertEqual(granted["next_expiry"], getdate(add_days(today(), 20)))
		self.assertNotIn(OURS, by_team)
		cards = {card["label"]: card["value"] for card in summary}
		self.assertEqual(
			cards["Free Expiring in 30 Days (INR)"], sum(r["free_expiring_in_30_days"] for r in rows)
		)

		_columns, rows, *_rest = credit_book.execute({"expiring_only": 1, "include_internal": 1})
		teams = {row["team"] for row in rows}
		self.assertIn(GRANTED, teams)
		self.assertFalse(teams & {BOUGHT, OURS})
