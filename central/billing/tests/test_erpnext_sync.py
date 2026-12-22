# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Issuing the statutory Sales Invoice, using advances, and recording card payments."""

import json
from unittest.mock import patch

import frappe

from central.billing.ingester import erpnext_sync
from central.billing.tests.accounting_fake import (
	COMPANY_GSTIN,
	IN_STATE,
	OUT_STATE,
	FakeAccountingSystem,
	billing_team,
	configure_accounting,
	requires_accounting_system,
	sync_mode,
)
from central.billing.tests.utils import BillingTestCase as IntegrationTestCase
from central.billing.tests.utils import make_billing_subscription, make_plan

TEAM = "team-erp"
GSTIN = "27AABCT1111T1Z5"


@requires_accounting_system
class SyncTestCase(IntegrationTestCase):
	def setUp(self):
		conf = sync_mode()
		conf.start()
		self.addCleanup(conf.stop)
		configure_accounting()
		self.remote = FakeAccountingSystem()
		self.enterContext(self.remote.patches())
		# A job's lock ends with its transaction. A test runs many syncs in one transaction.
		self.lock = self.enterContext(
			patch("central.billing.ingester.erpnext_sync.hold_until_transaction_ends", return_value=True)
		)

	def _invoice(
		self,
		team=TEAM,
		currency="INR",
		subtotal=8000,
		tax=1440,
		credit=0,
		paid=0,
		month=8,
		advance=0,
		lines=None,
	):
		start = f"2026-{month:02d}-01"
		return (
			frappe.get_doc(
				{
					"doctype": "Invoice",
					"team": team,
					"invoice_type": "Billable",
					"status": "Paid",
					"period_start": start,
					"period_end": str(frappe.utils.get_last_day(start)),
					"currency": currency,
					"subtotal": subtotal,
					"output_tax_amount": tax,
					"total": subtotal + tax,
					"credit_applied": credit,
					"advance_applied": advance,
					"amount_paid": paid,
					"customer_gstin": frappe.db.get_value("Billing Profile", team, "gstin"),
					"items": lines
					or [
						{
							"plan": "Business VM",
							"subscription_resource": "vm-1",
							"rate": subtotal,
							"amount": subtotal,
						}
					],
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _sales_invoice(self):
		return self.remote.posts("Sales Invoice")[-1]


class TestIssue(SyncTestCase):
	def test_registered_team_in_the_company_state(self):
		billing_team(TEAM, gstin=GSTIN)
		inv = self._invoice()
		out = erpnext_sync.sync_invoice(inv)

		si = self._sales_invoice()
		self.assertEqual(si["docstatus"], 1)
		self.assertEqual(si["naming_series"], "B2B/.TFY./.#####")
		self.assertEqual(si["debit_to"], "Debtors - TC")
		self.assertEqual(si["company_gstin"], COMPANY_GSTIN)
		self.assertEqual(si["billing_address_gstin"], GSTIN)
		self.assertEqual(si["gst_category"], "Registered Regular")
		self.assertEqual(si["place_of_supply"], "27-Maharashtra")
		self.assertEqual(si["taxes_and_charges"], IN_STATE)
		self.assertEqual([t["rate"] for t in si["taxes"]], [9, 9])
		self.assertEqual(si["items"][0]["item_code"], "Cloud Hosting")
		self.assertEqual(si["items"][0]["income_account"], "Sales India - TC")
		self.assertIn(f"Central invoice {inv}", si["remarks"])
		self.assertEqual(si["frappe_cloud_invoice_id"], inv)
		self.assertEqual((si["tc_name"], si["terms"]), ("Frappe Cloud", "Pay on time."))
		self.assertEqual(frappe.db.get_value("Invoice", inv, "erpnext_invoice"), out["synced"])
		self.assertIsNotNone(frappe.db.get_value("Invoice", inv, "erpnext_synced_at"))

	def test_unregistered_team_in_another_state(self):
		billing_team(TEAM, state="Karnataka")
		erpnext_sync.sync_invoice(self._invoice())
		si = self._sales_invoice()
		self.assertEqual(si["naming_series"], "B2C/.TFY./.#####")
		self.assertEqual(si["gst_category"], "Unregistered")
		self.assertEqual(si["taxes_and_charges"], OUT_STATE)

	def test_the_gst_charged_decides_the_template_not_the_standing_today(self):
		billing_team(TEAM, gstin=GSTIN)
		frappe.db.set_value("Tax Profile", TEAM, {"zero_rated": 1, "zero_rating_reason": "SEZ"})
		erpnext_sync.sync_invoice(self._invoice(month=8))
		self.assertEqual(self._sales_invoice()["taxes_and_charges"], IN_STATE)

		frappe.db.set_value("Tax Profile", TEAM, {"zero_rated": 0, "zero_rating_reason": None})
		erpnext_sync.sync_invoice(self._invoice(tax=0, month=9))
		si = self._sales_invoice()
		self.assertEqual((si["gst_category"], si["taxes_and_charges"], si["taxes"]), ("SEZ", None, []))

	def test_overseas_team_carries_no_gst(self):
		billing_team(TEAM, country="United States", state="California", currency="USD")
		erpnext_sync.sync_invoice(self._invoice(currency="USD", subtotal=1000, tax=0))
		si = self._sales_invoice()
		self.assertEqual(si["naming_series"], "EXP/.TFY./.#####")
		self.assertEqual(si["debit_to"], "Debtors USD - TC")
		self.assertEqual(si["items"][0]["income_account"], "Sales Global - TC")
		self.assertEqual((si["gst_category"], si["place_of_supply"]), ("Overseas", "96-Other Countries"))
		self.assertEqual(si["taxes"], [])

	def test_an_invoice_already_issued_is_adopted_not_repeated(self):
		billing_team(TEAM, gstin=GSTIN)
		inv = self._invoice()
		# Its credit note carries the same invoice id, and is never taken for it.
		self.remote.records[("Sales Invoice", "SINV-RETURN")] = {
			"frappe_cloud_invoice_id": inv,
			"is_return": 1,
		}
		self.remote.records[("Sales Invoice", "SINV-EXISTING")] = {"frappe_cloud_invoice_id": inv}
		out = erpnext_sync.sync_invoice(inv)
		self.assertEqual(out["synced"], "SINV-EXISTING")
		self.assertEqual(self.remote.posts("Sales Invoice"), [])


class TestAdvances(SyncTestCase):
	def _top_up(self, advance_id="RV-1", credit=10000):
		frappe.get_doc(
			{
				"doctype": "Credit Ledger Entry",
				"team": TEAM,
				"entry_type": "Credit",
				"amount": credit,
				"tax_amount": credit * 0.18,
				"currency": "INR",
				"gateway_payment_id": f"Stripe:pi_{advance_id}",
				"advance_id": advance_id,
			}
		).insert(ignore_permissions=True)
		if advance_id:
			self.remote.records[("Payment Entry", advance_id)] = {"unallocated_amount": credit}

	def test_the_credit_used_is_allocated_from_the_advance(self):
		billing_team(TEAM, gstin=GSTIN)
		self._top_up()
		erpnext_sync.sync_invoice(self._invoice(credit=8000, advance=8000))
		advance = self._sales_invoice()["advances"][0]
		self.assertEqual((advance["reference_name"], advance["allocated_amount"]), ("RV-1", 8000))

	def test_oldest_advance_first_then_the_next(self):
		billing_team(TEAM, gstin=GSTIN)
		self._top_up("RV-1", credit=1000)
		self._top_up("RV-2", credit=10000)
		erpnext_sync.sync_invoice(self._invoice(credit=8000, advance=8000))
		rows = [(a["reference_name"], a["allocated_amount"]) for a in self._sales_invoice()["advances"]]
		self.assertEqual(rows, [("RV-1", 1000), ("RV-2", 7000)])

	def test_promotional_credit_is_left_off_the_invoice(self):
		# 8,000 + 1,440 GST: 1,000 promotional, the rest from a top-up.
		billing_team(TEAM, gstin=GSTIN)
		self._top_up()
		erpnext_sync.sync_invoice(self._invoice(credit=9000, advance=8000))
		sales_invoice = self._sales_invoice()
		self.assertNotIn("romotional", sales_invoice["remarks"])
		# The print format shows every line, then the promotional credit taken off them.
		printed = json.loads(sales_invoice["frappe_cloud_invoice"])
		self.assertEqual(printed["applied_credits"], 1000)
		self.assertEqual(
			{k: printed["items"][0][k] for k in ("document_name", "plan", "amount", "quantity")},
			{"document_name": "vm-1", "plan": "Business VM", "amount": 8000, "quantity": 1},
		)
		self.assertEqual(sales_invoice["items"][0]["rate"], 8440)
		self.assertTrue(all(row["included_in_print_rate"] for row in sales_invoice["taxes"]))

	def test_waits_for_a_top_up_whose_advance_has_not_synced(self):
		billing_team(TEAM, gstin=GSTIN)
		self._top_up(advance_id=None)
		out = erpnext_sync.sync_invoice(self._invoice(credit=8000, advance=8000))
		self.assertTrue(out["retry_scheduled"])
		self.assertEqual(self.remote.posts("Sales Invoice"), [])


class TestCardPayment(SyncTestCase):
	def _captured(self, inv, currency="USD", amount=1000):
		return (
			frappe.get_doc(
				{
					"doctype": "Payment Attempt",
					"invoice": inv,
					"team": TEAM,
					"gateway": "Stripe",
					"amount": amount,
					"currency": currency,
					"status": "Captured",
					"gateway_transaction_id": "pi_card_1",
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def test_card_payment_is_recorded_against_the_invoice(self):
		billing_team(TEAM, country="United States", state="California", currency="USD")
		self.remote.conversion_rate = 95.83
		inv = self._invoice(currency="USD", subtotal=1000, tax=0, paid=1000)
		self._captured(inv)
		out = erpnext_sync.sync_invoice(inv)

		payment = self.remote.posts("Payment Entry")[-1]
		self.assertEqual(payment["reference_no"], "pi_card_1")
		self.assertEqual(payment["paid_from"], "Debtors USD - TC")
		self.assertEqual(payment["paid_to"], "Stripe Clearing USD - TC")
		self.assertEqual((payment["paid_amount"], payment["received_amount"]), (1000, 1000))
		self.assertEqual(payment["source_exchange_rate"], 95.83)
		self.assertEqual(payment["references"][0]["reference_name"], out["synced"])
		self.assertEqual(frappe.db.get_value("Invoice", inv, "payment_record_id"), out["payment"])

	def test_a_retry_after_the_payment_failed_does_not_issue_twice(self):
		billing_team(TEAM, country="United States", state="California", currency="USD")
		inv = self._invoice(currency="USD", subtotal=1000, tax=0, paid=1000)
		self._captured(inv)
		self.remote.fail_on.add("Payment Entry")
		self.assertTrue(erpnext_sync.sync_invoice(inv)["retry_scheduled"])
		self.assertTrue(frappe.db.get_value("Invoice", inv, "erpnext_invoice"))  # issued, kept

		erpnext_sync.sync_invoice(inv)
		self.assertEqual(len(self.remote.posts("Sales Invoice")), 1)
		self.assertEqual(len(self.remote.posts("Payment Entry")), 1)


class TestFailureIsolation(SyncTestCase):
	def test_sync_off_does_nothing(self):
		billing_team(TEAM, gstin=GSTIN)
		self.enterContext(sync_mode("Off"))
		self.assertEqual(erpnext_sync.sync_invoice(self._invoice())["skipped"], "sync_off")

	def test_team_without_a_customer_retries_later(self):
		billing_team(TEAM, gstin=GSTIN)
		frappe.db.set_value("Billing Profile", TEAM, "profile_id", None)
		with patch("central.billing.ingester.customer._enqueue"):
			out = erpnext_sync.sync_invoice(self._invoice())
		self.assertTrue(out["retry_scheduled"])
		self.assertEqual(self.remote.posted, [])

	def test_the_team_hears_of_its_tax_invoice_only_in_automatic_mode(self):
		billing_team(TEAM, gstin=GSTIN)
		with patch("central.billing.platform.notifications.notify") as notify:
			erpnext_sync.sync_invoice(inv := self._invoice())
			with sync_mode("Manual"):
				erpnext_sync.sync_invoice(self._invoice(month=9))
		notify.assert_called_once_with(TEAM, "Invoice Ready", reference_doctype="Invoice", reference_name=inv)

	def test_a_sync_already_running_is_not_repeated(self):
		billing_team(TEAM, gstin=GSTIN)
		self.lock.return_value = False
		self.assertEqual(erpnext_sync.sync_invoice(self._invoice())["skipped"], "running")
		self.assertEqual(self.remote.posted, [])

	def test_backoff_grows_then_alerts_ops(self):
		billing_team(TEAM, gstin=GSTIN)
		inv = self._invoice()
		results = []
		for _ in range(3):
			self.remote.fail_on.add("Sales Invoice")
			results.append(erpnext_sync.sync_invoice(inv))
		self.assertEqual([r.get("backoff_seconds") for r in results[:2]], [60, 120])
		doc = frappe.get_doc("Invoice", inv)
		self.assertEqual((doc.status, doc.erpnext_sync_status), ("Paid", "Failed"))
		comments = frappe.get_all(
			"Comment", {"reference_doctype": "Invoice", "reference_name": inv}, pluck="content"
		)
		self.assertTrue(any("ERPNext sync failed" in c for c in comments))

	def test_unbillable_and_unpaid_are_skipped(self):
		billing_team(TEAM, gstin=GSTIN)
		cost = self._invoice(month=5)
		frappe.db.set_value("Invoice", cost, "invoice_type", "Cost Report")
		unpaid = self._invoice(month=6)
		frappe.db.set_value("Invoice", unpaid, "status", "Outstanding")
		self.assertEqual(erpnext_sync.sync_invoice(cost)["skipped"], "not_billable")
		self.assertEqual(erpnext_sync.sync_invoice(unpaid)["skipped"], "not_paid")


class TestWhenItSyncs(SyncTestCase):
	def test_enqueued_after_commit(self):
		with patch("central.billing.ingester.erpnext_sync.frappe.enqueue") as enqueue:
			erpnext_sync.enqueue_invoice_sync("INV-1")
		self.assertTrue(enqueue.call_args.kwargs["enqueue_after_commit"])

	def test_an_invoice_the_wallet_pays_in_full_is_synced(self):
		from central.billing.revenue import credits
		from central.billing.revenue.invoicing.lifecycle import open_and_collect

		billing_team(TEAM, gstin=GSTIN)
		frappe.db.set_value("Tax Profile", TEAM, {"output_tax_type": "GST", "output_tax_rate": 18})
		inv = self._invoice(credit=0)
		frappe.db.set_value("Invoice", inv, "status", "Outstanding")
		credits.grant_promotional_credits(TEAM, 20000, "INR")
		with patch("central.billing.ingester.erpnext_sync.enqueue_invoice_sync") as enqueue:
			self.assertEqual(open_and_collect(inv)["status"], "Paid")
		enqueue.assert_called_once_with(inv)


class TestPromotionalCredit(SyncTestCase):
	def _mixed(self):
		"""1,000 + 180 GST: 500 promotional credit, 680 by card."""
		billing_team(TEAM, gstin=GSTIN)
		inv = self._invoice(subtotal=1000, tax=180, credit=500, paid=680)
		frappe.get_doc(
			{
				"doctype": "Payment Attempt",
				"invoice": inv,
				"team": TEAM,
				"gateway": "Stripe",
				"amount": 680,
				"currency": "INR",
				"status": "Captured",
				"gateway_transaction_id": "pi_mixed",
			}
		).insert(ignore_permissions=True)
		return inv

	def test_the_card_records_only_what_it_took(self):
		inv = self._mixed()
		erpnext_sync.sync_invoice(inv)
		payment = self.remote.posts("Payment Entry")[-1]
		self.assertEqual((payment["paid_amount"], payment["references"][0]["allocated_amount"]), (680, 680))

	def test_only_the_card_paid_share_is_invoiced(self):
		erpnext_sync.sync_invoice(self._mixed())
		self.assertEqual(self._sales_invoice()["items"][0]["rate"], 680)
		self.assertEqual(self.remote.posts("Journal Entry"), [])

	def test_sync_needs_no_promotional_account(self):
		inv = self._mixed()
		frappe.db.set_single_value("Billing Settings", "promotional_credit_account", None)
		frappe.clear_document_cache("Billing Settings", "Billing Settings")
		self.assertTrue(erpnext_sync.sync_invoice(inv)["synced"])

	def test_an_invoice_promotional_credit_pays_in_full_is_not_synced(self):
		billing_team(TEAM, gstin=GSTIN)
		inv = self._invoice(subtotal=1000, tax=180, credit=1180)

		out = erpnext_sync.sync_invoice(inv)

		self.assertEqual(out, {"skipped": "free_credit"})
		self.assertEqual(self.remote.posts("Sales Invoice"), [])
		self.assertEqual(frappe.db.get_value("Invoice", inv, "erpnext_sync_status"), "Not Required")


class TestItemPerService(SyncTestCase):
	def setUp(self):
		super().setUp()
		self._map("Plan Category", "VM Plans", "Cloud Server")
		self._map("Resource Type", "Tokens", "AI Tokens")

	def _map(self, doctype, name, item):
		before = frappe.db.get_value(doctype, name, "accounting_item")
		frappe.db.set_value(doctype, name, "accounting_item", item)
		self.addCleanup(frappe.db.set_value, doctype, name, "accounting_item", before)

	def _items(self, lines):
		billing_team(TEAM, gstin=GSTIN)
		subtotal = sum(line["amount"] for line in lines)
		erpnext_sync.sync_invoice(self._invoice(subtotal=subtotal, tax=0, lines=lines))
		return [(item["item_code"], item["description"]) for item in self._sales_invoice()["items"]]

	def test_each_line_takes_the_item_of_its_service(self):
		plan = make_plan("erp-sync-general", title="General 4 vCPU")
		month = {"period_from": "2026-08-01 00:00:00", "period_to": "2026-09-01 00:00:00"}
		lines = [
			{"plan": plan, "resource_type": "bundle", "amount": 5000, **month},
			{"resource_type": "Tokens", "unit": "tokens", "quantity": 1200000, "amount": 2000},
			{"resource_type": "Emails", "unit": "emails", "quantity": 100, "amount": 1000},
			{"resource_type": "Storage", "unit": "GB", "quantity": 0.004, "amount": 10},
		]

		self.assertEqual(
			self._items(lines),
			[
				("Cloud Server", "Cloud Server<br>General 4 vCPU · 1 Aug 2026 to 31 Aug 2026"),
				("AI Tokens", "AI Tokens<br>1,200,000 tokens"),
				# Emails and Storage both take the service item, so they share a row.
				("Cloud Hosting", "Cloud Hosting<br>100 emails<br>Storage · 0.004 GB"),
			],
		)

	def test_the_lines_of_one_server_print_as_one_row(self):
		plan = make_plan("erp-sync-general", title="General 4 vCPU")
		larger = make_plan("erp-sync-general-8", title="General 8 vCPU")
		server = {"resource_id": "vm-a", "title": "Web", "team": TEAM, "region": "ap-south-1"}
		frappe.get_doc({"doctype": "Virtual Machine", **server}).insert()
		service = make_billing_subscription(TEAM, "ap-south-1", plan)
		frappe.db.set_value(
			"Subscription", service, {"server_id": None, "service_subject": "svc-0123456789abcdef"}
		)
		first = {"period_from": "2026-08-01 00:00:00", "period_to": "2026-08-05 00:00:00"}
		rest = {"period_from": "2026-08-05 00:00:00", "period_to": "2026-09-01 00:00:00"}
		lines = [
			{
				"plan": plan,
				"resource_type": "bundle",
				"subscription_resource": "vm-a",
				"amount": 600,
				**first,
			},
			# vm-b has no Virtual Machine record any more, so its row falls back to its ID.
			{
				"plan": plan,
				"resource_type": "bundle",
				"subscription_resource": "vm-b",
				"amount": 1000,
				**first,
			},
			{
				"plan": larger,
				"resource_type": "bundle",
				"subscription_resource": "vm-a",
				"amount": 4000,
				**rest,
			},
			{
				"resource_type": "Tokens",
				"subscription_resource": "svc-0123456789abcdef",
				"project": "p-1",
				"project_title": '<b>"Shop"</b>',
				"amount": 200,
			},
		]
		billing_team(TEAM, gstin=GSTIN)
		erpnext_sync.sync_invoice(self._invoice(subtotal=5800, tax=0, lines=lines))
		sales_invoice = self._sales_invoice()

		def money(amount):
			return frappe.utils.fmt_money(amount, currency="INR")

		self.assertEqual(
			[(row["item_code"], row["description"], row["rate"]) for row in sales_invoice["items"]],
			[
				(
					"Cloud Server",
					"<br>".join(
						(
							"Cloud Server · Web",
							"General 4 vCPU · 1 Aug 2026 to 4 Aug 2026",
							"General 8 vCPU · 5 Aug 2026 to 31 Aug 2026",
						)
					),
					4600,
				),
				("Cloud Server", "Cloud Server · vm-b<br>General 4 vCPU · 1 Aug 2026 to 4 Aug 2026", 1000),
				("AI Tokens", 'AI Tokens · &lt;b&gt;"Shop"&lt;/b&gt;<br>Tokens', 200),
			],
		)
		printed = json.loads(sales_invoice["frappe_cloud_invoice"])["items"]
		self.assertEqual(
			[
				(row["document_name"], row["plan"], row["quantity"], row["rate"], row["amount"])
				for row in printed
			],
			[
				("vm-a", larger, 1, 4600, 4600),
				("vm-b", plan, 1, 1000, 1000),
				("svc-0123456789abcdef", "", 1, 200, 200),
			],
		)
		# Only the PDF shows the amount of each line: promotional credit reprices the Sales Invoice row.
		self.assertEqual(
			printed[0]["description"],
			"Cloud Server · Web"
			f"<br>General 4 vCPU · 1 Aug 2026 to 4 Aug 2026 · {money(600)}"
			f"<br>General 8 vCPU · 5 Aug 2026 to 31 Aug 2026 · {money(4000)}",
		)
		self.assertEqual(
			[row["description"] for row in printed[1:]],
			[row["description"] for row in sales_invoice["items"][1:]],
		)

	def test_a_usage_line_after_the_plan_keeps_the_row_plan(self):
		plan = make_plan("erp-sync-general", title="General 4 vCPU")
		self._map("Resource Type", "Storage", "Cloud Server")
		server = {"subscription_resource": "vm-a", "amount": 100}
		lines = [
			{"plan": plan, "resource_type": "bundle", **server},
			{"resource_type": "Storage", "unit": "GB", "quantity": 20, **server},
		]
		self._items(lines)

		printed = json.loads(self._sales_invoice()["frappe_cloud_invoice"])["items"]
		self.assertEqual([row["plan"] for row in printed], [plan])

	def test_a_composed_server_takes_the_item_of_its_category(self):
		make_billing_subscription(
			TEAM,
			"ap-south-1",
			plan=None,
			pricing_mode="Composed",
			sub_category="General",
			resource_id="vm-composed",
			includes=[{"resource_type": "Compute", "quantity": 2, "unit": "vCPU"}],
		)
		line = {"resource_type": "bundle", "subscription_resource": "vm-composed", "amount": 3000}

		self.assertEqual(self._items([line])[0][0], "Cloud Server")
