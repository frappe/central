from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from rq.job import JobStatus

from central.billing.tests.utils import ensure_team
from central.integrations.metrics import (
	CentralMetrics,
	count_request,
	get_failed_jobs,
	get_request_group,
	publish_metrics,
	take_request_counts,
)


class TestCentralMetrics(IntegrationTestCase):
	def setUp(self) -> None:
		take_request_counts()

	def test_requests_are_counted_by_group_and_status_class_and_reset_when_read(self) -> None:
		for path, status in (
			("/api/method/central.api.sites.create", 200),
			("/api/method/central.api.sites.create", 503),
			("/api/method/central.api.unknown_module.call", 200),
			("/assets/central/app.js", 200),
		):
			count_request(SimpleNamespace(path=path), SimpleNamespace(status_code=status))

		self.assertEqual(take_request_counts(), {"sites|2xx": 1, "sites|5xx": 1, "other|2xx": 1})
		self.assertEqual(take_request_counts(), {})

	def test_the_request_group_keeps_the_label_set_small(self) -> None:
		self.assertEqual(get_request_group("/api/method/central.api.oidc.token"), "oidc")
		self.assertEqual(get_request_group("/api/v2/document/Team/abc"), "document")
		self.assertEqual(get_request_group("/api/method/frappe.auth.get_logged_user"), "other")
		self.assertIsNone(get_request_group("/dashboard"))

	def test_an_old_open_resource_action_reports_its_age(self) -> None:
		creation = frappe.utils.add_to_date(None, hours=-2)
		with patch(
			"central.integrations.metrics.frappe.get_all",
			side_effect=[
				[frappe._dict(region="bom", resource_type="Site", action="create", creation=creation)],
				[
					frappe._dict(
						region="bom",
						resource_type="Site",
						action="create",
						status="Failed",
						title="acme.frappe.cloud",
					),
					frappe._dict(region="bom", resource_type="Site", action="create", status="Succeeded"),
				],
			],
		):
			metrics = CentralMetrics()
			metrics.add_resource_actions()

		samples = {sample["metric"]: sample for sample in metrics.samples}
		self.assertGreaterEqual(samples["central_resource_action_oldest_open_seconds"]["value"], 7190)
		finished = {
			sample["labels"]["status"]: sample["value"]
			for sample in metrics.samples
			if sample["metric"] == "central_resource_actions_finished_last_hour"
		}
		self.assertEqual(finished, {"Failed": 1.0, "Succeeded": 1.0})
		failed = [
			sample["labels"]
			for sample in metrics.samples
			if sample["metric"] == "central_resource_action_failed"
		]
		self.assertEqual(
			[(labels["resource"], labels["error"]) for labels in failed], [("acme.frappe.cloud", "Failed")]
		)

	def test_each_server_with_central_sites_reports_its_site_count(self) -> None:
		with patch(
			"central.integrations.metrics.frappe.get_all",
			side_effect=[
				["server-a", "server-a", "server-b"],
				[
					frappe._dict(name="server-a", atlas_vm_id="vm-1-0001", region="bom"),
					frappe._dict(name="server-b", atlas_vm_id="vm-2-0001", region="bom"),
				],
			],
		):
			metrics = CentralMetrics()
			metrics.add_servers()

		self.assertEqual(
			{sample["labels"]["machine"]: sample["value"] for sample in metrics.samples},
			{"vm-1-0001": 2.0, "vm-2-0001": 1.0},
		)

	def test_succeeded_actions_count_in_every_bucket_they_fit_by_requester(self) -> None:
		finished = frappe.utils.now_datetime()

		def action(seconds: int, owner: str) -> frappe._dict:
			return frappe._dict(
				region="bom",
				resource_type="Server",
				action="create",
				owner=owner,
				creation=finished - timedelta(seconds=seconds),
				completed_at=finished,
			)

		rows = [action(seconds, "customer@example.com") for seconds in (20, 45, 400)]
		metrics = CentralMetrics()
		metrics.add_action_durations([*rows, action(90, "Administrator")])

		within = {
			(sample["labels"]["requested_by"], sample["labels"]["le"]): sample["value"]
			for sample in metrics.samples
			if sample["metric"] == "central_resource_actions_finished_within_last_hour"
		}
		self.assertEqual(
			within,
			{
				("customer", "30"): 1.0,
				("customer", "60"): 2.0,
				("customer", "120"): 2.0,
				("customer", "300"): 2.0,
				("customer", "600"): 3.0,
				("system", "120"): 1.0,
				("system", "300"): 1.0,
				("system", "600"): 1.0,
			},
		)

	def test_failed_jobs_count_only_real_failures_of_the_last_hour_by_job_name(self) -> None:
		now = datetime.now(UTC)

		def job(
			name: str, ended_at: datetime, status: JobStatus = JobStatus.FAILED, error: str = "ValueError"
		) -> SimpleNamespace:
			return SimpleNamespace(
				name=name,
				ended_at=ended_at,
				get_status=lambda refresh=True: status,
				latest_result=lambda: SimpleNamespace(exc_string=error),
			)

		jobs = [
			job("recent", now - timedelta(minutes=5)),
			job("recent", (now - timedelta(minutes=10)).replace(tzinfo=None)),
			job("old", now - timedelta(hours=3)),
			# A scheduled job that failed once and then ran again under the same id.
			job("rerun", now - timedelta(minutes=5), JobStatus.FINISHED),
			job("maintenance", now - timedelta(minutes=5), error="frappe.exceptions.InReadOnlyMode"),
			None,
		]
		queue = SimpleNamespace(
			failed_job_registry=SimpleNamespace(get_job_ids=lambda start, end: list("abcdef")),
			connection=None,
		)
		with (
			patch("central.integrations.metrics.Job.fetch_many", return_value=jobs),
			patch(
				"central.integrations.metrics.serialize_job",
				side_effect=lambda job: frappe._dict(job_name=job.name),
			),
		):
			failed = get_failed_jobs(queue, frappe.utils.add_to_date(None, hours=-1))

		self.assertEqual([name for name, _ in failed], ["recent", "recent"])
		# The end time is in the system time zone, so it compares with now_datetime().
		self.assertTrue(all(at.tzinfo is None for _, at in failed))

	def test_only_failures_of_the_last_5_minutes_count_as_recent(self) -> None:
		metrics = CentralMetrics()
		metrics.add_recent(
			"recent_failures",
			[
				(metrics.now - timedelta(minutes=1), {"gateway": "stripe"}),
				(metrics.now - timedelta(minutes=4), {"gateway": "stripe"}),
				(metrics.now - timedelta(minutes=6), {"gateway": "stripe"}),
				(metrics.now - timedelta(minutes=2), {"gateway": "razorpay"}),
				(None, {"gateway": "razorpay"}),
			],
		)

		self.assertEqual(
			{sample["labels"]["gateway"]: sample["value"] for sample in metrics.samples},
			{"stripe": 2.0, "razorpay": 1.0},
		)

	def test_a_billing_run_that_waits_only_for_billing_details_is_not_open(self) -> None:
		frappe.get_doc(
			{
				"doctype": "Billing Run",
				"period_start": "2099-01-01",
				"period_end": "2099-01-31",
				"status": "Collecting",
				"started_at": frappe.utils.add_to_date(None, days=-2),
			}
		).insert(ignore_permissions=True)
		self.make_unissued_invoice(ensure_team("team-metrics-held"), hold_reason="Billing Details")
		frappe.get_doc(
			{
				"doctype": "Billing Run Team",
				"team": ensure_team("team-metrics-no-profile"),
				"period_end": "2099-01-31",
				"outcome": "Failed",
				"reason": "Team team-metrics-no-profile has no billing currency.",
			}
		).insert(ignore_permissions=True)

		self.assertEqual(CentralMetrics().get_billing_run_open_seconds(), 0)

		self.make_unissued_invoice(ensure_team("team-metrics-unheld"))

		self.assertGreater(CentralMetrics().get_billing_run_open_seconds(), 86400)

	def make_unissued_invoice(self, team: str, **values: str) -> None:
		frappe.get_doc(
			{
				"doctype": "Invoice",
				"team": team,
				"invoice_type": "Billable",
				"status": "Outstanding",
				"period_start": "2099-01-01",
				"period_end": "2099-01-31",
				"currency": "INR",
				"subtotal": 100,
				"total": 100,
				**values,
			}
		).insert(ignore_permissions=True)

	def test_an_email_waits_from_its_send_after(self) -> None:
		created = frappe.utils.add_to_date(None, hours=-5)
		send_after = frappe.utils.add_to_date(None, minutes=-30)
		row = frappe._dict(creation=created, send_after=send_after)
		with (
			patch("central.integrations.metrics.frappe.db.count", return_value=0),
			patch("central.integrations.metrics.frappe.get_all", side_effect=[[], [row]]),
		):
			metrics = CentralMetrics()
			metrics.add_emails()

		samples = {sample["metric"]: sample["value"] for sample in metrics.samples}
		self.assertAlmostEqual(samples["central_email_oldest_unsent_seconds"], 1800, delta=10)

	def test_webhook_requests_are_counted_by_webhook_and_status(self) -> None:
		exhausted = frappe._dict(
			webhook="vm-state",
			status="Exhausted",
			reference_doctype="Virtual Machine",
			reference_document="vm-1",
			error="Traceback (most recent call last):\n  ...\nrequests.exceptions.HTTPError: 502",
		)
		rows = [exhausted] * 2 + [frappe._dict(webhook="vm-state", status="Delivered")]
		with patch("central.integrations.metrics.frappe.get_all", return_value=rows):
			metrics = CentralMetrics()
			metrics.add_webhooks()

		counts = {
			sample["labels"]["status"]: sample["value"]
			for sample in metrics.samples
			if sample["metric"] == "frappe_webhook_requests_last_day"
		}
		self.assertEqual(counts, {"Exhausted": 2.0, "Delivered": 1.0})
		exhausted = [
			sample for sample in metrics.samples if sample["metric"] == "frappe_webhook_request_exhausted"
		]
		self.assertEqual(len(exhausted), 2)
		self.assertEqual(exhausted[0]["labels"]["error"], "requests.exceptions.HTTPError: 502")

	def test_a_failed_push_keeps_the_request_counts(self) -> None:
		count_request(
			SimpleNamespace(path="/api/method/central.api.sites.get"), SimpleNamespace(status_code=500)
		)
		with (
			patch("central.integrations.metrics.get_central_telemetry_region", return_value="bom"),
			patch("central.integrations.metrics.send_to_datum", return_value=False),
		):
			publish_metrics()

		self.assertEqual(take_request_counts(), {"sites|5xx": 1})

	def test_every_gauge_collects_on_a_real_site(self) -> None:
		metrics = {sample["metric"] for sample in CentralMetrics().collect()}

		self.assertIn("central_billing_run_oldest_open_seconds", metrics)
		self.assertIn("central_job_queue_length", metrics)
		self.assertIn("central_email_oldest_unsent_seconds", metrics)
		self.assertIn("central_signup_steps_last_hour", metrics)
		self.assertIn("central_trial_conversions_unmoved", metrics)

	def test_metrics_go_to_the_telemetry_region(self) -> None:
		with (
			patch("central.integrations.metrics.get_central_telemetry_region", return_value="bom"),
			patch("central.integrations.metrics.send_to_datum") as send,
		):
			publish_metrics()

		region, path, payload = send.call_args.args
		self.assertEqual((region, path), ("bom", "/v1/ingest"))
		self.assertTrue(payload["samples"])
