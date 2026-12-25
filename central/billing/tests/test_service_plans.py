# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""A service plan with a price and no server bills like any subscription (ADR 0031)."""

from datetime import timedelta

import frappe

from central.billing.api.dashboard._shared import _describe_line
from central.billing.catalog import subscriptions
from central.billing.payments import settlement
from central.billing.revenue import credits
from central.billing.revenue.invoicing.generate import generate_team_invoice
from central.billing.revenue.invoicing.lines import team_line_items
from central.billing.revenue.usage_ledger import utc_day_start
from central.billing.tests.utils import (
	BillingTestCase,
	add_segment,
	make_billing_subscription,
	make_plan,
	set_team_tier,
)

TEAM = "service-plan-team"
CLUSTER = "service-plan-cluster"
MONTH_START, MONTH_END = "2026-06-01", "2026-06-30"
# The moment the UTC month ends, and an instant inside the month, in site time.
UTC_MONTH_END = utc_day_start("2026-07-01")
IN_MONTH = utc_day_start("2026-06-10")
MONTHLY_CATEGORY = "Test Monthly Service Plans"
BY_TIME_CATEGORY = "Test Service Plans By Time"
METERED_CATEGORY = "Test Metered Service"
# A plan must declare what it includes. A service plan includes its service's allowance.
INCLUDES = [{"resource_type": "Disk", "quantity": 10, "unit": "GB"}]


def make_category(name, billing_type="Fixed", billing_interval="", **values):
	return frappe.get_doc(
		{
			"doctype": "Plan Category",
			"category_name": name,
			"billing_type": billing_type,
			"billing_interval": billing_interval,
			"is_active": 1,
			**values,
		}
	).insert(ignore_permissions=True)


class ServicePlanCase(BillingTestCase):
	def setUp(self):
		make_category(MONTHLY_CATEGORY, billing_interval="Monthly", is_outside_spending_limit=1)
		make_category(BY_TIME_CATEGORY)
		make_category(METERED_CATEGORY, billing_type="Metered", billing_interval="Monthly")
		self.ai_20 = make_plan("svc-ai-20", category=MONTHLY_CATEGORY, includes=INCLUDES)
		self.ai_40 = make_plan("svc-ai-40", category=MONTHLY_CATEGORY, includes=INCLUDES)

	def service_subscription(self, plan, subject="svc-subject"):
		"""A subscription with no server, snapshot or public IP, as a service plan has."""
		sub = make_billing_subscription(TEAM, CLUSTER, plan)
		frappe.db.set_value(
			"Subscription", sub, {"server_id": None, "service_subject": subject, "enabled": 1}
		)
		return sub

	def plan_lines(self):
		return team_line_items(TEAM, MONTH_START, MONTH_END)


class TestMonthlyServicePlan(ServicePlanCase):
	def test_the_plan_held_at_month_end_bills_its_full_price_once(self):
		sub = self.service_subscription(self.ai_20)
		add_segment(sub, "Created", 20, IN_MONTH, plan=self.ai_20)

		(line,) = self.plan_lines()

		self.assertEqual(
			(line["plan"], line["amount"], line["unit"], line["cluster"], line["days"]),
			(self.ai_20, 20, "month", None, None),
		)
		self.assertEqual(line["subscription_resource"], "svc-subject")
		self.assertEqual(
			(line["period_from"], line["period_to"]), (utc_day_start(MONTH_START), UTC_MONTH_END)
		)

	def test_a_price_locked_in_another_currency_is_not_invoiced(self):
		sub = self.service_subscription(self.ai_20)
		add_segment(sub, "Created", 20, IN_MONTH, plan=self.ai_20, currency="USD")

		with self.assertRaisesRegex(frappe.ValidationError, "svc-subject \\(USD\\)"):
			generate_team_invoice(TEAM, MONTH_START, MONTH_END)

	def test_a_change_in_the_month_bills_the_plan_held_at_its_end(self):
		cases = {
			"bigger plan on the 10th": ("Plan Changed", IN_MONTH, [(self.ai_40, 40)]),
			"cancelled from the next month": ("Cancelled", UTC_MONTH_END, [(self.ai_20, 20)]),
			"cancelled in the month": ("Cancelled", IN_MONTH, []),
			"bigger plan from the next month": ("Plan Changed", UTC_MONTH_END, [(self.ai_20, 20)]),
		}
		for case, (change_type, effective_at, expected) in cases.items():
			with self.subTest(case):
				frappe.db.delete("Subscription", {"team": TEAM})
				sub = self.service_subscription(self.ai_20)
				add_segment(sub, "Created", 20, IN_MONTH - timedelta(days=5), plan=self.ai_20)
				add_segment(sub, change_type, 40, effective_at, plan=self.ai_40)

				lines = self.plan_lines()

				self.assertEqual([(line["plan"], line["amount"]) for line in lines], expected)

	def test_each_part_of_a_cut_month_bills_its_days_of_the_plan_held_at_its_end(self):
		sub = self.service_subscription(self.ai_20)
		add_segment(sub, "Created", 20, IN_MONTH - timedelta(days=5), plan=self.ai_20)
		add_segment(sub, "Plan Changed", 40, utc_day_start("2026-06-20"), plan=self.ai_40)

		(cut,) = team_line_items(TEAM, MONTH_START, "2026-06-15")
		(rest,) = team_line_items(TEAM, "2026-06-16", MONTH_END)

		# 15 of 30 days of the plan held at the cut, then 15 of 30 days of the plan held at month end.
		self.assertEqual((cut["plan"], cut["days"], cut["amount"]), (self.ai_20, 15, 10))
		self.assertEqual((rest["plan"], rest["days"], rest["amount"]), (self.ai_40, 15, 20))
		self.assertEqual(
			(rest["period_from"], rest["period_to"]), (utc_day_start("2026-06-16"), UTC_MONTH_END)
		)


