# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe
from frappe.utils import add_months, get_first_day, getdate

from central.billing.api.admin.revenue import get_money_update
from central.billing.report.money_update import money_update
from central.billing.tests.utils import BillingTestCase, billing_settings, ensure_team

MAY = "2020-05-01"
APRIL = "2020-04-01"
NEW = "team-money-update-new"
LEFT = "team-money-update-left"


def snapshot(month, **values):
	frappe.get_doc({"doctype": "Billing Month Snapshot", "month": month, **values}).insert(
		ignore_permissions=True
	)


def customer_month(team, **values):
	frappe.get_doc({"doctype": "Customer Month", "team": team, "month": MAY, **values}).insert(
		ignore_permissions=True
	)


def level(figure, better, watch_at, act_at):
	return {"figure": figure, "better": better, "watch_at": watch_at, "act_at": act_at}


class TestMoneyUpdate(BillingTestCase):
	def test_a_frozen_month_lists_act_before_watch_and_names_the_movers(self):
		snapshot(APRIL, has_month_figures=1, has_month_end_state=1, billed=1000, cash_collected=900, mrr=800)
		snapshot(
			MAY,
			month_closed_on="2020-06-10",
			has_month_figures=1,
			has_month_end_state=1,
			billed=48200,
			cash_collected=6272,
			mrr=64003,
			payment_success_percent=0,
			free_expiring_share_percent=60,
			actual_margin=-306398,
			overdue_invoices=0,
		)
		for team, title in ((NEW, "Acme Labs"), (LEFT, "Old Co")):
			ensure_team(team)
			frappe.db.set_value("Team", team, "team_name", title)
		customer_month(NEW, movement="New", mrr=8000)
		customer_month(LEFT, movement="Churned", churn_reason="Cancelled", mrr=0, mrr_last_month=500)

		levels = [
			level("Payment Success", "Higher", 95, 85),
			level("Profit or Loss per Month", "Higher", 0, -200000),
			level("Overdue Invoices", "Lower", 1, 5),
			level("Free Credit Expiring in 30 Days (Share)", "Lower", 50, 80),
		]
		with billing_settings(figure_thresholds=levels):
			text = money_update(MAY)

		self.assertIn("Closed on 10 June 2020.", text)
		self.assertIn("(April: ₹ 1,000 and ₹ 900)", text)
		attention = text.split("## Needs attention")[1].split("##")[0]
		self.assertLess(attention.index("**Act** Profit or Loss"), attention.index("**Watch** Free Credit"))
		# No payment attempts in May: a stored 0% is no figure, not a month where every payment failed.
		self.assertNotIn("Payment Success", attention)
		self.assertNotIn("Overdue", attention)
		self.assertIn("1 new, 1 churned (Cancelled 1)", text)
		self.assertIn("Largest new: Acme Labs ₹ 8,000", text)
		self.assertIn("Largest losses: Old Co ₹ -500", text)

	def test_refuses_a_month_with_no_update_and_a_caller_who_is_not_an_operator(self):
		this_month = get_first_day(getdate())
		for case, month in (("current month", this_month), ("no figures", add_months(this_month, -120))):
			with self.subTest(case), self.assertRaises(frappe.ValidationError):
				money_update(month)

		frappe.set_user("Guest")
		try:
			with self.assertRaises(frappe.PermissionError):
				get_money_update(MAY)
		finally:
			frappe.set_user("Administrator")
