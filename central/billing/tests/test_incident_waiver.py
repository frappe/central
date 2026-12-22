# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""An incident waiver takes the plan price and the usage of some days off a team's bill."""

from unittest.mock import patch

import frappe
from frappe.client import validate_link_and_fetch

from central.billing.api import dashboard
from central.billing.api.admin.corrections import search_team_subscriptions
from central.billing.report.incident_waivers import incident_waivers
from central.billing.revenue import credits, invoicing
from central.billing.revenue.invoicing.cut import cut_invoice
from central.billing.revenue.invoicing.lifecycle import open_and_collect
from central.billing.tests.test_billing import CLUSTER, PLAN, TEAM, BillingTestBase
from central.billing.tests.test_bundled_buckets import TEAM as BUCKET_TEAM
from central.billing.tests.test_charges import stub_adapter
from central.billing.tests.test_commitments import make_commitment
from central.billing.tests.test_usage_month_invoicing import JULY_PERIOD, JUNE_PERIOD, StorageMonthsFixture
from central.billing.tests.utils import BillingTestCase, add_segment, make_billing_subscription, make_user

OTHER_TEAM = "team-waiver-other"
MINIMUM = "central.billing.settings.minimum_invoice_amount"
SUBSCRIPTION_SEARCH = "central.billing.api.admin.corrections.search_team_subscriptions"


def waive(subscriptions, from_date, to_date, team=TEAM):
	return frappe.get_doc(
		{
			"doctype": "Billing Waiver",
			"team": team,
			"from_date": from_date,
			"to_date": to_date,
			"reason": "Region outage",
			"subscriptions": [{"subscription": name} for name in subscriptions],
		}
	).insert()


def june_invoice():
	return frappe.get_doc("Invoice", invoicing.generate_team_invoice(TEAM, *JUNE_PERIOD))


def report_rows():
	return incident_waivers.execute({"from_date": "2026-06-01", "to_date": "2026-06-30", "team": TEAM})[1]