class TestOtherServicePlans(ServicePlanCase):
	def test_a_fixed_plan_by_time_bills_the_days_it_ran(self):
		plan = make_plan("svc-by-time", category=BY_TIME_CATEGORY, includes=INCLUDES)
		sub = self.service_subscription(plan)
		add_segment(sub, "Created", 30, "2026-06-16 00:00:00", plan=plan)

		lines = self.plan_lines()

		# From the 16th to the 30th: 15 of 30 days of a 30 a month plan.
		self.assertEqual([(line["unit"], line["days"], line["amount"]) for line in lines], [("day", 15, 15)])
		self.assertTrue(all(line["subscription_resource"] == "svc-subject" for line in lines))

	def test_a_server_whose_cluster_is_not_known_gets_no_line(self):
		sub = make_billing_subscription(TEAM, CLUSTER, self.ai_20)
		frappe.db.set_value("Subscription", sub, {"server_id": "vm-without-cluster", "service_subject": None})
		add_segment(sub, "Created", 20, IN_MONTH, plan=self.ai_20)

		self.assertEqual(self.plan_lines(), [])

	def test_a_service_plan_line_names_the_plan_and_no_server(self):
		frappe.db.set_value("Plan", self.ai_20, "title", "AI 20")
		by_time = make_plan("svc-by-time", category=BY_TIME_CATEGORY, includes=INCLUDES)
		add_segment(self.service_subscription(self.ai_20, "svc-a"), "Created", 20, IN_MONTH, plan=self.ai_20)
		add_segment(self.service_subscription(by_time, "svc-b"), "Created", 30, IN_MONTH, plan=by_time)

		rows = {
			line["unit"]: _describe_line(TEAM, frappe._dict(line), (MONTH_START, MONTH_END))
			for line in self.plan_lines()
		}

		self.assertEqual(
			(
				rows["month"]["item"],
				rows["month"]["server"],
				rows["month"]["server_id"],
				rows["month"]["detail"],
			),
			("AI 20", None, None, "1–30 Jun"),
		)
		self.assertEqual((rows["day"]["server"], rows["day"]["server_id"]), (None, None))

	def test_a_metered_plan_with_no_server_gets_no_fixed_line(self):
		plan = make_plan("svc-metered", category=METERED_CATEGORY, includes=INCLUDES)
		sub = self.service_subscription(plan)
		add_segment(sub, "Created", 2.5, IN_MONTH, plan=plan)

		self.assertEqual(self.plan_lines(), [])


class TestSpendingLimit(ServicePlanCase):
	def setUp(self):
		super().setUp()
		inside = make_plan("svc-inside", category=BY_TIME_CATEGORY, includes=INCLUDES)
		add_segment(self.service_subscription(self.ai_20, "svc-a"), "Created", 20, IN_MONTH, plan=self.ai_20)
		add_segment(self.service_subscription(inside, "svc-b"), "Created", 30, IN_MONTH, plan=inside)

	def test_a_plan_outside_the_spending_limit_adds_nothing_to_the_tier_cap_check(self):
		self.assertEqual(subscriptions.spending_limit_run_rate(TEAM), 30)
		self.assertEqual(subscriptions.spending_limit_run_rate(TEAM, for_update=True), 30)
		self.assertEqual(subscriptions.team_run_rate(TEAM), 50)
		self.assertEqual(subscriptions.locked_team_run_rate(TEAM), 50)

	def test_the_wallet_still_pays_for_a_plan_outside_the_spending_limit(self):
		set_team_tier(TEAM, max_spend=100000)
		credits.grant_promotional_credits(TEAM, 1000, "INR")

		self.assertEqual(
			settlement.credit_funded_headroom(TEAM),
			frappe.utils.flt(settlement.credit_funded_spend(TEAM) - 50),
		)


class TestMonthlyCategoryValidation(BillingTestCase):
	def test_a_category_of_server_plans_cannot_bill_monthly(self):
		with self.assertRaises(frappe.ValidationError):
			make_category("Test Monthly Servers", billing_interval="Monthly", provision_target="Server")
