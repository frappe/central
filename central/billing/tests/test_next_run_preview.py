# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt

from unittest.mock import patch

import frappe

from central.billing.projection import batch, engine, next_run
from central.billing.report.next_run_preview import next_run_preview
from central.billing.revenue import credits
from central.billing.tests.utils import (
	BillingTestCase,
	add_segment,
	complete_billing_profile,
	ensure_team,
	give_team_a_card,
	make_billing_subscription,
	make_plan,
)

READY = "team-next-run-ready"
UNREADY = "team-next-run-unready"
BROKEN = "team-next-run-broken"
PLAN = "bundle-next-run"
MINIMUM = "central.billing.revenue.invoicing.generate.settings.minimum_invoice_amount"


def projection(total=1000.0, currency="INR", invoice_type="Billable", has_waivers=False, drafts=()):
	"""A projected bill of `total`, after unissued `drafts` of the amounts given."""
	invoice = {
		"total": total,
		"tds_amount": 0,
		"output_tax_amount": 0,
		"invoice_type": invoice_type,
		"has_waivers": has_waivers,
	}
	return {
		"invoice": invoice if total else None,
		"unissued": {
			"collectable": sum(drafts),
			"gst": 0.0,
			"drafts": [{"collectable": amount, "gst": 0.0} for amount in drafts],
		},
		"currency": currency,
		"calendar": {
			"opens_on": frappe.utils.add_days(frappe.utils.nowdate(), 1),
			"due_on": frappe.utils.add_days(frappe.utils.nowdate(), 30),
		},
		"as_of": frappe.utils.nowdate(),
	}


class TestNextRunPreview(BillingTestCase):
	def setUp(self):
		super().setUp()
		make_plan(PLAN)
		for team in (READY, UNREADY, BROKEN):
			ensure_team(team)
			sub = make_billing_subscription(team, "ap-south-1", PLAN, billing_cycle="Monthly")
			add_segment(sub, "Created", 1000, "2026-01-01 00:00:00")
		complete_billing_profile(READY)
		give_team_a_card(READY)
		complete_billing_profile(UNREADY)
		frappe.db.set_value("Billing Profile", UNREADY, "legal_name", None)

	def test_each_team_gets_the_outcome_the_run_reaches_first(self):
		cases = [
			("no bill", READY, projection(total=0), next_run.NOTHING_TO_BILL, None),
			("no currency", READY, projection(currency=None), next_run.WILL_FAIL, None),
			("below minimum", READY, projection(total=5), next_run.BELOW_MINIMUM, None),
			(
				"waived period below minimum",
				READY,
				projection(total=5, has_waivers=True),
				next_run.WILL_CHARGE,
				None,
			),
			("free trial", READY, projection(invoice_type="Cost Report"), next_run.NOTHING_TO_BILL, None),
			("no billing details", UNREADY, projection(), next_run.HELD, "Billing Details"),
			("card on file", READY, projection(), next_run.WILL_CHARGE, None),
		]
		with patch(MINIMUM, return_value=10):
			for label, team, projected, expected, reason in cases:
				with self.subTest(label):
					result = next_run.outcome(team, projected)
					self.assertEqual(result["next_run"], expected)
					if reason:
						self.assertEqual(result["next_run_reason"], reason)

		# A preview only asks: it never sends the request for billing details.
		self.assertFalse(frappe.db.exists("Billing Notification Log", {"team": UNREADY}))

	def test_credit_is_drawn_before_the_card_is_asked(self):
		credits.grant_promotional_credits(READY, 400, "INR")
		self.assertEqual(next_run.outcome(READY, projection())["to_charge"], 600)

		credits.grant_promotional_credits(READY, 600, "INR")
		self.assertEqual(next_run.outcome(READY, projection())["next_run"], next_run.CREDIT_COVERS_IT)

	def test_a_team_with_only_a_draft_is_charged_for_it(self):
		outcome = next_run.outcome(READY, projection(total=0, drafts=[500]))

		self.assertEqual((outcome["next_run"], outcome["to_charge"]), (next_run.WILL_CHARGE, 500))
		self.assertEqual(outcome["next_run_reason"], "Includes ₹ 500.00 for invoices not issued yet.")

	def test_to_charge_adds_what_credit_leaves_of_the_draft_and_the_bill(self):
		credits.grant_promotional_credits(READY, 300, "INR")

		# The draft takes the 300 of credit first, and the card pays the 200 it leaves and the bill.
		self.assertEqual(next_run.outcome(READY, projection(drafts=[500]))["to_charge"], 1200)

	def test_a_draft_over_the_limit_fails_while_the_bill_fits(self):
		frappe.db.set_value("Payment Method", {"team": READY}, "mandate_max_amount", 2000)

		outcome = next_run.outcome(READY, projection(drafts=[3000]))

		self.assertEqual(outcome["next_run"], next_run.WILL_FAIL)
		self.assertEqual(outcome["next_run_reason"], "Over the silent-debit threshold")

	def test_a_rolled_batch_adds_what_credit_leaves_of_the_drafts(self):
		months = [
			{"invoice": None, "settlement": {"shortfall": 100.0}, "unissued": {"shortfall": 40.0}},
			{"invoice": None, "settlement": {"shortfall": 10.0}, "unissued": None},
		]
		rolled = {"months": months, "ends": {"balance": 0.0}, "currency": "INR"}
		batch_doc = frappe._dict(
			name="rolled", months=2, period_start="2026-09-01", as_of="2026-08-06", is_next_run=0
		)

		with patch.object(engine, "project_months", return_value=rolled):
			row = batch._summarise_live(READY, batch_doc)

		self.assertEqual(row["shortfall"], 150.0)

	def test_the_report_lists_last_nights_dry_run_worst_first(self):
		real_project = engine.project

		def project(team, *args, **kwargs):
			if team == BROKEN:
				raise frappe.ValidationError("rating failed")
			return real_project(team, *args, **kwargs)

		doc = frappe.get_doc(
			{
				"doctype": "Billing Projection Batch",
				"as_of": frappe.utils.nowdate(),
				"period_start": frappe.utils.get_first_day(frappe.utils.nowdate()),
				"months": 1,
				"batch_state": "Queued",
				"is_next_run": 1,
				"teams_expected": 3,
			}
		).insert(ignore_permissions=True)
		with patch.object(engine, "project", side_effect=project):
			batch.run_batch(doc.name, teams=[READY, UNREADY, BROKEN])

		_columns, rows, message, _chart, summary = next_run_preview.execute({})

		self.assertEqual(
			[(row.team, row.next_run) for row in rows],
			[(BROKEN, next_run.WILL_FAIL), (UNREADY, next_run.HELD), (READY, next_run.WILL_CHARGE)],
		)
		self.assertEqual(rows[0].next_run_reason, "rating failed")
		self.assertIn("for the run on", message)
		cards = {card["label"]: card["value"] for card in summary}
		self.assertEqual(cards["To Charge (INR)"], rows[2].to_charge)
