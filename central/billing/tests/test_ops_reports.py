# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""The operational reports: webhook lag, dunning recovery, involuntary churn."""

import frappe

from central.billing.doctype.billing_run_team.billing_run_team import FAILED, NOTHING_TO_BILL, record_outcome
from central.billing.doctype.invoice.invoice import period_key_for
from central.billing.report.dunning_recovery import dunning_recovery
from central.billing.report.gateway_payment_success_ratio import gateway_payment_success_ratio
from central.billing.report.involuntary_churn import involuntary_churn
from central.billing.report.webhook_lag import webhook_lag
from central.billing.tests.test_stripe_adapter import make_stripe_gateway
from central.billing.tests.utils import BillingTestCase, ensure_team, insert_bare_row

MONTH = "2026-06"


def _event(subject_doctype, subject, from_state, to_state, day="2026-06-10"):
	frappe.get_doc(
		{
			"doctype": "Billing Event",
			"occurred_at": f"{day} 10:00:00",
			"event_type": f"{subject_doctype} {to_state}",
			"subject_doctype": subject_doctype,
			"subject": subject,
			"from_state": from_state,
			"to_state": to_state,
		}
	).insert(ignore_permissions=True)


def _row(rows, month=MONTH):
	return next(r for r in rows if r["month"] == month)


class TestWebhookLag(BillingTestCase):
	def setUp(self):
		self.gateway = make_stripe_gateway().name

	def _webhook(self, received, processed, occurred=None, status="Processed", deliveries=1):
		event = frappe.get_doc(
			{
				"doctype": "Webhook Event",
				"gateway": self.gateway,
				"gateway_event_id": frappe.generate_hash(length=10),
				"event_type": "payment_intent.succeeded",
				"status": status,
				"processed_at": processed,
				"occurred_at": occurred,
				"deliveries": deliveries,
			}
		).insert(ignore_permissions=True)
		frappe.db.set_value("Webhook Event", event.name, "creation", received, update_modified=False)
		return event.name

	def test_lag_is_measured_from_receipt_to_processing(self):
		self._webhook("2026-06-10 10:00:00", "2026-06-10 10:00:05")
		_columns, rows, _msg, _chart, summary = webhook_lag.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30", "gateway": self.gateway}
		)
		self.assertEqual(rows[0]["events"], 1)
		self.assertEqual(rows[0]["worst_seconds"], 5.0)
		self.assertEqual(summary[0]["value"], 1)

	def test_an_event_over_the_threshold_is_counted_as_slow(self):
		self._webhook("2026-06-10 10:00:00", "2026-06-10 10:00:02")
		self._webhook("2026-06-10 11:00:00", "2026-06-10 11:05:00")
		_columns, rows, _msg, _chart, _summary = webhook_lag.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30", "gateway": self.gateway}
		)
		self.assertEqual(rows[0]["events"], 2)
		self.assertEqual(rows[0]["slow"], 1)

	def test_a_late_delivery_is_measured_from_when_the_gateway_raised_it(self):
		self._webhook("2026-06-10 10:00:00", "2026-06-10 10:00:01", occurred="2026-06-10 08:30:00")
		self._webhook("2026-06-10 11:00:00", "2026-06-10 11:00:01", occurred="2026-06-10 10:59:59")
		_columns, rows, _msg, _chart, _summary = webhook_lag.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30", "gateway": self.gateway}
		)
		self.assertEqual(rows[0]["delivery_worst_seconds"], 5400.0)
		self.assertEqual(rows[0]["delivered_late"], 1)
		self.assertEqual(rows[0]["slow"], 0)

	def test_unknown_delivery_times_are_blank_not_zero(self):
		self._webhook("2026-06-10 10:00:00", "2026-06-10 10:00:01")
		_columns, rows, _msg, _chart, summary = webhook_lag.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30", "gateway": self.gateway}
		)
		self.assertIsNone(rows[0]["delivery_median_seconds"])
		self.assertIsNone(rows[0]["delivery_worst_seconds"])
		delivery_p95 = next(s for s in summary if s["label"] == "p95 Delivery (s)")
		self.assertIsNone(delivery_p95["value"])
		self.assertNotIn("indicator", delivery_p95)

	def test_failed_events_and_repeat_deliveries_are_counted(self):
		self._webhook("2026-06-10 10:00:00", "2026-06-10 10:00:01", deliveries=3)
		self._webhook("2026-06-10 10:05:00", None, status="Failed")
		_columns, rows, _msg, _chart, _summary = webhook_lag.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30", "gateway": self.gateway}
		)
		self.assertEqual(rows[0]["events"], 2)
		self.assertEqual(rows[0]["failed"], 1)
		self.assertEqual(rows[0]["repeat_deliveries"], 2)

	def test_the_chart_plots_delivery_only_when_every_day_has_a_time(self):
		self._webhook("2026-06-10 10:00:00", "2026-06-10 10:00:02")
		self._webhook("2026-06-11 10:00:00", "2026-06-11 10:00:03", occurred="2026-06-11 09:58:00")
		filters = {"from_date": "2026-06-01", "to_date": "2026-06-30", "gateway": self.gateway}

		chart = webhook_lag.execute(filters)[3]
		self.assertEqual(chart["data"]["labels"], ["2026-06-10", "2026-06-11"])
		self.assertEqual([d["values"] for d in chart["data"]["datasets"]], [[2.0, 3.0]])

		chart = webhook_lag.execute({**filters, "from_date": "2026-06-11"})[3]
		self.assertEqual([d["values"] for d in chart["data"]["datasets"]], [[120.0], [3.0]])

	def test_a_day_where_every_event_failed_draws_no_processing_line(self):
		self._webhook("2026-06-10 10:00:00", "2026-06-10 10:00:02")
		self._webhook("2026-06-11 10:00:00", None, status="Failed")

		chart = webhook_lag.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30", "gateway": self.gateway}
		)[3]
		self.assertIsNone(chart)

	def test_a_late_event_still_waiting_counts_its_delivery_but_no_processing(self):
		self._webhook("2026-06-10 10:00:00", None, occurred="2026-06-10 09:00:00", status="Received")
		_columns, rows, _msg, _chart, _summary = webhook_lag.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30", "gateway": self.gateway}
		)
		self.assertEqual(rows[0]["waiting"], 1)
		self.assertEqual(rows[0]["delivered_late"], 1)
		self.assertEqual(rows[0]["delivery_worst_seconds"], 3600.0)
		self.assertIsNone(rows[0]["worst_seconds"])


