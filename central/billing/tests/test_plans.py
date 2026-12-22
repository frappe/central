# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

import frappe

from central.billing.catalog.plans import get_plan_pricing, get_public_price_list
from central.billing.catalog.pricing import set_catalog_rate, set_catalog_rates
from central.billing.tests.utils import DEFAULT_INCLUDES, make_plan
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase


class TestGetPlanPricing(IntegrationTestCase):
	def test_resolves_rate_per_currency(self):
		make_plan("bundle-test-2vcpu")

		usd = get_plan_pricing(plan="bundle-test-2vcpu", currency="USD")
		inr = get_plan_pricing(plan="bundle-test-2vcpu", currency="INR")

		self.assertEqual(usd["plan"], "bundle-test-2vcpu")
		self.assertEqual(usd["rate"], 40)
		self.assertEqual(inr["rate"], 3200)

	def test_regional_override_resolves(self):
		make_plan(
			"bundle-test-region",
			rates=[
				{"cluster": "", "currency": "INR", "rate": 3200},
				{"cluster": "ap-south-1", "currency": "INR", "rate": 3500},
			],
		)
		pricing = get_plan_pricing(plan="bundle-test-region", currency="INR", cluster="ap-south-1")
		self.assertEqual(pricing["rate"], 3500)

	def test_includes_are_composition_only_no_price(self):
		make_plan("bundle-test-includes")
		pricing = get_plan_pricing(plan="bundle-test-includes")

		includes = pricing["includes"]
		self.assertEqual(len(includes), 3)
		self.assertEqual(includes[0]["resource_type"], "Compute")
		# composition rows carry quantity/unit but no price/rate
		self.assertNotIn("rate", includes[0])
		self.assertNotIn("price_per_unit", includes[0])


class TestPublicPriceList(IntegrationTestCase):
	def setUp(self):
		# The list is cached in Redis, which outlives the rolled back test data.
		get_public_price_list.clear_cache()

	def tearDown(self):
		get_public_price_list.clear_cache()

	def test_lists_active_paid_plans_at_global_rates(self):
		make_plan(
			"bundle-test-public",
			title="Public Test Plan",
			rates=[
				{"cluster": "", "currency": "USD", "rate": 40},
				{"cluster": "", "currency": "INR", "rate": 3200},
				{"cluster": "ap-south-1", "currency": "INR", "rate": 3500},
			],
		)
		make_plan("bundle-test-trial", title="Trial Test Plan")
		frappe.db.set_value("Plan", "bundle-test-trial", "available_on_trial", 1)
		make_plan("bundle-test-retired", title="Retired Test Plan", is_active=0)
		make_plan("bundle-test-unlisted", title="Unlisted Test Plan")
		frappe.db.set_value("Plan", "bundle-test-unlisted", "show_on_pricing_page", 0)

		plans = {plan["title"]: plan for plan in get_public_price_list()["plans"]}

		self.assertEqual(
			plans["Public Test Plan"],
			{
				"name": "bundle-test-public",
				"title": "Public Test Plan",
				"category": "VM Plans",
				"vcpus": 2.0,
				"memory_gigabytes": 4.0,
				"disk_gigabytes": 80.0,
				"rates": {"USD": 40, "INR": 3200},
			},
		)
		self.assertNotIn("Trial Test Plan", plans)
		self.assertNotIn("Retired Test Plan", plans)
		self.assertNotIn("Unlisted Test Plan", plans)

	def test_a_rate_change_clears_the_cached_list(self):
		make_plan("bundle-test-cached", title="Cached Test Plan")
		self.assertEqual(self._rates("Cached Test Plan")["USD"], 40)

		set_catalog_rate("Plan", "bundle-test-cached", "USD", 99)
		self.assertEqual(self._rates("Cached Test Plan")["USD"], 99)

	def _rates(self, title: str) -> dict:
		return next(plan["rates"] for plan in get_public_price_list()["plans"] if plan["title"] == title)


