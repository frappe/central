# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""A forecast prices only the days that no invoice bills yet, and reads a month of usage in its parts."""

import frappe

from central.billing.api.dashboard import spend
from central.billing.api.dashboard._shared import _rollup_allowance
from central.billing.api.dashboard.invoices import _previous_month, get_forecast
from central.billing.api.dashboard.outlook import get_next_payment
from central.billing.payments.top_up_reminders import _get_unissued_last_bill
from central.billing.projection import engine, estimate, next_run
from central.billing.revenue import credits, usage_recount
from central.billing.revenue.invoicing.generate import generate_team_invoice, team_clusters
from central.billing.revenue.metering import USAGE_ROLLUP
from central.billing.revenue.rollup_updates import correct_terms
from central.billing.tests.test_bundled_buckets import CLUSTER, SERVER, STORAGE_PLAN, TEAM
from central.billing.tests.test_incident_waiver import waive
from central.billing.tests.test_usage_month_invoicing import StorageMonthsFixture
from central.billing.tests.utils import BillingTestCase

CUT = ("2026-06-01", "2026-06-15")
JUNE = ("2026-06-01", "2026-06-30")
TODAY = "2026-06-20"


class ForecastFixture(StorageMonthsFixture):
	"""The backup bucket holds 100 GB with a 40 GB daily bundle, so a day bills 60 GB at 2.5 a GB-month: 5.
	The team bucket holds 30 GB and shares the plan's 20 GB a month."""

	def set_up_forecast(self):
		self.set_up_storage_months()
		frappe.db.set_value("Plan Category", "Remote Storage", "pricing_mode", "Grandfathered")
		frappe.db.set_value(
			"Plan Includes", {"parent": STORAGE_PLAN, "resource_type": "Storage"}, "quantity", 20
		)

	def read_days(self, first: int, last: int) -> None:
		for day in range(first, last + 1):
			self.read(f"2026-06-{day:02d}", 100)
			self.read_team_bucket(f"2026-06-{day:02d}", 30)

	def recount(self) -> None:
		"""The hourly recount rates what landed since the last invoice."""
		for subscription in (self.subscription, self.team_bucket.subscription):
			usage_recount.recount_month(subscription, "Storage", "2026-06-01")

	def cut_then_read_to_today(self) -> str:
		self.read_days(1, 15)
		cut = generate_team_invoice(TEAM, *CUT)
		self.read_days(16, 20)
		self.recount()
		return cut

	def project(self) -> dict:
		return engine.project(TEAM, *JUNE, today=TODAY, guarded=False)

	def report_total(self, resource_type: str, month: str, quantity: float, allowance: float) -> None:
		"""A total that a service reports for the server's whole month at 0.5 a GB. `month` is its first day."""
		frappe.get_doc(
			{
				"doctype": "Usage Rollup",
				"resource_id": SERVER,
				"team": TEAM,
				"cluster": CLUSTER,
				"resource_type": resource_type,
				"meter_type": "Counter",
				"period_start": f"{month} 00:00:00",
				"period_end": f"{frappe.utils.get_last_day(month)} 23:59:59",
				"quantity": quantity,
				"unit": "GB",
				"currency": "INR",
				"locked_allowance": allowance,
				"locked_rate": 0.5,
				"idempotency_key": f"{SERVER}:{resource_type}:{month}:",
				"sequence": 0,
			}
		).insert()


def credits_shortfall(outcome) -> frappe._dict | None:
	return next((f for f in outcome["findings"] if f["finding"] == "credits_shortfall"), None)


def storage_lines(projection: dict) -> dict:
	lines = (projection["invoice"] or {}).get("lines") or []
	return {
		line["subscription_resource"]: line["amount"] for line in lines if line["resource_type"] == "Storage"
	}


