# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe

from central.billing.report._economics import BilledMonth
from central.billing.report._telemetry import Telemetry
from central.billing.report.allocation_vs_usage import allocation_vs_usage
from central.billing.report.customer_profitability import customer_profitability
from central.billing.report.machine_profitability import machine_profitability
from central.billing.report.metal_capacity import metal_capacity
from central.billing.report.service_profitability import service_profitability
from central.billing.report.stranded_capacity import stranded_capacity
from central.billing.report.vm_packing_matrix import vm_packing_matrix
from central.billing.tests.test_unit_economics import REGION, make_metal_server, seed_fleet
from central.billing.tests.utils import BillingTestCase, complete_billing_profile, ensure_team

HOST = "host-1"


def line(team, service, amount, cost=0.0, **values):
	base = {"quantity": 0, "days": 0, "hours": 0, "vcpus": 0, "unit": None}
	return frappe._dict(base, team=team, service=service, revenue_inr=amount, cost_inr=cost, **values)


def invoice(team, item, amount, status="Paid"):
	frappe.get_doc(
		{
			"doctype": "Invoice",
			"team": team,
			"invoice_type": "Billable",
			"status": status,
			"period_start": "2026-10-01",
			"period_end": "2026-10-31",
			"currency": "INR",
			"subtotal": amount,
			"total": amount,
			"items": [{**item, "amount": amount}],
		}
	).insert(ignore_permissions=True)


def no_telemetry():
	return patch.multiple(Telemetry, servers=lambda self, servers: {}, hosts=lambda self, machines: {})


class TestMoneyReports(BillingTestCase):
	def test_customer_profit_is_revenue_less_direct_cost_per_team(self):
		lines = [
			line("team-a", "VM Plans", 1000, 400),
			line("team-a", "AI Tokens", 300, 100),
			line("team-b", "VM Plans", 200, 500),
		]
		with patch("central.billing.report._economics.BilledMonth._load", return_value=lines), no_telemetry():
			_, rows, *_ = customer_profitability.execute({"month": "2026-10-01"})
		rows = {row["group"]: row for row in rows}

		self.assertEqual((rows["team-a"]["vm_revenue"], rows["team-a"]["service_revenue"]), (1000, 300))
		self.assertEqual(rows["team-a"]["gross_profit"], 800)
		self.assertEqual(rows["team-b"]["gross_profit"], -300)

	def test_service_price_and_cost_read_per_unit(self):
		lines = [
			line("team-a", "AI Tokens", 500, 200, quantity=1000, unit="Nos"),
			line("team-b", "AI Tokens", 500, 200, quantity=1000, unit="Nos"),
		]
		with patch("central.billing.report._economics.BilledMonth._load", return_value=lines):
			_, rows, *_ = service_profitability.execute({"month": "2026-10-01"})

		self.assertEqual((rows[0]["customers"], rows[0]["usage"]), (2, 2000))
		self.assertEqual((rows[0]["revenue_per_unit"], rows[0]["cost_per_unit"]), (0.5, 0.2))
		self.assertEqual(rows[0]["margin"], 60)

	def test_an_internal_teams_invoice_earns_nothing_but_still_costs(self):
		team = "team-cost-internal"
		ensure_team(team)
		complete_billing_profile(team)
		frappe.db.set_value("Billing Profile", team, "is_internal", 1)
		if not frappe.db.exists("Resource Type", "Cost Test Tokens"):
			frappe.get_doc({"doctype": "Resource Type", "resource_type_name": "Cost Test Tokens"}).insert()
		frappe.db.set_value("Resource Type", "Cost Test Tokens", "cost_per_unit_inr", 0.5)
		invoice(team, {"resource_type": "Cost Test Tokens", "quantity": 100}, 300, status="Outstanding")
		filters = {"month": "2026-10-01", "team": team}

		[only] = BilledMonth(filters).lines
		self.assertEqual((only.revenue_inr, only.cost_inr), (0.0, 50))
		_, rows, *_ = service_profitability.execute(filters)
		self.assertEqual((rows[0]["revenue"], rows[0]["cost"]), (0, 50))


