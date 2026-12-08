# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""A team gets accounting records once its billing profile is complete."""

from unittest.mock import patch

import frappe

from central.billing.ingester import customer
from central.billing.revenue import credits, invoicing
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase
from central.billing.tests.utils import (
	add_segment,
	complete_billing_profile,
	ensure_team,
	make_billing_subscription,
	make_plan,
)

TEAM = "team-customer-rule"
CLUSTER = "ap-south-1"
PLAN = "bundle-customer-rule"


def _sync_on():
	return patch("central.billing.ingester.customer.enabled", return_value=True)


class TestCustomerRecordRule(IntegrationTestCase):
	def setUp(self):
		ensure_team(TEAM)
		complete_billing_profile(TEAM)
		self.profile = frappe.get_doc("Billing Profile", TEAM)

	def test_a_complete_profile_is_synced_with_nothing_billable(self):
		with _sync_on():
			self.assertTrue(customer.is_sync_allowed(self.profile))
			self.assertIn(TEAM, customer._pending_teams())


class TestWaivedInvoiceAccounting(IntegrationTestCase):
	def test_a_waived_invoice_never_needs_syncing(self):
		make_plan(PLAN)
		ensure_team(TEAM)
		complete_billing_profile(TEAM)
		frappe.db.set_value("Billing Profile", TEAM, {"is_internal": 1, "internal_reason": "Ours"})
		subscription = make_billing_subscription(TEAM, CLUSTER, PLAN, billing_cycle="Monthly")
		add_segment(subscription, "Created", 1000, "2026-06-01 00:00:00")
		invoice = invoicing.generate_draft_invoice(subscription, "2026-06-01", "2026-06-30")

		invoicing.open_and_collect(invoice)

		self.assertEqual(frappe.db.get_value("Invoice", invoice, "status"), "Waived")
		self.assertEqual(frappe.db.get_value("Invoice", invoice, "erpnext_sync_status"), "Not Required")