class TestForecastAfterACut(ForecastFixture, BillingTestCase):
	def setUp(self):
		self.set_up_forecast()

	def test_the_forecast_starts_on_the_day_after_the_cut(self):
		self.cut_then_read_to_today()

		projection = self.project()

		# Only the part from the 16th: 5 days landed at 5 a day, scaled over its 15 days.
		# The team bucket's part has 5 GB-months against the 5 GB the cut left, so nothing is over.
		self.assertEqual(projection["period_start"], "2026-06-16")
		self.assertEqual(storage_lines(projection), {SERVER: 75.0})
		days = {line["days"] for line in projection["invoice"]["lines"] if line["resource_type"] != "Storage"}
		self.assertEqual(days, {15})

	def test_the_forecast_names_what_the_cut_billed_so_an_alert_reads_the_whole_month(self):
		# A budget alert compares spend before tax, so the cut is taxed to tell its subtotal from its total.
		frappe.db.set_value("Tax Profile", TEAM, "output_tax_rate", 18)
		cut = self.cut_then_read_to_today()

		with self.freeze_time(TODAY):
			forecast = get_forecast(TEAM)

		subtotal, total = frappe.db.get_value("Invoice", cut, ["subtotal", "total"])
		self.assertEqual(forecast["invoiced_subtotal"], subtotal)
		self.assertNotEqual(forecast["invoiced_subtotal"], total)

	def test_a_month_an_invoice_bills_to_its_last_day_has_nothing_left_to_forecast(self):
		self.read_days(1, 3)
		# Issued, so the run has no draft of the month left to open either.
		issued = {"due_date": TODAY, "payment_date": TODAY, "suspends_on": "2026-07-20"}
		frappe.db.set_value("Invoice", generate_team_invoice(TEAM, *JUNE), issued)

		projection = self.project()

		self.assertTrue(projection["is_billed"])
		self.assertIsNone(projection["invoice"])
		self.assertEqual(next_run.outcome(TEAM, projection)["next_run"], next_run.NOTHING_TO_BILL)

	def test_a_waived_day_is_left_out_of_the_run_rate(self):
		waive([self.subscription], "2026-06-05", "2026-06-08", team=TEAM)
		self.read_days(1, 20)
		self.recount()

		projection = self.project()

		# 16 unwaived days landed at 5 a day, projected over the 26 unwaived days of June.
		self.assertEqual(storage_lines(projection)[SERVER], 130.0)

	def test_a_meter_that_moved_subscription_takes_the_waived_days_of_its_latest(self):
		self.cut_then_read_to_today()
		# The backup bucket billed up to the cut on another subscription. Its old parts sort after the part
		# from the 16th, so a read in name order meets them last.
		old_parts = frappe.get_all(
			"Usage Month",
			filters={"subscription": self.subscription, "resource_type": "Storage", "from_day": 1},
			pluck="name",
		)
		for index, name in enumerate(old_parts):
			moved = {"name": f"zz-moved-{index}", "subscription": self.team_bucket.subscription}
			frappe.db.set_value("Usage Month", name, moved, update_modified=False)
		waive([self.subscription], "2026-06-22", "2026-06-23", team=TEAM)

		lines = estimate.metered_lines(TEAM, team_clusters(TEAM), "2026-06-16", "2026-06-30", today=TODAY)

		# 5 days landed at 5 a day, projected over the 13 days from the 16th that the waiver leaves.
		server = {line["subscription_resource"]: line["amount"] for line in lines}[SERVER]
		self.assertEqual(server, 65.0)

	def test_a_newer_subscription_wins_over_a_part_from_the_same_day(self):
		self.cut_then_read_to_today()
		# The meter's newer subscription has a part from the same day, written before the old one's part.
		newer = self.team_bucket.subscription
		frappe.db.set_value("Subscription", newer, "creation", "2030-01-01", update_modified=False)
		part = frappe.get_doc(
			"Usage Month", {"subscription": self.subscription, "resource_type": "Storage", "from_day": 16}
		)
		tie = frappe.copy_doc(part)
		tie.update({"name": "aa-tie", "subscription": newer, "counted_at": None, "creation": "2026-06-01"})
		tie.db_insert()
		waive([newer], "2026-06-22", "2026-06-23", team=TEAM)

		lines = estimate.metered_lines(TEAM, team_clusters(TEAM), "2026-06-16", "2026-06-30", today=TODAY)

		server = {line["subscription_resource"]: line["amount"] for line in lines}[SERVER]
		self.assertEqual(server, 65.0)

	def test_a_part_month_inferred_from_history_bills_its_share_of_the_month(self):
		self.read_days(1, 30)
		generate_team_invoice(TEAM, *JUNE)
		clusters = team_clusters(TEAM)

		month = estimate.metered_lines(TEAM, clusters, "2026-07-01", "2026-07-31", today="2026-06-30")
		after_cut = estimate.metered_lines(TEAM, clusters, "2026-07-16", "2026-07-31", today="2026-07-15")

		server = {line["subscription_resource"]: line["amount"] for line in month}[SERVER]
		part = {line["subscription_resource"]: line["amount"] for line in after_cut}[SERVER]
		self.assertEqual(part, frappe.utils.flt(server * 16 / 31, 2))

	def test_a_reported_total_after_usage_months_is_scaled_from_the_first_with_no_waived_day(self):
		# The backup bucket bills by day in June, then a service reports its July usage as a total.
		self.read_days(1, 1)
		self.recount()
		self.report_total("Storage", "2026-07-01", 160, allowance=100)
		waive([self.subscription], "2026-07-17", "2026-07-18", team=TEAM)

		lines = estimate.metered_lines(
			TEAM, team_clusters(TEAM), "2026-07-16", "2026-07-31", today="2026-07-20"
		)

		# The period starts after a cut, but the total covers the month: 60 GB over the allowance at 0.5 is 30
		# for the 20 days from the 1st, projected over the 31 days of July with no waived day.
		server = {line["subscription_resource"]: line["amount"] for line in lines}[SERVER]
		self.assertEqual(server, frappe.utils.flt(30 * 31 / 20, 2))