class TestWaivedDaysCost(BillingTestCase):
	"""ue-paid holds 4 of the region's 100 vCPUs at 40,000 a month, so October costs it 1600."""

	def setUp(self):
		seed_fleet()
		self.subscription = frappe.db.get_value("Subscription", {"server_id": "ue-paid"}, "name")

	def bill_october(self, billed_days: int, waived_days: int):
		amount = 100 * billed_days
		line = {
			"resource_type": "bundle",
			"subscription_resource": "ue-paid",
			"days": billed_days,
			"amount": amount,
		}
		frappe.get_doc(
			{
				"doctype": "Invoice",
				"team": "team-ue-paid",
				"invoice_type": "Billable",
				"status": "Paid",
				"period_start": "2026-10-01",
				"period_end": "2026-10-31",
				"currency": "INR",
				"subtotal": amount,
				"total": amount,
				"items": [line] if billed_days else [],
				"waivers": [{"subscription": self.subscription, "days": waived_days}],
			}
		).insert(ignore_permissions=True)

	def test_a_server_with_waived_days_costs_every_day_its_plan_was_held(self):
		self.bill_october(billed_days=21, waived_days=10)

		lines = BilledMonth({"month": "2026-10-01", "team": "team-ue-paid"}).lines

		self.assertEqual(sum(line.revenue_inr for line in lines), 2100)
		self.assertEqual(frappe.utils.flt(sum(line.cost_inr for line in lines), 2), 1600)

	def test_a_server_waived_all_month_shows_its_cost_with_no_revenue(self):
		self.bill_october(billed_days=0, waived_days=31)
		filters = {"month": "2026-10-01", "team": "team-ue-paid", "group_by": "Server"}

		with no_telemetry():
			_, rows, *_ = customer_profitability.execute(filters)

		(row,) = rows
		self.assertEqual((row["group"], row["revenue"], row["cost"]), ("ue-paid", 0, 1600))
		self.assertIsNone(row["margin"])


