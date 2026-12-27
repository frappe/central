# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Commitment — team spend-floor + discounted monthly invoice (issue #30).

A Commitment is a team-level promise to keep monthly FIXED-BUNDLE spend at or
above a floor for a term, in exchange for a discount on each monthly-in-arrears
invoice. The discount + floor are measured on fixed-bundle spend only; metered
usage and one-off add-ons bill at list. See final-plan-pricing.md §5 / ADR 0001.
"""

import frappe

from central.billing.revenue import invoicing
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase
from central.billing.tests.utils import add_segment, make_billing_subscription, make_plan

TEAM = "team-commitment"
CLUSTER = "ap-south-1"
PLAN = "bundle-commitment-test"

_CHANGE_TYPE = {"subscribed": "Created", "changed": "Plan Changed", "Cancelled": "Cancelled"}


def push_event(event_id, resource_id, rate, effective_from, event_type="subscribed", team=TEAM):
	"""Author a run-segment for the team's subscription (the unit billing
	day-weights over in the Virtual Machine model). Kept under the old event-shaped signature
	so the test bodies read unchanged."""
	sub = frappe.db.get_value("Subscription", {"team": team}, "name")
	change_type = _CHANGE_TYPE[event_type]
	add_segment(sub, change_type, rate, effective_from, plan=PLAN)


def make_commitment(team, floor, discount_pct, started_at="2026-06-01", term_months=12, currency="INR"):
	frappe.db.delete("Commitment", {"team": team})
	return (
		frappe.get_doc(
			{
				"doctype": "Commitment",
				"team": team,
				"floor": floor,
				"currency": currency,
				"discount_pct": discount_pct,
				"term_months": term_months,
				"started_at": started_at,
				"status": "Active",
			}
		)
		.insert(ignore_permissions=True)
		.name
	)


class CommitmentTestBase(IntegrationTestCase):
	def setUp(self):
		make_plan(PLAN)
		self._purge()
		self.sub = make_billing_subscription(TEAM, CLUSTER, PLAN, billing_cycle="Monthly")

	def tearDown(self):
		self._purge()

	def _purge(self):
		for dt in ("Invoice", "Usage Rollup", "Commitment"):
			frappe.db.delete(dt, {"team": TEAM})
		for sub in frappe.get_all("Subscription", {"team": TEAM}, pluck="name"):
			frappe.db.delete("Subscription Change", {"subscription": sub})
			frappe.db.delete("Subscription", {"name": sub})
		frappe.db.commit()


class TestCommitmentDiscount(CommitmentTestBase):
	def test_floor_met_applies_discount(self):
		# Bundle runs all of June at 1000/mo -> fixed-bundle spend = 1000.
		push_event("e1", "R1", 1000, "2026-06-01 00:00:00", "subscribed")
		make_commitment(TEAM, floor=800, discount_pct=20)

		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc("Invoice", name)

		self.assertEqual(inv.subtotal, 1000.0)  # gross, unchanged
		self.assertEqual(inv.commitment_discount, 200.0)  # 20% of 1000, floor met
		self.assertEqual(inv.total, 800.0)  # taxable base discounted (no tax for this team)
		self.assertEqual(inv.expected_collection, 800.0)

	def test_floor_not_met_no_discount(self):
		# Bundle spend 500 (half a month) is below the 800 floor -> no discount.
		push_event("e1", "R1", 1000, "2026-06-16 00:00:00", "subscribed")  # Jun16-30 = 15d
		make_commitment(TEAM, floor=800, discount_pct=20)

		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc("Invoice", name)

		self.assertEqual(inv.subtotal, 500.0)  # 15 * 1000/30
		self.assertEqual(inv.commitment_discount, 0.0)
		self.assertEqual(inv.total, 500.0)

	def _metered_rollup(self, resource_id, resource_type, quantity, rate, month_end="2026-06-30"):
		frappe.get_doc(
			{
				"doctype": "Usage Rollup",
				"resource_id": resource_id,
				"team": TEAM,
				"cluster": CLUSTER,
				"resource_type": resource_type,
				"meter_type": "Counter",
				"period_start": frappe.utils.get_first_day(month_end),
				"period_end": month_end,
				"quantity": quantity,
				"unit": "GB",
				"currency": "INR",
				"locked_allowance": 0,
				"locked_rate": rate,
				"idempotency_key": f"{resource_id}-{month_end}",
			}
		).insert(ignore_permissions=True)

	def test_discount_base_is_fixed_bundle_only(self):
		# Bundle 1000 (discountable) + metered transfer 300 (billed at list).
		push_event("e1", "R1", 1000, "2026-06-01 00:00:00", "subscribed")
		self._metered_rollup("R-transfer", "Transfer", quantity=300, rate=1)
		make_commitment(TEAM, floor=800, discount_pct=20)

		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc("Invoice", name)

		self.assertEqual(inv.subtotal, 1300.0)  # 1000 bundle + 300 metered, gross
		self.assertEqual(inv.commitment_discount, 200.0)  # 20% of bundle 1000 only, not 1300
		self.assertEqual(inv.total, 1100.0)  # 1300 - 200

	def test_no_commitment_leaves_invoice_unchanged(self):
		push_event("e1", "R1", 1000, "2026-06-01 00:00:00", "subscribed")
		# No commitment created.
		name = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		inv = frappe.get_doc("Invoice", name)

		self.assertEqual(inv.commitment_discount, 0.0)
		self.assertEqual(inv.subtotal, 1000.0)
		self.assertEqual(inv.total, 1000.0)

	def test_floor_held_all_month_keeps_discount_on_each_part_of_the_month(self):
		# Two 1500/mo bundles hold a 3000 floor all July. Jul 1-16 bills 774.19 per line, so
		# 1548.38 in all, while the floor scales to 1548.387: rounding per line must not breach.
		push_event("e1", "R1", 1500, "2026-07-01 00:00:00", "subscribed")
		second = make_billing_subscription(TEAM, CLUSTER, PLAN, billing_cycle="Monthly")
		add_segment(second, "Created", 1500, "2026-07-01 00:00:00", plan=PLAN)
		commitment = make_commitment(TEAM, floor=3000, discount_pct=20)

		first = frappe.get_doc("Invoice", invoicing.generate_team_invoice(TEAM, "2026-07-01", "2026-07-16"))
		rest = frappe.get_doc("Invoice", invoicing.generate_team_invoice(TEAM, "2026-07-01", "2026-07-31"))

		self.assertEqual((first.commitment_discount, first.commitment_clawback), (309.68, 0.0))
		self.assertEqual((rest.commitment_discount, rest.commitment_clawback), (290.32, 0.0))
		self.assertEqual(frappe.db.get_value("Commitment", commitment, "status"), "Active")

	def test_a_cut_never_breaks_a_commitment_and_the_month_end_invoice_judges_the_whole_month(self):
		# June meets the 1500 floor at 1600 and gets 320. July has one rate up to the cut on the 10th, then another.
		push_event("e1", "R1", 1600, "2026-06-01 00:00:00", "subscribed")
		commitment = make_commitment(TEAM, floor=1500, discount_pct=20)
		invoicing.generate_team_invoice(TEAM, "2026-06-01", "2026-06-30")

		# Rates before and after the cut, (discount, clawback) of the cut and of the month-end, then the status.
		# A 1000 cut bills 322.58, under its floor of 483.87; a 1600 cut bills 516.13 and gets 103.23.
		cases = (
			# 322.58 + 1354.84 meets the floor: 20% of 1677.42.
			("cut misses, month meets", 1000, 2000, (0.0, 0.0), (335.48, 0.0), "Active"),
			# 20% of 516.13 + 1354.84, less the 103.23 of the cut.
			("both meet", 1600, 2000, (103.23, 0.0), (270.96, 0.0), "Active"),
			# The month-end invoice repays June's discount, and the cut's when it had one.
			("month misses, cut missed", 1000, 500, (0.0, 0.0), (0.0, 320.0), "Breached"),
			("month misses, cut met", 1600, 500, (103.23, 0.0), (0.0, 423.23), "Breached"),
		)
		for case, before_cut, after_cut, cut_terms, rest_terms, status in cases:
			with self.subTest(case):
				frappe.db.savepoint("july")
				try:
					push_event("e2", "R1", before_cut, "2026-07-01 00:00:00", "changed")
					cut = frappe.get_doc(
						"Invoice", invoicing.generate_team_invoice(TEAM, "2026-07-01", "2026-07-10")
					)
					self.assertEqual((cut.commitment_discount, cut.commitment_clawback), cut_terms)
					self.assertEqual(frappe.db.get_value("Commitment", commitment, "status"), "Active")

					push_event("e3", "R1", after_cut, "2026-07-11 00:00:00", "changed")
					rest = frappe.get_doc(
						"Invoice", invoicing.generate_team_invoice(TEAM, "2026-07-01", "2026-07-31")
					)
					self.assertEqual((rest.commitment_discount, rest.commitment_clawback), rest_terms)
					self.assertEqual(frappe.db.get_value("Commitment", commitment, "status"), status)
				finally:
					frappe.db.rollback(save_point="july")

	def test_a_month_end_make_up_never_exceeds_its_own_bundle_spend(self):
		# A cut to Jul 30 bills 1403.23, under its floor of 1451.61. With 100 of bundle on Jul 31 the month meets
		# the 1500 floor, and 20% of 1503.23 is 300.65: more than the month-end invoice bills on bundles.
		push_event("e1", "R1", 1450, "2026-07-01 00:00:00", "subscribed")
		self._metered_rollup("R-transfer", "Transfer", quantity=300, rate=1, month_end="2026-07-31")
		make_commitment(TEAM, floor=1500, discount_pct=20)
		invoicing.generate_team_invoice(TEAM, "2026-07-01", "2026-07-30")
		push_event("e2", "R1", 3100, "2026-07-31 00:00:00", "changed")

		rest = frappe.get_doc("Invoice", invoicing.generate_team_invoice(TEAM, "2026-07-01", "2026-07-31"))

		# The discount stops at the 100 of bundle, so the 300 of usage still bills in full.
		self.assertEqual((rest.subtotal, rest.commitment_discount, rest.total), (400.0, 100.0, 300.0))


class TestCommitmentClawback(CommitmentTestBase):
	def test_breach_below_floor_claws_back_discount_enjoyed(self):
		commitment = make_commitment(TEAM, floor=800, discount_pct=20, started_at="2026-06-01")

		# June: full month at 1000 -> floor met, discount 200 enjoyed.
		push_event("e1", "R1", 1000, "2026-06-01 00:00:00", "subscribed")
		june = invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		self.assertEqual(frappe.get_doc("Invoice", june).commitment_discount, 200.0)

		# July: resource terminated Jul16 -> 15 days, spend < 800 floor -> breach.
		push_event("e2", "R1", 1000, "2026-07-16 00:00:00", "Cancelled")
		july = invoicing.generate_draft_invoice(self.sub, "2026-07-01", "2026-07-31")
		inv = frappe.get_doc("Invoice", july)

		self.assertEqual(inv.commitment_discount, 0.0)  # no discount in the breach month
		self.assertEqual(inv.commitment_clawback, 200.0)  # repay June's discount
		self.assertEqual(inv.total, frappe.utils.flt(inv.subtotal + 200.0, 2))  # clawback added to base
		self.assertEqual(frappe.db.get_value("Commitment", commitment, "status"), "Breached")

	def test_upgrade_above_floor_does_not_breach(self):
		commitment = make_commitment(TEAM, floor=800, discount_pct=20, started_at="2026-06-01")

		# June at 1000, then July upgraded to 2000 — spend stays above the floor.
		push_event("e1", "R1", 1000, "2026-06-01 00:00:00", "subscribed")
		invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		push_event("e2", "R1", 2000, "2026-07-01 00:00:00", "changed")
		july = invoicing.generate_draft_invoice(self.sub, "2026-07-01", "2026-07-31")
		inv = frappe.get_doc("Invoice", july)

		self.assertEqual(inv.commitment_clawback, 0.0)  # spending more never claws back
		self.assertEqual(inv.commitment_discount, 400.0)  # 20% of 2000, still discounted
		self.assertEqual(frappe.db.get_value("Commitment", commitment, "status"), "Active")

	def test_clawback_is_idempotent(self):
		make_commitment(TEAM, floor=800, discount_pct=20, started_at="2026-06-01")
		push_event("e1", "R1", 1000, "2026-06-01 00:00:00", "subscribed")
		invoicing.generate_draft_invoice(self.sub, "2026-06-01", "2026-06-30")
		push_event("e2", "R1", 1000, "2026-07-16 00:00:00", "Cancelled")

		first = invoicing.generate_draft_invoice(self.sub, "2026-07-01", "2026-07-31")
		second = invoicing.generate_draft_invoice(self.sub, "2026-07-01", "2026-07-31")

		self.assertEqual(first, second)  # same invoice, not a second one
		self.assertEqual(frappe.get_doc("Invoice", second).commitment_clawback, 200.0)  # not doubled
		self.assertEqual(frappe.db.count("Invoice", {"team": TEAM, "period_start": "2026-07-01"}), 1)