class TestUsageInParts(ForecastFixture, BillingTestCase):
	def setUp(self):
		self.set_up_forecast()
		self.cut = self.cut_then_read_to_today()

	def test_the_usage_bar_adds_the_parts_of_the_month(self):
		with self.freeze_time(TODAY):
			usage = spend._metered_usage(TEAM)

		# The team bucket's parts share the plan's 20 GB once: 15 GB-months up to the cut, then 5.
		self.assertEqual(
			(usage[self.team_subject]["used"], usage[self.team_subject]["allowance"]), (20.0, 20.0)
		)
		# The backup bucket's daily bundle gives each part the bundle of its own days: 40 GB over 20 days.
		self.assertAlmostEqual(usage[SERVER]["allowance"], 40 * 20 / 30, places=2)

	def test_the_usage_bar_shows_an_allowance_an_operator_corrected_to_zero(self):
		later = frappe.db.get_value(
			"Usage Month", {"subscription": self.team_bucket.subscription, "from_day": 16}, "name"
		)
		correct_terms(later, allowance=0, reason="test")

		with self.freeze_time(TODAY):
			usage = spend._metered_usage(TEAM)

		# The cut's part keeps the 20 GB it billed with, but the month has no allowance now, so it has no bar.
		self.assertNotIn(self.team_subject, usage)

	def test_a_line_names_the_allowance_of_the_part_its_invoice_billed(self):
		line = frappe._dict(subscription_resource=self.team_subject, resource_type="Storage")

		self.assertEqual(_rollup_allowance(TEAM, line, CUT), 20)
		self.assertEqual(_rollup_allowance(TEAM, line, ("2026-06-16", "2026-06-30")), 5)

		# A reported total bills on the month-end invoice, which starts on the day after the cut.
		self.report_total("Transfer", "2026-06-01", 175, allowance=100)
		transfer = frappe._dict(subscription_resource=SERVER, resource_type="Transfer")
		self.assertEqual(_rollup_allowance(TEAM, transfer, ("2026-06-16", "2026-06-30")), 100)

	def test_a_forecast_line_of_a_reported_total_names_the_allowance_of_the_total(self):
		# The server's backup bucket bills by day, and a service reports a total of the same meter too.
		self.report_total("Storage", "2026-06-01", 160, allowance=100)
		line = frappe._dict(subscription_resource=SERVER, resource_type="Storage", usage_source=USAGE_ROLLUP)

		self.assertEqual(_rollup_allowance(TEAM, line, ("2026-06-16", "2026-06-30")), 100)

	def test_last_month_reads_the_month_end_draft_and_adds_the_cut(self):
		frappe.db.set_value("Invoice", self.cut, "due_date", "2026-06-20")
		month_end = frappe.get_doc("Invoice", generate_team_invoice(TEAM, *JUNE))

		bill = _get_unissued_last_bill(TEAM, frappe.utils.getdate("2026-07-03"))

		self.assertEqual(
			bill["amount"], frappe.utils.flt(month_end.total) - frappe.utils.flt(month_end.tds_amount)
		)
		previous = _previous_month(TEAM, "2026-07-01")
		cut_total = frappe.db.get_value("Invoice", self.cut, "total")
		self.assertEqual(previous["previous_total"], frappe.utils.flt(cut_total + month_end.total))


