# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe
from frappe.utils import getdate

from central.billing.doctype.metal_server_day.metal_server_day import record_metal_server_days
from central.billing.report._telemetry import Telemetry
from central.billing.tests.test_cost_reports import HOST, no_telemetry
from central.billing.tests.test_unit_economics import seed_fleet
from central.billing.tests.utils import BillingTestCase

MACHINE = "ue-metal-1"
HOST_USAGE = {
	HOST: {
		"cpu_percent": 25,
		"memory_used_gib": 120,
		"allocated_vcpus": 30,
		"allocated_memory_gib": 0,
		"allocated_disk_gib": 0,
	}
}


class TestMetalServerDay(BillingTestCase):
	def setUp(self):
		seed_fleet()
		frappe.db.set_value("Metal Server", MACHINE, {"atlas_host_id": HOST, "reserved_vcpus": 20})
		for server in ("ue-paid", "ue-free"):
			frappe.db.set_value("Virtual Machine", server, "atlas_host_id", HOST)

	def recorded(self):
		return frappe.get_all(
			"Metal Server Day", filters={"metal_server": MACHINE, "day": getdate()}, fields=["*"]
		)

	def test_a_day_holds_the_metal_capacity_figures_once_per_machine(self):
		with no_telemetry():
			record_metal_server_days()
		with patch.multiple(Telemetry, servers=lambda self, s: {}, hosts=lambda self, m: HOST_USAGE):
			record_metal_server_days()

		rows = self.recorded()
		self.assertEqual(len(rows), 1)
		day = rows[0]
		self.assertEqual((day.physical_vcpus, day.sellable_vcpus), (100, 80))
		self.assertEqual((day.allocated_vcpus, day.platform_vcpus, day.used_vcpus), (30, 24, 25))
		self.assertEqual((day.used_memory_gib, day.has_usage), (120, 1))

	def test_a_machine_without_telemetry_has_no_usage(self):
		with no_telemetry():
			record_metal_server_days()

		day = self.recorded()[0]
		self.assertEqual((day.allocated_vcpus, day.has_usage), (6, 0))