class TestDunningRecovery(BillingTestCase):
	TEAM = "team-dunning-recovery"

	def setUp(self):
		ensure_team(self.TEAM)

	def _invoice(self, status, total, period=("2026-05-01", "2026-05-31")):
		# A cancelled invoice steps out of its period's slot, so only a live one takes the period key.
		key = {} if status == "Cancelled" else {"period_key": period_key_for(self.TEAM, *period)}
		return insert_bare_row(
			"Invoice",
			team=self.TEAM,
			invoice_type="Billable",
			status=status,
			total=total,
			period_start=period[0],
			period_end=period[1],
			**key,
		)

	def _june_row(self):
		_columns, rows, _msg, _chart, _summary = dunning_recovery.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30"}
		)
		return _row(rows)

	def test_an_invoice_that_went_overdue_then_paid_counts_as_recovered(self):
		_event("Invoice", self._invoice("Paid", 500), "Outstanding", "Overdue")
		_event(
			"Invoice", self._invoice("Overdue", 500, ("2026-04-01", "2026-04-30")), "Outstanding", "Overdue"
		)

		row = self._june_row()
		self.assertEqual(row["went_overdue"], 2)
		self.assertEqual(row["recovered"], 1)
		self.assertEqual(row["still_owed"], 1)
		self.assertEqual(row["recovery_rate"], 50.0)

	def test_an_invoice_paid_without_going_overdue_is_not_in_the_denominator(self):
		_event("Invoice", "INV-C", "Outstanding", "Paid")
		_columns, rows, _msg, _chart, _summary = dunning_recovery.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30"}
		)
		self.assertEqual(rows, [])

	def test_a_recovery_after_the_window_still_counts(self):
		invoice = self._invoice("Paid", 500)
		_event("Invoice", invoice, "Outstanding", "Overdue", day="2026-06-28")
		_event("Invoice", invoice, "Overdue", "Paid", day="2026-07-03")
		_columns, rows, _msg, _chart, _summary = dunning_recovery.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30"}
		)
		# The window selects who entered dunning; being paid in July is still a recovery.
		self.assertEqual({r["month"] for r in rows}, {MONTH})
		self.assertEqual(_row(rows)["recovered"], 1)

	def test_an_overdue_invoice_reissued_at_zero_is_waived_and_left_out_of_the_rate(self):
		_event("Invoice", self._invoice("Cancelled", 500), "Outstanding", "Overdue")
		self._invoice("Paid", 0)  # an incident waiver reissued it in full
		_event("Invoice", self._invoice("Paid", 500, ("2026-04-01", "2026-04-30")), "Outstanding", "Overdue")

		row = self._june_row()
		self.assertEqual((row["still_owed"], row["recovery_rate"]), (0, 100.0))
		self.assertEqual((row["went_overdue"], row["recovered"], row["waived"]), (2, 1, 1))

	def test_an_overdue_invoice_reissued_lower_and_paid_counts_as_recovered(self):
		_event("Invoice", self._invoice("Cancelled", 500), "Outstanding", "Overdue")
		self._invoice("Paid", 200)

		row = self._june_row()
		self.assertEqual((row["recovered"], row["still_owed"]), (1, 0))

	def test_a_cancelled_overdue_invoice_with_no_invoice_in_its_place_is_waived(self):
		_event("Invoice", self._invoice("Cancelled", 500), "Outstanding", "Overdue")
		_event(
			"Invoice", self._invoice("Overdue", 500, ("2026-04-01", "2026-04-30")), "Outstanding", "Overdue"
		)

		row = self._june_row()
		self.assertEqual((row["waived"], row["still_owed"], row["recovery_rate"]), (1, 1, 0.0))

	def test_an_overdue_cut_that_gave_its_days_back_follows_the_month_end_invoice(self):
		_event(
			"Invoice", self._invoice("Cancelled", 300, ("2026-05-01", "2026-05-10")), "Outstanding", "Overdue"
		)
		month_end = self._invoice("Outstanding", 800)  # bills the cut's days again, from the 1st

		row = self._june_row()
		self.assertEqual((row["still_owed"], row["waived"]), (1, 0))

		frappe.db.set_value("Invoice", month_end, "status", "Paid")
		self.assertEqual(self._june_row()["recovered"], 1)

	def test_an_overdue_invoice_waived_for_an_internal_team_is_waived(self):
		_event("Invoice", self._invoice("Waived", 500), "Outstanding", "Overdue")

		row = self._june_row()
		self.assertEqual((row["waived"], row["still_owed"]), (1, 0))

	def test_an_overdue_cut_that_gave_its_days_back_is_owed_until_the_run_drafts_its_month(self):
		cut = self._invoice("Cancelled", 300, ("2026-06-01", "2026-06-10"))
		_event("Invoice", cut, "Outstanding", "Overdue", day="2026-06-15")

		# June has ended, but the run has not drafted the month-end invoice that bills the days again.
		row = self._june_row()
		self.assertEqual((row["still_owed"], row["waived"]), (1, 0))
		record_outcome(self.TEAM, "2026-06-30", FAILED, reason="No rate for Storage")
		row = self._june_row()
		self.assertEqual((row["still_owed"], row["waived"]), (1, 0))

		# The run drafted June with no invoice that bills the days, so the team owes nothing on it.
		record_outcome(self.TEAM, "2026-06-30", NOTHING_TO_BILL, reason="Nothing billable in this month.")
		row = self._june_row()
		self.assertEqual((row["still_owed"], row["waived"]), (0, 1))

	def test_a_month_with_every_overdue_invoice_waived_has_no_recovery_rate(self):
		_event("Invoice", self._invoice("Cancelled", 500), "Outstanding", "Overdue")
		self._invoice("Paid", 0)

		_columns, rows, _msg, chart, summary = dunning_recovery.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30"}
		)

		self.assertEqual((_row(rows)["waived"], _row(rows)["recovery_rate"]), (1, None))
		self.assertIsNone(chart)
		self.assertIsNone(summary[-1]["value"])


