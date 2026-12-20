# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Revenue reports — MRR/YTD, cluster-wise, services revenue, the Invoice Register and
Monthly Usage vs Invoiced.

All of them read invoices or their lines, so one small fixture (two months, two
clusters, a bundle line + a metered token line) exercises every cut and lets each
report be asserted against known totals.
"""

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, get_first_day, today

from central.billing.report.invoice_register.invoice_register import execute as register_execute
from central.billing.report.monthly_usage_vs_invoiced.monthly_usage_vs_invoiced import (
	execute as usage_execute,
)
from central.billing.report.mrr_and_ytd_revenue.mrr_and_ytd_revenue import execute as mrr_execute
from central.billing.report.revenue_by_region.revenue_by_region import execute as cluster_execute
from central.billing.report.services_revenue.services_revenue import execute as services_execute
from central.billing.tests.utils import complete_billing_profile, ensure_team

TEAM = "team-revenue-report"
INTERNAL_TEAM = "team-revenue-report-internal"


def _invoice(period_start, period_end, items, status="Paid", currency="INR", team=TEAM):
	total = sum(i["amount"] for i in items)
	frappe.get_doc(
		{
			"doctype": "Invoice",
			"team": team,
			"invoice_type": "Billable",
			"status": status,
			"period_start": period_start,
			"period_end": period_end,
			"currency": currency,
			"subtotal": total,
			"total": total,
			"items": items,
		}
	).insert(ignore_permissions=True)


def _bundle(amount, cluster="in-mumbai", plan=""):
	return {"resource_type": "bundle", "plan": plan, "cluster": cluster, "amount": amount, "days": 30}


def _meter(amount, resource_type="Tokens", cluster="in-mumbai"):
	return {"resource_type": resource_type, "plan": "", "cluster": cluster, "amount": amount, "quantity": 1}


class TestRevenueReports(IntegrationTestCase):
	def setUp(self):
		ensure_team(TEAM)
		self._purge()
		# May 2026: bundle 1000 (mumbai) + tokens 200 (mumbai).
		_invoice("2026-05-01", "2026-05-31", [_bundle(1000), _meter(200)])
		# Jun 2026: bundle 1000 (mumbai) + bundle 500 (dubai).
		_invoice("2026-06-01", "2026-06-30", [_bundle(1000), _bundle(500, cluster="me-dubai")])

	def tearDown(self):
		self._purge()

	def _purge(self):
		frappe.db.delete("Invoice", {"team": ["in", [TEAM, INTERNAL_TEAM]]})

	def _rows(self, execute, **filters):
		_cols, rows, *_ = execute(
			{"team": TEAM, "from_date": "2026-01-01", "to_date": "2026-12-31", **filters}
		)
		return rows

	def test_mrr_and_ytd(self):
		# A cut bills the first days of this month, which is still open.
		this_month = get_first_day(today())
		_invoice(this_month, add_days(this_month, 11), [_bundle(300)])

		rows = {r["month"]: r for r in self._rows(mrr_execute)}
		# May: MRR 1000 (bundle), usage 200 (tokens), revenue 1200.
		self.assertEqual(rows["2026-05"]["mrr"], 1000.0)
		self.assertEqual(rows["2026-05"]["usage"], 200.0)
		self.assertEqual(rows["2026-05"]["revenue"], 1200.0)
		# Jun: MRR 1500 (two bundles), no usage; YTD accumulates 1200 + 1500 = 2700.
		self.assertEqual(rows["2026-06"]["mrr"], 1500.0)
		self.assertEqual(rows["2026-06"]["ytd"], 2700.0)
		# The MRR card and the chart show closed months only.
		*_, chart, summary = mrr_execute({"team": TEAM, "from_date": "2026-01-01"})
		self.assertEqual(next(card["value"] for card in summary if card["label"] == "MRR (INR)"), 1500)
		self.assertNotIn(str(this_month)[:7], chart["data"]["labels"])

	def test_cluster_wise(self):
		rows = {r["cluster"]: r for r in self._rows(cluster_execute)}
		# Mumbai: 1000 + 200 + 1000 = 2200; Dubai: 500. Total 2700 → shares 81.48 / 18.52.
		self.assertEqual(rows["in-mumbai"]["revenue"], 2200.0)
		self.assertEqual(rows["me-dubai"]["revenue"], 500.0)
		self.assertEqual(rows["in-mumbai"]["share"], 81.48)
		# Region label resolves from the cluster slug.
		self.assertIn("Mumbai", rows["in-mumbai"]["region"])

	def test_services_revenue(self):
		rows = {r["family"]: r for r in self._rows(services_execute)}
		# Bundles (2500) group as compute; tokens (200) as their metered family.
		self.assertEqual(rows["VM Plans"]["revenue"], 2500.0)
		self.assertEqual(rows["VM Plans"]["kind"], "Recurring")
		self.assertEqual(rows["AI Tokens"]["revenue"], 200.0)
		self.assertEqual(rows["AI Tokens"]["kind"], "Usage")

	def test_a_waived_invoice_is_not_revenue_unless_asked_for(self):
		_invoice("2026-07-01", "2026-07-31", [_bundle(800)], status="Waived")

		self.assertNotIn("2026-07", {r["month"] for r in self._rows(mrr_execute)})
		rows = {r["month"]: r for r in self._rows(mrr_execute, include_internal_and_waived=1)}
		self.assertEqual(rows["2026-07"]["revenue"], 800.0)

	def test_an_internal_teams_invoice_is_not_revenue_unless_asked_for(self):
		ensure_team(INTERNAL_TEAM)
		complete_billing_profile(INTERNAL_TEAM)
		frappe.db.set_value("Billing Profile", INTERNAL_TEAM, "is_internal", 1)
		_invoice("2026-07-01", "2026-07-31", [_bundle(800)], status="Outstanding", team=INTERNAL_TEAM)

		def july(**filters):
			_cols, rows, *_ = mrr_execute({"from_date": "2026-07-01", "to_date": "2026-07-31", **filters})
			return sum(r["revenue"] for r in rows)

		self.assertEqual(july() + 800.0, july(include_internal_and_waived=1))

	def test_a_cancelled_invoice_stays_listed_but_is_not_invoiced(self):
		_invoice("2026-07-01", "2026-07-31", [_bundle(999)], status="Cancelled")

		_columns, rows, _message, _chart, summary = register_execute({"team": TEAM})

		self.assertEqual(len(rows), 3)
		self.assertEqual(next(card["value"] for card in summary if card["label"] == "Invoiced (INR)"), 2700)

	def test_a_paid_invoice_of_zero_counts_as_nothing_to_collect(self):
		# An incident waiver that covers the whole invoice leaves a total of 0, which opens as Paid.
		_invoice("2026-07-01", "2026-07-31", [_bundle(0)])

		*_rest, summary = register_execute({"team": TEAM})

		cards = {card["label"]: card["value"] for card in summary}
		self.assertEqual((cards["Paid"], cards["Nothing to Collect"]), (2, 1))

	def test_usage_vs_invoiced_leaves_out_a_cancel_and_a_replaced_rollup(self):
		_invoice("2026-07-01", "2026-07-31", [_meter(100)], status="Cancelled")
		cancelled = frappe.db.get_value("Invoice", {"team": TEAM, "status": "Cancelled"})
		usage = {"team": TEAM, "quantity": 10, "locked_rate": 10, "currency": "INR"}
		# A cancel that forgives its days keeps the month's link to the cancelled invoice.
		frappe.get_doc(
			{
				"doctype": "Usage Month",
				**usage,
				"month": "2026-07-01",
				"counted_at": frappe.utils.now(),
				"invoice": cancelled,
			}
		).db_insert()
		frappe.get_doc(
			{
				"doctype": "Usage Rollup",
				**usage,
				"period_start": "2026-07-01",
				"superseded_by": "a-newer-rollup",
			}
		).db_insert()

		self.assertEqual(self._rows(usage_execute, from_date="2026-07-01", to_date="2026-07-31"), [])