class TestPlanWaiver(BillingTestBase):
	"""The server runs all of June at 3000 a month, so a day costs 100."""

	def setUp(self):
		super().setUp()
		add_segment(self.sub, "Created", 3000, "2026-06-01 00:00:00")

	def plan_lines(self, invoice, subscription):
		server = frappe.db.get_value("Subscription", subscription, "server_id")
		return sorted(
			(str(line.period_from), str(line.period_to), line.amount)
			for line in invoice.items
			if line.subscription_resource == server
		)

	def test_waived_days_split_the_plan_line_and_another_subscription_bills_in_full(self):
		other = make_billing_subscription(TEAM, CLUSTER, PLAN, billing_cycle="Monthly")
		add_segment(other, "Created", 1500, "2026-06-01 00:00:00")
		waiver = waive([self.sub], "2026-06-05", "2026-06-14")

		invoice = june_invoice()

		self.assertEqual(
			self.plan_lines(invoice, self.sub),
			[
				("2026-06-01 00:00:00", "2026-06-05 00:00:00", 400),
				("2026-06-15 00:00:00", "2026-07-01 00:00:00", 1600),
			],
		)
		self.assertEqual(
			self.plan_lines(invoice, other), [("2026-06-01 00:00:00", "2026-07-01 00:00:00", 1500)]
		)
		(row,) = invoice.waivers
		self.assertEqual(
			(
				row.waiver,
				row.subscription,
				str(row.from_date),
				str(row.to_date),
				row.days,
				row.plan_price_waived,
			),
			(waiver.name, self.sub, "2026-06-05", "2026-06-14", 10, 1000),
		)
		self.assertEqual((invoice.subtotal, invoice.plan_price_waived), (3500, 1000))
		(shown,) = dashboard.get_invoice(invoice.name)["waivers"]
		self.assertEqual((shown["from_date"], shown["plan_price_waived"]), ("2026-06-05", 1000))

	def test_a_fully_waived_month_is_issued_at_zero_as_paid_and_is_not_sent_to_accounting(self):
		waive([self.sub], "2026-06-01", "2026-06-30")

		invoice = june_invoice()
		open_and_collect(invoice.name)

		invoice.reload()
		self.assertEqual(
			(invoice.total, invoice.status, invoice.erpnext_sync_status, invoice.plan_price_waived),
			(0, "Paid", "Not Required", 3000),
		)

	def test_the_plan_price_waived_counts_toward_the_commitment_floor(self):
		make_commitment(TEAM, floor=3000, discount_pct=10)
		self.addCleanup(frappe.db.delete, "Commitment", {"team": TEAM})
		waive([self.sub], "2026-06-21", "2026-06-30")

		invoice = june_invoice()

		# 2000 billed and 1000 waived meet the floor. The discount is on what is billed only.
		self.assertEqual((invoice.subtotal, invoice.commitment_discount), (2000, 200))

	def test_a_waiver_on_days_the_subscription_did_not_run_makes_no_row_and_the_period_is_written_off(self):
		add_segment(self.sub, "Cancelled", None, "2026-06-10 00:00:00")
		waive([self.sub], "2026-06-15", "2026-06-20")

		# The 900 of June 1 to 9 is below the minimum, and the waiver takes no charge off.
		with patch(MINIMUM, return_value=5000):
			self.assertIsNone(invoicing.generate_team_invoice(TEAM, *JUNE_PERIOD))

		outcome = frappe.db.get_value(
			"Billing Run Team", {"team": TEAM, "period_end": JUNE_PERIOD[1]}, "outcome"
		)
		self.assertEqual(outcome, "Below Minimum")

	def test_a_row_shows_only_the_days_the_waiver_took_a_charge_off(self):
		add_segment(self.sub, "Cancelled", None, "2026-06-10 00:00:00")
		waive([self.sub], "2026-06-05", "2026-06-14")

		(row,) = june_invoice().waivers
		self.assertEqual(
			(str(row.from_date), str(row.to_date), row.days, row.plan_price_waived),
			("2026-06-05", "2026-06-09", 5, 500),
		)

	def test_a_pause_inside_the_waiver_makes_a_row_for_each_run_of_waived_days(self):
		add_segment(self.sub, "Paused", 0, "2026-06-07 00:00:00")
		add_segment(self.sub, "Resumed", 6000, "2026-06-13 00:00:00")
		waive([self.sub], "2026-06-05", "2026-06-14")

		invoice = june_invoice()

		# A day costs 100 before the pause and 200 after it. With no waiver, June bills 4200.
		self.assertEqual(
			[
				(str(row.from_date), str(row.to_date), row.days, row.plan_price_waived)
				for row in invoice.waivers
			],
			[("2026-06-05", "2026-06-06", 2, 200), ("2026-06-13", "2026-06-14", 2, 400)],
		)
		self.assertEqual((invoice.subtotal, invoice.plan_price_waived), (3600, 600))

	def test_a_waiver_reissues_the_outstanding_invoice_of_its_days(self):
		issued = june_invoice()
		with stub_adapter():
			open_and_collect(issued.name, collect=False)

		waiver = waive([self.sub], "2026-06-05", "2026-06-14")

		self.assertEqual(frappe.db.get_value("Invoice", issued.name, "status"), "Cancelled")
		reissued = frappe.get_doc("Invoice", {"team": TEAM, "status": ["!=", "Cancelled"]})
		self.assertEqual((reissued.subtotal, [row.waiver for row in reissued.waivers]), (2000, [waiver.name]))

	def test_the_report_shows_the_runs_of_a_reissued_invoice_once(self):
		first = waive([self.sub], "2026-06-05", "2026-06-14")
		issued = june_invoice()
		with stub_adapter():
			open_and_collect(issued.name, collect=False)

		second = waive([self.sub], "2026-06-20", "2026-06-24")

		rows = report_rows()
		reissued = frappe.db.get_value("Invoice", {"team": TEAM, "status": ["!=", "Cancelled"]})
		self.assertEqual(
			[(row.invoice, row.waiver, row.subscription, row.days, row.plan_price_waived) for row in rows],
			[(reissued, first.name, self.sub, 10, 1000), (reissued, second.name, self.sub, 5, 500)],
		)

	def test_the_report_leaves_out_a_waived_invoice_as_the_month_snapshot_does(self):
		waive([self.sub], "2026-06-05", "2026-06-14")
		invoice = june_invoice()
		frappe.db.set_value("Invoice", invoice.name, "status", "Waived")  # as for an internal team

		self.assertEqual(report_rows(), [])

	def test_a_paid_invoice_of_its_days_refuses_the_waiver_and_nothing_is_made(self):
		credits.purchase(TEAM, 3000, "INR")
		paid = june_invoice()
		open_and_collect(paid.name)

		with self.assertRaises(frappe.ValidationError) as refusal:
			waive([self.sub], "2026-06-05", "2026-06-14")

		self.assertIn(paid.name, str(refusal.exception))
		self.assertIn("Refund Part", str(refusal.exception))
		self.assertFalse(frappe.db.exists("Billing Waiver", {"team": TEAM}))
		self.assertEqual(frappe.db.get_value("Invoice", paid.name, "status"), "Paid")

	def test_cancel_reissues_the_unpaid_invoice_that_applied_the_waiver_and_a_paid_one_refuses(self):
		waiver = waive([self.sub], "2026-06-05", "2026-06-14")
		invoice = june_invoice()

		frappe.db.set_value("Invoice", invoice.name, "status", "Paid")
		with self.assertRaises(frappe.ValidationError) as refusal:
			frappe.get_doc("Billing Waiver", waiver.name).cancel_waiver()
		self.assertIn(invoice.name, str(refusal.exception))
		self.assertEqual(frappe.db.get_value("Billing Waiver", waiver.name, "status"), "Active")

		frappe.db.set_value("Invoice", invoice.name, "status", "Outstanding")
		# A copy loaded before the cancel, as a second request that waited for the team holds.
		stale = frappe.get_doc("Billing Waiver", waiver.name)
		frappe.get_doc("Billing Waiver", waiver.name).cancel_waiver()

		reissued = frappe.get_doc("Invoice", {"team": TEAM, "status": ["!=", "Cancelled"]})
		self.assertEqual(
			(frappe.db.get_value("Invoice", invoice.name, "status"), reissued.subtotal, reissued.waivers),
			("Cancelled", 3000, []),
		)
		self.assertEqual(frappe.db.get_value("Billing Waiver", waiver.name, "status"), "Cancelled")

		with self.assertRaisesRegex(frappe.ValidationError, "already cancelled"):
			stale.cancel_waiver()
		self.assertEqual(
			frappe.get_all("Invoice", {"team": TEAM, "status": ["!=", "Cancelled"]}, pluck="name"),
			[reissued.name],
		)

	def test_only_an_operator_creates_or_cancels_a_waiver(self):
		name = waive([self.sub], "2026-06-05", "2026-06-14").name
		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(make_user())

		with self.subTest("create"), self.assertRaises(frappe.PermissionError):
			waive([self.sub], "2026-06-20", "2026-06-25")
		with self.subTest("cancel"), self.assertRaises(frappe.PermissionError):
			frappe.get_doc("Billing Waiver", name).cancel_waiver()

	def test_the_subscription_search_finds_a_paused_subscription_of_the_team_for_an_operator_only(self):
		frappe.db.set_value("Subscription", self.sub, "enabled", 0)
		other_team = make_billing_subscription(OTHER_TEAM, CLUSTER, PLAN)
		team_filter = {"team": TEAM}

		picker = search_team_subscriptions("Subscription", "", "name", 0, 20, team_filter)
		self.assertEqual([row[0] for row in picker], [self.sub])
		# The form checks a typed name through the same query.
		for name, found in ((self.sub, {"name": self.sub}), (other_team, {})):
			with self.subTest(typed=name):
				self.assertEqual(
					validate_link_and_fetch(
						"Subscription", name, query=SUBSCRIPTION_SEARCH, filters=team_filter
					),
					found,
				)

		self.addCleanup(frappe.set_user, "Administrator")
		frappe.set_user(make_user())
		with self.assertRaises(frappe.PermissionError):
			search_team_subscriptions("Subscription", "", "name", 0, 20, team_filter)

	def test_a_saved_waiver_cannot_be_changed_or_deleted(self):
		name = waive([self.sub], "2026-06-05", "2026-06-14").name
		other = make_billing_subscription(TEAM, CLUSTER, PLAN)

		for field, change in (
			("reason", lambda doc: doc.set("reason", "Another reason")),
			("subscriptions", lambda doc: doc.append("subscriptions", {"subscription": other})),
			("status", lambda doc: doc.set("status", "Cancelled")),
		):
			with self.subTest(field=field), self.assertRaises(frappe.ValidationError):
				doc = frappe.get_doc("Billing Waiver", name)
				change(doc)
				doc.save()
		with self.assertRaises(frappe.ValidationError):
			# The System Manager has no delete permission; the controller refuses a forced delete too.
			frappe.delete_doc("Billing Waiver", name, ignore_permissions=True)

	def test_a_waiver_refuses_reversed_dates_a_repeated_and_another_teams_subscription(self):
		other_team = make_billing_subscription(OTHER_TEAM, CLUSTER, PLAN)
		for case, subscriptions, from_date in (
			("reversed dates", [self.sub], "2026-06-15"),
			("repeated subscription", [self.sub, self.sub], "2026-06-01"),
			("another team", [self.sub, other_team], "2026-06-01"),
		):
			with self.subTest(case), self.assertRaises(frappe.ValidationError):
				waive(subscriptions, from_date, "2026-06-14")

	def test_a_cut_bills_the_days_around_the_waiver_and_the_month_end_bills_the_rest(self):
		credits.purchase(TEAM, 800, "INR")
		waive([self.sub], "2026-06-05", "2026-06-14")

		with self.freeze_time("2026-06-18 10:00:00"), stub_adapter():
			cut = frappe.get_doc("Invoice", cut_invoice(TEAM, "address change")["invoice"])
		rest = june_invoice()

		self.assertEqual((cut.subtotal, cut.plan_price_waived, cut.status), (800, 1000, "Paid"))
		self.assertEqual((str(rest.period_start), rest.subtotal, rest.waivers), ("2026-06-19", 1200, []))