class TestGatewayAuthRateOverTime(BillingTestCase):
	def setUp(self):
		self.gateway = make_stripe_gateway().name
		self.team = ensure_team("team-authrate")
		self.invoice = (
			frappe.get_doc(
				{
					"doctype": "Invoice",
					"team": self.team,
					"status": "Outstanding",
					"period_start": "2026-05-01",
					"period_end": "2026-05-31",
					"currency": "USD",
					"subtotal": 100,
					"total": 100,
					"expected_collection": 100,
				}
			)
			.insert(ignore_permissions=True)
			.name
		)

	def _attempt(self, status, when):
		# Each attempt needs its own retry number: the idempotency key is derived from
		# (invoice, retry_number), so two attempts sharing both would be the same charge.
		self.retry = getattr(self, "retry", 0) + 1
		frappe.get_doc(
			{
				"doctype": "Payment Attempt",
				"invoice": self.invoice,
				"gateway": self.gateway,
				"amount": 100,
				"currency": "USD",
				"status": status,
				"retry_number": self.retry,
				"initiated_at": when,
			}
		).insert(ignore_permissions=True)

	def test_success_rate_is_reported_per_month(self):
		self._attempt("Captured", "2026-05-10 10:00:00")
		self._attempt("Failed", "2026-05-11 10:00:00")
		self._attempt("Captured", "2026-06-10 10:00:00")

		_columns, rows, _msg, chart, _summary = gateway_payment_success_ratio.execute(
			{"group_by": "Month", "from_date": "2026-05-01", "to_date": "2026-06-30", "gateway": self.gateway}
		)
		by_month = {r["month"]: r for r in rows}
		self.assertEqual(by_month["2026-05"]["success_rate"], 50.0)
		self.assertEqual(by_month["2026-06"]["success_rate"], 100.0)
		self.assertEqual(chart["data"]["labels"], ["2026-05", "2026-06"])