class TestCapacityReports(BillingTestCase):
	def setUp(self):
		seed_fleet()
		frappe.db.set_value(
			"Metal Server",
			"ue-metal-1",
			{"atlas_host_id": HOST, "memory_gib": 400, "reserved_vcpus": 20, "cpu_overcommit_ratio": 2},
		)
		for server in ("ue-paid", "ue-free"):
			frappe.db.set_value("Virtual Machine", server, "atlas_host_id", HOST)

	def test_sellable_takes_off_the_reserve_and_applies_the_overcommit(self):
		with no_telemetry():
			_, rows, *_ = metal_capacity.execute({"region": REGION, "group_by": "Machine"})
		vcpu = next(row for row in rows if row["resource"] == "vCPU")

		self.assertEqual(vcpu["sellable"], (100 - 20) * 2)
		self.assertEqual(vcpu["allocated"], 6)
		self.assertEqual(vcpu["remaining"], 154)

	def test_atlas_allocation_counts_platform_servers(self):
		hosts = {
			HOST: {
				"cpu_percent": 10,
				"memory_used_gib": 50,
				"allocated_vcpus": 30,
				"allocated_memory_gib": 0,
				"allocated_disk_gib": 0,
			}
		}
		with patch.multiple(Telemetry, servers=lambda self, s: {}, hosts=lambda self, m: hosts):
			_, rows, *_ = metal_capacity.execute({"region": REGION, "group_by": "Machine"})
		vcpu = next(row for row in rows if row["resource"] == "vCPU")

		self.assertEqual((vcpu["allocated"], vcpu["platform"]), (30, 24))
		self.assertEqual(vcpu["used"], 10)

	def test_the_most_allocated_resource_binds_and_strands_the_rest(self):
		frappe.db.set_value("Virtual Machine", "ue-paid", "memory_megabytes", 0)
		with no_telemetry():
			_, rows, _message, chart, _summary = stranded_capacity.execute({"region": REGION})

		self.assertEqual(rows[0]["binding"], "vCPU")
		self.assertEqual(rows[0]["memory_stranded_percent"], 100)
		# The binding resource strands nothing, so the chart leaves it out.
		self.assertNotIn("vCPU stranded %", [dataset["name"] for dataset in chart["data"]["datasets"]])

	def test_the_machine_chart_shows_the_resource_asked_for(self):
		filters = {"region": REGION, "group_by": "Machine", "chart_resource": "Memory (GiB)"}
		with no_telemetry():
			chart = metal_capacity.execute(filters)[3]

		self.assertEqual(chart["title"], "Memory (GiB)")
		self.assertEqual(chart["data"]["labels"], ["ue-metal-1"])
		# Without telemetry there is no use to draw.
		self.assertEqual(
			[dataset["name"] for dataset in chart["data"]["datasets"]], ["Allocated", "Remaining"]
		)

	def test_a_plan_fits_until_its_scarcest_resource_runs_out(self):
		with no_telemetry():
			_, rows, *_ = vm_packing_matrix.execute({"region": REGION})
		row = next(row for row in rows if row["plan"] == "bundle-unit-economics")

		# 160 sellable vCPUs / 2 = 80, 400 GiB / 4 = 100, 4000 GiB disk / 80 = 50.
		self.assertEqual((row["fit_by_vcpu"], row["fit_by_memory"], row["fit_by_disk"]), (80, 100, 50))
		self.assertEqual((row["max_per_machine"], row["binding"]), (50, "Disk"))
		self.assertEqual(row["current"], 2)

	def test_unused_vcpus_sit_above_the_peak(self):
		usage = {
			"ue-paid": {
				"cpu_percent": 10,
				"cpu_peak_percent": 25,
				"memory_used_gib": 1,
				"disk_used_gib": 1,
				"bandwidth_gib_month": 0,
			}
		}
		with patch.multiple(Telemetry, servers=lambda self, s: usage, hosts=lambda self, m: {}):
			_, rows, message, *_ = allocation_vs_usage.execute({"region": REGION})

		self.assertEqual([row["server"] for row in rows], ["ue-paid"])
		self.assertEqual(rows[0]["unused_vcpus"], 3)
		self.assertIn("2 live server(s) do not report usage", message)

	def test_an_owned_machine_pays_back_its_purchase_price(self):
		make_metal_server(
			name="ue-metal-owned",
			ownership="Owned",
			purchase_price_inr=120000,
			purchased_on="2026-01-01",
			deployed_on=frappe.utils.add_months(frappe.utils.getdate(), -2),
		)
		_, rows, *_ = machine_profitability.execute({"region": REGION, "window": "Since in Service"})
		row = next(row for row in rows if row["metal_server"] == "ue-metal-owned")

		self.assertEqual(row["purchase_price"], 120000)
		self.assertGreater(row["running_cost"], 0)
		self.assertIsNone(row["payback_months"])  # it has earned nothing, so it never pays back

	def test_an_internal_teams_paid_invoice_earns_the_machine_nothing(self):
		frappe.db.set_value("Virtual Machine", "ue-internal", "atlas_host_id", HOST)
		invoice("team-ue-paid", {"subscription_resource": "ue-paid"}, 3000)
		invoice("team-ue-internal", {"subscription_resource": "ue-internal"}, 5000)

		_, rows, *_ = machine_profitability.execute({"region": REGION, "window": "Since in Service"})
		row = next(row for row in rows if row["metal_server"] == "ue-metal-1")

		self.assertEqual(row["earned"], 3000)


class TestTelemetry(BillingTestCase):
	def test_a_region_without_a_source_gives_no_usage_and_says_so(self):
		frappe.get_doc({"doctype": "Region", "region": "telemetry-less", "status": "Active"}).insert(
			ignore_permissions=True
		)
		telemetry = Telemetry()

		self.assertEqual(telemetry.servers([frappe._dict(name="server-1", region="telemetry-less")]), {})
		self.assertEqual(telemetry.gaps, ["telemetry-less"])

	def test_an_unsafe_id_never_reaches_the_query(self):
		telemetry = Telemetry()
		with patch.object(Telemetry, "_query", return_value=[]) as query:
			telemetry.servers([frappe._dict(name="x'); DROP TABLE samples; --", region="mumbai")])
		query.assert_not_called()