class TestPlanIdentity(IntegrationTestCase):
	def test_rate_edit_does_not_fork_a_new_plan(self):
		name = make_plan("bundle-test-rate-edit")
		count_before = frappe.db.count("Plan")

		# A rate change is editing the plan's Catalog Rate documents, not the plan.
		set_catalog_rates(
			"Plan",
			name,
			[
				{"cluster": "", "currency": "USD", "rate": 99},
				{"cluster": "", "currency": "INR", "rate": 3200},
			],
		)

		self.assertEqual(frappe.db.count("Plan"), count_before)
		self.assertEqual(get_plan_pricing(plan=name, currency="USD")["rate"], 99)


class TestPlanCpuBurst(IntegrationTestCase):
	def test_a_burst_must_exceed_the_plan_and_fit_atlas(self):
		cases = [
			({"burst_vcpus": 2}, "more than the plan's"),
			({"burst_vcpus": 64}, "at most"),
			({"burst_vcpus": 4, "burst_window_minutes": 0}, "Burst Window"),
			({"trial_baseline_vcpus": 2}, "Trial Baseline"),
			({"burst_vcpus": 4, "trial_baseline_vcpus": 4}, "Trial Baseline"),
			({"trial_baseline_vcpus": 1, "burst_window_minutes": 0}, "Burst Window"),
		]
		for values, message in cases:
			with self.subTest(**values):
				plan = frappe.get_doc(
					{"doctype": "Plan", "includes": DEFAULT_INCLUDES, "burst_window_minutes": 15}
				)
				plan.update(values)
				self.assertRaisesRegex(frappe.ValidationError, message, plan.validate_cpu_burst)

	def test_a_burst_plan_runs_at_the_burst_with_its_own_cpu_as_the_baseline(self):
		plan = frappe.get_doc(
			{"doctype": "Plan", "includes": DEFAULT_INCLUDES, "burst_vcpus": 4, "burst_window_minutes": 15}
		)

		plan.validate_cpu_burst()
		self.assertEqual(plan.server_cpu_millicores, 4000)
		self.assertEqual(
			plan.get_cpu_burst(),
			{"is_burstable": True, "baseline_cpu_millicores": 2000, "sliding_window_minutes": 15},
		)

	def test_a_free_trial_server_uses_the_trial_baseline_and_a_paid_one_the_plan_vcpu(self):
		cases = [
			({"burst_vcpus": 4, "trial_baseline_vcpus": 0.25}, 4000, 250, 2000),
			({"trial_baseline_vcpus": 0.25}, 2000, 250, None),
			({"burst_vcpus": 4}, 4000, 2000, 2000),
			({}, 2000, None, None),
		]
		for values, cpu_millicores, trial_baseline, paid_baseline in cases:
			with self.subTest(**values):
				plan = frappe.get_doc(
					{"doctype": "Plan", "includes": DEFAULT_INCLUDES, "burst_window_minutes": 15, **values}
				)
				plan.validate_cpu_burst()
				self.assertEqual(plan.server_cpu_millicores, cpu_millicores)
				self.assertEqual(
					plan.get_cpu_burst(is_free_trial=True).get("baseline_cpu_millicores"), trial_baseline
				)
				self.assertEqual(plan.get_cpu_burst().get("baseline_cpu_millicores"), paid_baseline)


class TestPlanRequiresIncludes(IntegrationTestCase):
	"""A Plan must declare what it bills — at least one Plan Includes row (#85)."""

	def test_empty_includes_is_rejected(self):
		doc = frappe.get_doc(
			{
				"doctype": "Plan",
				"title": "Empty Plan",
				"category": "VM Plans",
				"billing_cycle": "Monthly",
				"is_active": 1,
				"includes": [],
			}
		)
		self.assertRaises(frappe.ValidationError, doc.insert, ignore_permissions=True)

	def test_one_include_is_accepted(self):
		doc = frappe.get_doc(
			{
				"doctype": "Plan",
				"title": "One-Include Plan",
				"category": "VM Plans",
				"billing_cycle": "Monthly",
				"is_active": 1,
				"includes": [{"resource_type": "Compute", "quantity": 1, "unit": "vCPU"}],
			}
		)
		doc.insert(ignore_permissions=True)
		self.assertEqual(len(doc.includes), 1)