class TestInvoluntaryChurn(BillingTestCase):
	def test_a_suspension_is_churn_and_a_return_to_current_is_a_save(self):
		_event("Subscription", "SUB-A", "Current", "Past Due")
		_event("Subscription", "SUB-A", "Past Due", "Suspended", day="2026-06-15")
		_event("Subscription", "SUB-B", "Current", "Past Due")
		_event("Subscription", "SUB-B", "Past Due", "Current", day="2026-06-12")

		_columns, rows, _msg, _chart, _summary = involuntary_churn.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30"}
		)
		row = _row(rows)
		self.assertEqual(row["fell_behind"], 2)
		self.assertEqual(row["suspended"], 1)
		self.assertEqual(row["recovered"], 1)
		self.assertEqual(row["churn_rate"], 50.0)

	def test_a_brand_new_subscription_reaching_current_is_not_a_recovery(self):
		_event("Subscription", "SUB-C", None, "Current")
		_columns, rows, _msg, _chart, _summary = involuntary_churn.execute(
			{"from_date": "2026-06-01", "to_date": "2026-06-30"}
		)
		self.assertEqual(_row(rows)["recovered"], 0)


class TestNewSignupsCountsOnlyMoney(BillingTestCase):
	"""A signup is activated by money the customer paid, never by welcome credit alone."""

	def _paid_invoice(self, team, amount_paid, credit_applied=0, paid_at="2026-07-03 10:00:00"):
		frappe.get_doc(
			{
				"doctype": "Invoice",
				"team": team,
				"status": "Paid",
				"period_start": "2026-06-01",
				"period_end": "2026-06-30",
				"currency": "INR",
				"subtotal": 1000,
				"total": 1000,
				"credit_applied": credit_applied,
				"amount_paid": amount_paid,
				"paid_at": paid_at,
			}
		).insert(ignore_permissions=True)

	def _stages(self, *teams):
		from central.billing.report.new_signups import new_signups

		_columns, rows, *_ = new_signups.execute({"from_date": "2026-01-01"})
		return {row["team"]: row["stage"] for row in rows if row["team"] in teams}

	def test_an_invoice_welcome_credit_covered_does_not_activate(self):
		ensure_team("team-signup-credit")
		self._paid_invoice("team-signup-credit", amount_paid=0, credit_applied=1000)
		self.assertEqual(self._stages("team-signup-credit"), {"team-signup-credit": "Signed Up"})

	def test_a_paid_invoice_or_a_top_up_activates(self):
		from central.billing.revenue import credits

		ensure_team("team-signup-card")
		ensure_team("team-signup-topup")
		self._paid_invoice("team-signup-card", amount_paid=1000)
		credits._book_entry("team-signup-topup", "Credit", 500, "INR", extra={"paid_in": 1})

		self.assertEqual(
			self._stages("team-signup-card", "team-signup-topup"),
			{"team-signup-card": "Activated", "team-signup-topup": "Activated"},
		)

	def test_an_abandoned_card_setup_is_not_a_payment_method(self):
		from central.billing.report.new_signups import new_signups

		ensure_team("team-signup-abandoned")
		frappe.get_doc(
			{
				"doctype": "Payment Method",
				"team": "team-signup-abandoned",
				"gateway": make_stripe_gateway().name,
				"method_type": "Card",
				"status": "Cancelled",
			}
		).db_insert()

		_columns, rows, *_ = new_signups.execute({"from_date": "2026-01-01"})
		row = next(r for r in rows if r["team"] == "team-signup-abandoned")
		self.assertIsNone(row["first_method"])
		self.assertEqual(row["stage"], "Signed Up")

	def test_first_paid_is_when_the_invoice_was_paid(self):
		from central.billing.report.new_signups import new_signups

		ensure_team("team-signup-paid-at")
		self._paid_invoice("team-signup-paid-at", amount_paid=1000, paid_at="2026-07-03 10:00:00")

		_columns, rows, *_ = new_signups.execute({"from_date": "2026-01-01"})
		row = next(r for r in rows if r["team"] == "team-signup-paid-at")
		self.assertEqual(str(row["first_paid"]), "2026-07-03 10:00:00")