class TestWaiverCommitment(BillingTestBase):
	def test_a_fully_waived_part_month_meets_a_floor_equal_to_its_plan_price(self):
		add_segment(self.sub, "Created", 1500, "2026-07-16 00:00:00")
		commitment = make_commitment(TEAM, floor=1500, discount_pct=10, started_at="2026-07-16")
		self.addCleanup(frappe.db.delete, "Commitment", {"team": TEAM})
		waive([self.sub], "2026-07-16", "2026-07-31")

		invoice = frappe.get_doc("Invoice", invoicing.generate_team_invoice(TEAM, "2026-07-16", "2026-07-31"))

		# 16 of 31 days: the plan line rounds to 774.19, below the floor share of 774.1935.
		self.assertEqual((invoice.plan_price_waived, invoice.commitment_clawback), (774.19, 0))
		self.assertEqual(frappe.db.get_value("Commitment", commitment, "status"), "Active")


class TestUsageWaiver(StorageMonthsFixture, BillingTestCase):
	"""The team bucket holds 30 GB at 2.5 a GB-month, so a whole month bills 75."""

	def setUp(self):
		self.set_up_storage_months()

	def test_waived_usage_days_are_not_billed_and_a_late_value_on_one_is_not_billed_later(self):
		subscription = self.team_bucket.subscription
		waiver = waive([subscription], "2026-06-01", "2026-06-10", team=BUCKET_TEAM)
		for day in range(1, 31):
			if day != 5:
				self.read_team_bucket(f"2026-06-{day:02d}", 30)

		june = self.storage_amounts(JUNE_PERIOD)
		self.read_team_bucket("2026-06-05", 30)
		july = self.storage_amounts(JULY_PERIOD)

		self.assertEqual((june.get(self.team_subject), july.get(self.team_subject)), (50, None))
		# The bucket has no plan, so its rows count the 9 waived days with usage, June 1 to 4 and 6 to 10, not June 5.
		self.assertEqual(
			frappe.get_all("Invoice Waiver", {"waiver": waiver.name}, pluck="days", order_by="idx asc"),
			[4, 5],
		)
		month = frappe.get_value(
			"Usage Month",
			{"subscription": subscription, "month": JUNE_PERIOD[0], "counted_at": ["is", "set"]},
			["waived", "open_days"],
			as_dict=True,
		)
		self.assertEqual((month.waived, month.open_days), ((1 << 10) - 1, 0))

	def test_cancel_reissues_a_later_invoice_that_left_out_a_waived_late_day_and_it_bills_the_day(self):
		name = waive([self.team_bucket.subscription], "2026-06-05", "2026-06-05", team=BUCKET_TEAM).name
		for day in range(1, 31):
			if day != 5:
				self.read_team_bucket(f"2026-06-{day:02d}", 30)
		self.storage_amounts(JUNE_PERIOD)
		self.read_team_bucket("2026-06-05", 30)
		# The July invoice leaves out the late value of June 5 and has no waiver row, as June 5 is not in July.
		self.assertIsNone(self.storage_amounts(JULY_PERIOD).get(self.team_subject))
		july = frappe.db.get_value("Invoice", {"team": BUCKET_TEAM, "period_start": JULY_PERIOD[0]})
		frappe.db.set_value("Invoice", july, "status", "Outstanding")

		frappe.get_doc("Billing Waiver", name).cancel_waiver()

		reissued = frappe.db.get_value(
			"Invoice", {"team": BUCKET_TEAM, "period_start": JULY_PERIOD[0], "status": ["!=", "Cancelled"]}
		)
		storage = frappe.get_all(
			"Invoice Line Item",
			{"parent": reissued, "subscription_resource": self.team_subject, "resource_type": "Storage"},
			pluck="amount",
		)
		self.assertEqual((frappe.db.get_value("Invoice", july, "status"), storage), ("Cancelled", [2.5]))

	def test_a_later_invoice_that_billed_late_usage_of_a_waived_day_is_reissued_and_a_paid_one_refuses(self):
		subscription = self.team_bucket.subscription
		for day in range(1, 31):
			if day != 5:
				self.read_team_bucket(f"2026-06-{day:02d}", 30)
		self.storage_amounts(JUNE_PERIOD)
		self.read_team_bucket("2026-06-05", 30)
		# June is closed, so the July invoice bills the late value of June 5: 30 GB for a day is 2.5.
		self.assertEqual(self.storage_amounts(JULY_PERIOD).get(self.team_subject), 2.5)
		july = frappe.db.get_value("Invoice", {"team": BUCKET_TEAM, "period_start": JULY_PERIOD[0]})

		frappe.db.set_value("Invoice", july, "status", "Paid")
		with self.assertRaises(frappe.ValidationError) as refusal:
			waive([subscription], "2026-06-05", "2026-06-05", team=BUCKET_TEAM)
		self.assertIn(july, str(refusal.exception))
		self.assertFalse(frappe.db.exists("Billing Waiver", {"team": BUCKET_TEAM}))

		frappe.db.set_value("Invoice", july, "status", "Outstanding")
		waive([subscription], "2026-06-05", "2026-06-05", team=BUCKET_TEAM)

		reissued = frappe.db.get_value(
			"Invoice", {"team": BUCKET_TEAM, "period_start": JULY_PERIOD[0], "status": ["!=", "Cancelled"]}
		)
		storage = frappe.get_all(
			"Invoice Line Item",
			{"parent": reissued, "subscription_resource": self.team_subject, "resource_type": "Storage"},
		)
		self.assertEqual((frappe.db.get_value("Invoice", july, "status"), storage), ("Cancelled", []))