class TestUnissuedDrafts(ForecastFixture, BillingTestCase):
	"""A cut that is not issued yet opens before the month-end invoice and takes the credit first."""

	def setUp(self):
		self.set_up_forecast()
		# Taxed, so a bill's GST can be told from its total.
		frappe.db.set_value("Tax Profile", TEAM, "output_tax_rate", 18)
		self.cut = self.cut_then_read_to_today()
		self.drafted, self.drafted_gst = frappe.db.get_value(
			"Invoice", self.cut, ["expected_collection", "output_tax_amount"]
		)
		self.month_end = self.project()["invoice"]["expected_collection"]

	def grant_all_but_half_the_cut(self) -> float:
		"""Credit for the month-end invoice and half the cut. Returns what it leaves of the cut."""
		half = frappe.utils.flt(self.drafted / 2, 2)
		credits.grant_promotional_credits(TEAM, self.month_end + half, "INR")
		return frappe.utils.flt(self.drafted - half, 2)

	def issue_cut(self) -> None:
		issued = {"due_date": TODAY, "payment_date": TODAY, "suspends_on": "2026-07-20"}
		frappe.db.set_value("Invoice", self.cut, issued)

	def test_the_next_run_preview_charges_what_the_cut_leaves_of_the_credit(self):
		left = self.grant_all_but_half_the_cut()

		outcome = next_run.outcome(TEAM, self.project())

		self.assertEqual((outcome["next_run"], outcome["to_charge"]), (next_run.WILL_CHARGE, left))
		self.issue_cut()
		self.assertEqual(next_run.outcome(TEAM, self.project())["next_run"], next_run.CREDIT_COVERS_IT)

	def test_the_console_forecast_counts_the_cut_in_the_shortfall(self):
		left = self.grant_all_but_half_the_cut()

		with self.freeze_time(TODAY):
			forecast = get_forecast(TEAM)

		self.assertEqual((forecast["shortfall"], forecast["credit_alert"]), (left, True))
		self.assertEqual(forecast["unissued_collection"], self.drafted)
		self.issue_cut()
		with self.freeze_time(TODAY):
			forecast = get_forecast(TEAM)
		self.assertEqual((forecast["shortfall"], forecast["credit_alert"]), (0, False))

	def test_the_next_payment_adds_the_cut_and_holds_each_invoice_to_the_limit_on_its_own(self):
		# Each invoice fits the card's limit, and only the two together are over it.
		limit = max(self.month_end, self.drafted) + 1
		frappe.db.set_value("Payment Method", {"team": TEAM}, "mandate_max_amount", limit)

		with self.freeze_time(TODAY):
			payment = get_next_payment(TEAM)

		self.assertEqual(payment["amount"], frappe.utils.flt(self.month_end + self.drafted, 2))
		self.assertGreater(payment["amount"], limit)
		self.assertNotIn("over_silent_threshold", [blocker["code"] for blocker in payment["blockers"]])

	def test_a_draft_over_the_mandate_maximum_is_a_finding_and_a_blocker(self):
		# The month-end invoice fits the mandate's maximum, and the reissued cut does not.
		frappe.db.set_value("Invoice", self.cut, "expected_collection", self.month_end + 1000)
		frappe.db.set_value("Payment Method", {"team": TEAM}, "mandate_max_amount", self.month_end + 500)

		findings = [finding["finding"] for finding in self.project()["outcome"]["findings"]]
		with self.freeze_time(TODAY):
			payment = get_next_payment(TEAM)

		self.assertIn("over_silent_threshold", findings)
		self.assertIn("over_silent_threshold", [blocker["code"] for blocker in payment["blockers"]])
		self.assertIsNone(payment["method"])

	def test_the_reminder_counts_last_months_cut_once(self):
		july = frappe.utils.getdate("2026-07-03")
		projected = engine.project(TEAM, *JUNE, today=july, guarded=False)["invoice"]["total"]
		cut = [{"collectable": self.drafted, "gst": self.drafted_gst}]

		bill = _get_unissued_last_bill(TEAM, july)

		self.assertAlmostEqual(bill["amount"], projected, places=2)
		self.assertEqual(bill["drafts"], cut)
		# The month-end draft is the bill, and only the cut opens ahead of it.
		month_end = frappe.get_doc("Invoice", generate_team_invoice(TEAM, *JUNE))
		bill = _get_unissued_last_bill(TEAM, july)
		self.assertGreater(self.drafted_gst, 0)
		self.assertEqual(
			(bill["amount"], bill["gst"]), (month_end.expected_collection, month_end.output_tax_amount)
		)
		self.assertEqual(bill["drafts"], cut)

	def test_promotional_credit_valid_on_the_1st_pays_every_charge(self):
		# The cut and the month-end invoice both open on 1 July and spend the credit, which expires
		# before the 5 July payment date.
		frappe.db.set_value("Billing Profile", TEAM, "payment_day", 5)
		credits.grant_promotional_credits(TEAM, self.drafted + self.month_end, "INR", expires_on="2026-07-03")

		with self.freeze_time(TODAY):
			forecast = get_forecast(TEAM)

		self.assertEqual(forecast["shortfall"], 0)

	def test_the_roll_and_the_projection_hold_the_credits_to_the_same_bills(self):
		frappe.db.delete("Payment Method", {"team": TEAM})
		credits.grant_promotional_credits(TEAM, self.month_end, "INR")

		projected = self.project()["outcome"]
		rolled = engine._project_months(TEAM, JUNE[0], months=1, today=TODAY)["months"][0]["outcome"]

		shortfall = credits_shortfall(projected)
		self.assertIn("short by", shortfall.detail)
		self.assertEqual(credits_shortfall(rolled), shortfall)

	def test_a_team_with_only_drafts_is_short_of_credits_in_the_projection_and_the_roll(self):
		frappe.db.delete("Payment Method", {"team": TEAM})
		credits.grant_promotional_credits(TEAM, self.drafted, "INR")
		# The month-end draft is not issued either, so the run bills nothing more.
		generate_team_invoice(TEAM, *JUNE)

		projection = self.project()
		rolled = engine._project_months(TEAM, JUNE[0], months=1, today=TODAY)["months"][0]

		self.assertIsNone(projection["invoice"])
		self.assertIn("short by", credits_shortfall(projection["outcome"]).detail)
		self.assertEqual(credits_shortfall(rolled["outcome"]), credits_shortfall(projection["outcome"]))

	def test_the_roll_draws_the_cut_once_after_the_first_month(self):
		credits.grant_promotional_credits(TEAM, 100000, "INR")

		# The roll's read-only guard refuses the fixture's uncommitted writes, so this skips it as `project` does.
		rolled = engine._project_months(TEAM, JUNE[0], months=2, today=TODAY)

		june, july = rolled["months"]
		owed = june["settlement"]["owed"] + july["settlement"]["owed"]
		self.assertAlmostEqual(rolled["ends"]["balance"], 100000 - self.drafted - owed, places=2)
		self.assertEqual(
			june["unissued"], {"owed": self.drafted, "from_credits": self.drafted, "shortfall": 0.0}
		)
		self.assertIsNone(july["unissued"])
		drawn = [event for event in rolled["events"] if event["event"] == "Unissued invoices drawn"]
		self.assertEqual(
			drawn, [{"date": "2026-07-01", "event": "Unissued invoices drawn", "amount": self.drafted}]
		)

	def test_the_roll_holds_each_draft_to_the_limit_on_what_credit_leaves_of_it(self):
		# Credit pays all but 500 of the 50,000 cut, so the charges are 500 and the month-end invoice.
		frappe.db.set_value("Invoice", self.cut, "expected_collection", 50000)
		frappe.db.set_value("Payment Method", {"team": TEAM}, "mandate_max_amount", 15000)
		credits.grant_promotional_credits(TEAM, 49500, "INR")

		rolled = engine._project_months(TEAM, JUNE[0], months=1, today=TODAY)

		findings = [finding["finding"] for finding in rolled["months"][0]["outcome"]["findings"]]
		self.assertNotIn("over_silent_threshold", findings)
		self.assertIsNone(rolled["ends"]["suspended_on"])

	def test_a_draft_that_credit_leaves_unpaid_suspends_the_team(self):
		frappe.db.delete("Payment Method", {"team": TEAM})
		# The cut bills the whole month, so the month has no month-end invoice.
		frappe.db.set_value("Invoice", self.cut, {"period_end": JUNE[1], "expected_collection": 5000})
		credits.grant_promotional_credits(TEAM, 1000, "INR")

		rolled = engine._project_months(TEAM, JUNE[0], months=2, today=TODAY)

		june, july = rolled["months"]
		self.assertIsNone(june["invoice"])
		self.assertEqual(june["unissued"]["shortfall"], 4000)
		self.assertIsNotNone(rolled["ends"]["suspended_on"])
		self.assertTrue(july["suspended"])
