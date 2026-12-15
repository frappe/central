from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe.core.doctype.rq_job.rq_job import serialize_job
from frappe.utils import get_datetime, get_system_timezone, now_datetime
from frappe.utils.background_jobs import get_queue, get_queue_list
from frappe.utils.file_lock import LockTimeoutError
from frappe.utils.synchronization import filelock
from rq.job import Job, JobStatus
from rq.queue import Queue

from central.billing.doctype.billing_run_team.billing_run_team import FAILED
from central.billing.doctype.invoice.invoice import unissued_filters
from central.integrations.datum import get_central_telemetry_region, send_to_datum

REQUEST_COUNTS_KEY = "central:telemetry:request_counts"
OPEN_ACTION_STATUSES = ("Queued", "Dispatching", "Sent", "In Progress", "Uncertain")
FINISHED_ACTION_STATUSES = ("Succeeded", "Failed", "Timed Out")
# The SLO files in beacon/services/ pick their target from these buckets, so a target change needs no release.
LATENCY_BUCKETS_SECONDS = (30, 60, 120, 300, 600)
# Only these groups of /api/method/central.api.<group> get their own label, so the label set stays small.
FAILURES_NAMED = 20
API_GROUPS = {"auth", "identity", "jwks", "oidc", "pilot", "servers", "signups", "sites", "sso", "teams"}
# Beacon alerts on a failure count of the last hour or day only while failures still come in this window, so an
# alert resolves soon after the last failure.
RECENT = timedelta(minutes=5)


class CentralMetrics:
	"""The gauges that show whether Central does its work: customer requests, signups, resource actions, payments,
	billing, domains, snapshots, emails and background jobs. Each is a count or an age. Only failures get a
	label per record, at most FAILURES_NAMED of each kind, so Beacon can name what failed."""

	def __init__(self) -> None:
		self.now = now_datetime()
		self.timestamp = self.now.replace(tzinfo=ZoneInfo(get_system_timezone())).astimezone(UTC).isoformat()
		self.samples: list[dict] = []
		self.request_counts: dict[str, int] = {}

	def collect(self) -> list[dict]:
		for add in (
			self.add_requests,
			self.add_signups,
			self.add_resource_actions,
			self.add_payments,
			self.add_billing,
			self.add_site_domains,
			self.add_snapshots,
			self.add_emails,
			self.add_webhooks,
			self.add_jobs,
			self.add_servers,
		):
			add()
		return self.samples

	def add(self, metric: str, value: float, **labels: str) -> None:
		self.samples.append({"metric": metric, "value": float(value), "ts": self.timestamp, "labels": labels})

	def add_recent(
		self, metric: str, failures: Iterable[tuple[datetime | str | None, dict[str, str]]]
	) -> None:
		"""Count the failures of the last 5 minutes by their labels. Each failure is its time and its labels."""
		since = self.now - RECENT
		counts = Counter(tuple(labels.items()) for at, labels in failures if at and get_datetime(at) > since)
		for labels, count in counts.items():
			self.add(metric, count, **dict(labels))

	def get_age(self, value: datetime | str | None) -> float:
		return max((self.now - get_datetime(value)).total_seconds(), 0) if value else 0

	def get_oldest_age(
		self, doctype: str, filters: dict, field: str = "creation", newest: bool = False
	) -> float:
		"""The age of the oldest, or the newest, matching record. 0 when none matches."""
		values = frappe.get_all(
			doctype, filters=filters, pluck=field, order_by=f"{field} {'desc' if newest else 'asc'}", limit=1
		)
		return self.get_age(values[0]) if values else 0

	def add_requests(self) -> None:
		"""Requests since the last accepted push, by group and status class. Reading resets the counts, and a failed push puts them back."""
		self.request_counts = take_request_counts()
		for field, count in self.request_counts.items():
			group, status_class = field.split("|", 1)
			self.add("central_requests", count, group=group, status_class=status_class)

	def add_signups(self) -> None:
		"""The signup funnel, card setups and trial conversions. The signups module owns these gauges."""
		# Imported here, because the signups gauges import this module.
		from central.signups import metrics as signup_metrics

		signup_metrics.add_signup_metrics(self)
		signup_metrics.add_card_setup_metrics(self)
		signup_metrics.add_conversion_metrics(self)

	def add_resource_actions(self) -> None:
		"""Open actions and the oldest open one, and actions that finished in the last hour, for each region and action."""
		open_actions = frappe.get_all(
			"Resource Action",
			filters={"status": ("in", OPEN_ACTION_STATUSES)},
			fields=["region", "resource_type", "action", "creation"],
		)
		oldest: dict[tuple, datetime] = {}
		for row in open_actions:
			key = (row.region or "none", row.resource_type, row.action)
			oldest[key] = min(oldest.get(key, row.creation), row.creation)
		for (region, resource_type, action), creation in oldest.items():
			labels = {"region": region, "resource_type": resource_type, "action": action}
			self.add("central_resource_action_oldest_open_seconds", self.get_age(creation), **labels)

		finished = frappe.get_all(
			"Resource Action",
			filters={
				"status": ("in", FINISHED_ACTION_STATUSES),
				"completed_at": (">", self.now - timedelta(hours=1)),
			},
			fields=[
				"region",
				"resource_type",
				"action",
				"status",
				"title",
				"subdomain",
				"resource_id",
				"error_code",
				"owner",
				"creation",
				"completed_at",
			],
			order_by="completed_at desc",
		)
		named = Counter()
		for row in finished:
			key = (row.region or "none", row.resource_type, row.action)
			if row.status == "Succeeded" or named[key] >= FAILURES_NAMED:
				continue
			named[key] += 1
			self.add(
				"central_resource_action_failed",
				1,
				region=key[0],
				resource_type=row.resource_type,
				action=row.action,
				resource=row.title or row.subdomain or row.resource_id or "none",
				error=row.error_code or row.status,
			)
		self.add_recent(
			"central_resource_actions_failed_last_5_minutes",
			(
				(
					row.completed_at,
					{
						"region": row.region or "none",
						"resource_type": row.resource_type,
						"action": row.action,
					},
				)
				for row in finished
				if row.status != "Succeeded"
			),
		)
		for (region, resource_type, action, status, requested_by), count in Counter(
			(row.region or "none", row.resource_type, row.action, row.status, get_requester(row))
			for row in finished
		).items():
			self.add(
				"central_resource_actions_finished_last_hour",
				count,
				region=region,
				resource_type=resource_type,
				action=action,
				status=status,
				requested_by=requested_by,
			)
		self.add_action_durations([row for row in finished if row.status == "Succeeded"])

	def add_action_durations(self, succeeded: list[frappe._dict]) -> None:
		"""Succeeded actions of the last hour that finished within each latency bucket, from request to finish."""
		within = Counter()
		for row in succeeded:
			seconds = (get_datetime(row.completed_at) - get_datetime(row.creation)).total_seconds()
			for bucket in get_buckets_within(seconds):
				within[(row.region or "none", row.resource_type, row.action, get_requester(row), bucket)] += 1
		for (region, resource_type, action, requested_by, bucket), count in within.items():
			labels = {"region": region, "resource_type": resource_type, "action": action, "le": str(bucket)}
			self.add(
				"central_resource_actions_finished_within_last_hour",
				count,
				requested_by=requested_by,
				**labels,
			)

	def add_payments(self) -> None:
		"""Payment attempts of the last hour, the age of the newest capture, and gateway webhooks not processed yet."""
		attempts = frappe.get_all(
			"Payment Attempt",
			filters={"initiated_at": (">", self.now - timedelta(hours=1))},
			fields=["gateway", "status", "modified"],
		)
		for (gateway, status), count in Counter((row.gateway, row.status) for row in attempts).items():
			self.add("central_payment_attempts_last_hour", count, gateway=gateway or "none", status=status)
		self.add_recent(
			"central_payments_failed_last_5_minutes",
			(
				(row.modified, {"gateway": row.gateway or "none"})
				for row in attempts
				if row.status == "Failed"
			),
		)

		for gateway in frappe.get_all("Payment Gateway", filters={"is_enabled": 1}, pluck="name"):
			filters = {"gateway": gateway, "status": "Captured", "completed_at": ("is", "set")}
			age = self.get_oldest_age("Payment Attempt", filters, "completed_at", newest=True)
			if age:
				self.add("central_payment_last_capture_seconds", age, gateway=gateway)

		received = frappe.get_all(
			"Webhook Event", filters={"status": "Received"}, fields=["gateway", "creation"]
		)
		oldest: dict[str, datetime] = {}
		for row in received:
			gateway = row.gateway or "none"
			oldest[gateway] = min(oldest.get(gateway, row.creation), row.creation)
		for gateway, creation in oldest.items():
			unprocessed = sum(1 for row in received if (row.gateway or "none") == gateway)
			self.add("central_gateway_webhooks_unprocessed", unprocessed, gateway=gateway)
			self.add(
				"central_gateway_webhook_oldest_unprocessed_seconds", self.get_age(creation), gateway=gateway
			)

		failed = frappe.get_all(
			"Webhook Event",
			filters={"status": "Failed", "modified": (">", self.now - timedelta(hours=1))},
			fields=["gateway", "modified"],
		)
		for gateway, count in Counter(row.gateway or "none" for row in failed).items():
			self.add("central_gateway_webhooks_failed_last_hour", count, gateway=gateway)
		self.add_recent(
			"central_gateway_webhooks_failed_last_5_minutes",
			((row.modified, {"gateway": row.gateway or "none"}) for row in failed),
		)

	def add_billing(self) -> None:
		"""The age of the oldest billing run that Central still owes work, and invoices that failed to sync to accounting."""
		self.add("central_billing_run_oldest_open_seconds", self.get_billing_run_open_seconds())
		self.add(
			"central_invoices_sync_failed", frappe.db.count("Invoice", {"erpnext_sync_status": "Failed"})
		)

	def get_billing_run_open_seconds(self) -> float:
		"""The age of the oldest open run with an invoice to issue or a team that failed to draft. An invoice
		held for the customer's billing details waits for the customer, so it does not keep the run open here."""
		runs = frappe.get_all(
			"Billing Run",
			filters={"status": ("!=", "Complete"), "started_at": ("is", "set")},
			fields=["period_end", "started_at"],
			order_by="started_at asc",
		)
		for run in runs:
			if has_billing_work(run.period_end):
				return self.get_age(run.started_at)
		return 0

	def add_site_domains(self) -> None:
		"""Proxy routes that failed in the last hour, and the oldest route that is still pending."""
		for route_type in ("Site", "Domain"):
			failed = frappe.get_all(
				"Site Domain",
				filters={
					"route_type": route_type,
					"status": "Failed",
					"modified": (">", self.now - timedelta(hours=1)),
				},
				pluck="modified",
			)
			oldest = self.get_oldest_age("Site Domain", {"route_type": route_type, "status": "Pending"})
			self.add("central_site_domains_failed_last_hour", len(failed), route_type=route_type)
			self.add_recent(
				"central_site_domains_failed_last_5_minutes",
				((at, {"route_type": route_type}) for at in failed),
			)
			self.add("central_site_domain_oldest_pending_seconds", oldest, route_type=route_type)

	def add_snapshots(self) -> None:
		"""Snapshots that failed in the last day, and the oldest one still pending."""
		failed = frappe.get_all(
			"VM Snapshot",
			filters={"status": "Failed", "modified": (">", self.now - timedelta(days=1))},
			fields=["snapshot_type", "modified"],
		)
		types = Counter(row.snapshot_type for row in failed)
		for snapshot_type in ("Automatic", "Manual", "Terminate"):
			self.add(
				"central_vm_snapshots_failed_last_day", types[snapshot_type], snapshot_type=snapshot_type
			)
		self.add_recent(
			"central_vm_snapshots_failed_last_5_minutes",
			((row.modified, {"snapshot_type": row.snapshot_type}) for row in failed),
		)
		self.add(
			"central_vm_snapshot_oldest_pending_seconds",
			self.get_oldest_age("VM Snapshot", {"status": "Pending"}),
		)

	def add_emails(self) -> None:
		"""Emails that failed in the last hour, and the oldest email still waiting to be sent."""
		errors = frappe.get_all(
			"Email Queue",
			filters={"status": "Error", "modified": (">", self.now - timedelta(hours=1))},
			pluck="modified",
		)
		self.add("central_emails_failed_last_hour", len(errors))
		self.add_recent("central_emails_failed_last_5_minutes", ((at, {}) for at in errors))
		# An email can wait for its send_after on purpose, so it waits from the later of the two times.
		waiting = frappe.get_all(
			"Email Queue",
			filters={"status": "Not Sent"},
			or_filters=[["send_after", "is", "not set"], ["send_after", "<=", self.now]],
			fields=["creation", "send_after"],
			order_by="creation asc",
			limit=1,
		)
		oldest = max(waiting[0].creation, waiting[0].send_after or waiting[0].creation) if waiting else None
		self.add("central_email_oldest_unsent_seconds", self.get_age(oldest))

	def add_webhooks(self) -> None:
		"""Webhook deliveries of the last day by webhook and status. Failed ones retry, Exhausted ones gave up.
		The creation filter keeps the read on its index."""
		add_webhook_requests(self, self.now)

	def add_servers(self) -> None:
		"""The Central sites on each server. The Beacon Sites SLO counts only these servers, so a server where a
		team runs its own sites does not count."""
		sites = Counter(frappe.get_all("Site", filters={"server": ("is", "set")}, pluck="server"))
		machines = frappe.get_all(
			"Virtual Machine",
			filters={"name": ("in", list(sites)), "status": "Running", "atlas_vm_id": ("is", "set")},
			fields=["name", "atlas_vm_id", "region"],
		)
		for machine in machines:
			self.add(
				"central_server_sites",
				sites[machine.name],
				machine=machine.atlas_vm_id,
				region=machine.region,
			)

	def add_jobs(self) -> None:
		"""Queue backlogs, background jobs that failed in the last hour, scheduler runs by status, and how late
		each scheduled Central job is."""
		hour_ago = self.now - timedelta(hours=1)
		for queue_name in get_queue_list():
			queue = get_queue(queue_name)
			self.add("central_job_queue_length", queue.count, queue=queue_name)
			failed = get_failed_jobs(queue, hour_ago)
			for method, count in Counter(method for method, _ in failed).items():
				self.add("central_jobs_failed_last_hour", count, queue=queue_name, method=method)
			self.add_recent(
				"central_jobs_failed_last_5_minutes", ((at, {"queue": queue_name}) for _, at in failed)
			)

		runs = frappe.get_all(
			"Scheduled Job Log",
			filters={"creation": (">", hour_ago)},
			fields=["scheduled_job_type", "status", "modified"],
		)
		for (job, status), count in Counter((row.scheduled_job_type, row.status) for row in runs).items():
			self.add("central_scheduled_job_runs_last_hour", count, job=job, status=status)
		self.add_recent(
			"central_scheduled_job_runs_failed_last_5_minutes",
			((row.modified, {"job": row.scheduled_job_type}) for row in runs if row.status == "Failed"),
		)

		for name in frappe.get_all(
			"Scheduled Job Type", filters={"stopped": 0, "method": ("like", "central.%")}, pluck="name"
		):
			job = frappe.get_doc("Scheduled Job Type", name)
			late = (self.now - job.get_next_execution()).total_seconds() if job.last_execution else 0
			self.add("central_scheduled_job_late_seconds", max(late, 0), job=job.method)


def get_requester(action: frappe._dict) -> str:
	"""`system` for an action that Central started on its own, such as a dunning stop, which runs as
	Administrator. No customer waits for it, so the action speed target leaves it out."""
	return "system" if action.owner == "Administrator" else "customer"


def get_buckets_within(seconds: float) -> list[int]:
	"""The latency buckets that a duration fits in. The counts are cumulative, as in a Prometheus histogram."""
	return [bucket for bucket in LATENCY_BUCKETS_SECONDS if seconds <= bucket]


def get_failed_jobs(queue: Queue, since: datetime) -> list[tuple[str, datetime]]:
	"""Background jobs of the queue that failed since the given time, as job name and end time in the system
	time zone. The failed registry keeps failures for days, so only its newest 100 are read."""
	system_zone = ZoneInfo(get_system_timezone())
	since_utc = since.replace(tzinfo=system_zone).astimezone(UTC)
	job_ids = queue.failed_job_registry.get_job_ids(-100, -1)
	failed = []
	for job in Job.fetch_many(job_ids, connection=queue.connection):
		# A scheduled job reuses its id, so a failed id can hold a later run that succeeded.
		if not job or job.get_status(refresh=False) != JobStatus.FAILED:
			continue
		# RQ stores times in UTC, without a time zone in older versions.
		ended_at = job.ended_at and job.ended_at.replace(tzinfo=job.ended_at.tzinfo or UTC)
		if ended_at and ended_at > since_utc and not is_refused_in_maintenance(job):
			failed.append(
				(serialize_job(job).job_name, ended_at.astimezone(system_zone).replace(tzinfo=None))
			)
	return failed


def has_billing_work(period_end: str) -> bool:
	"""Whether the run of the period has an invoice that Central can issue, or a team that failed to draft. A team
	without a billing currency waits for the customer's billing details, as a held invoice does."""
	waiting = [*unissued_filters(), ["period_end", "=", period_end], ["hold_reason", "!=", "Billing Details"]]
	failed = frappe.get_all(
		"Billing Run Team", filters={"period_end": period_end, "outcome": FAILED}, pluck="team"
	)
	return bool(
		frappe.db.exists("Invoice", waiting)
		or any(frappe.db.get_value("Billing Profile", team, "currency") for team in failed)
	)


def is_refused_in_maintenance(job: Job) -> bool:
	"""Frappe refuses a scheduled job while the site is in maintenance mode, and runs it on its next schedule."""
	result = job.latest_result()
	return bool(result and result.exc_string and "InReadOnlyMode" in result.exc_string)


def add_webhook_requests(metrics: CentralMetrics, now: datetime) -> None:
	"""Count the requests by webhook and status, and name the newest Exhausted ones with their first error line."""
	rows = frappe.get_all(
		"Webhook Request Log",
		filters={"creation": (">", now - timedelta(days=1))},
		fields=["webhook", "status", "reference_doctype", "reference_document", "error", "modified"],
		order_by="creation desc",
	)
	for (webhook, status), count in Counter(
		(row.webhook or "none", row.status or "none") for row in rows
	).items():
		metrics.add("frappe_webhook_requests_last_day", count, webhook=webhook, status=status)
	metrics.add_recent(
		"frappe_webhook_requests_exhausted_last_5_minutes",
		((row.modified, {"webhook": row.webhook or "none"}) for row in rows if row.status == "Exhausted"),
	)

	named = Counter()
	for row in rows:
		webhook = row.webhook or "none"
		if row.status != "Exhausted" or named[webhook] >= FAILURES_NAMED:
			continue
		named[webhook] += 1
		metrics.add(
			"frappe_webhook_request_exhausted",
			1,
			webhook=webhook,
			document=f"{row.reference_doctype} {row.reference_document}",
			error=((row.error or "").strip().splitlines() or ["no error"])[-1][:120],
		)


def count_request(request, response) -> None:
	"""An `after_request` hook that counts Central requests in Redis by group and status class. It stays cheap:
	one Redis increment. The minute job reads and resets the counts."""
	group = get_request_group(request.path)
	if group:
		status_class = f"{response.status_code // 100}xx" if response else "5xx"
		frappe.cache.hincrby(frappe.cache.make_key(REQUEST_COUNTS_KEY), f"{group}|{status_class}", 1)


def restore_request_counts(counts: dict[str, int]) -> None:
	"""Put counts back after a failed push, so the next minute sends them."""
	key = frappe.cache.make_key(REQUEST_COUNTS_KEY)
	for field, count in counts.items():
		frappe.cache.hincrby(key, field, count)


def take_request_counts() -> dict[str, int]:
	"""Read and delete the counts in one transaction, so no request is lost or counted twice."""
	key = frappe.cache.make_key(REQUEST_COUNTS_KEY)
	pipe = frappe.cache.pipeline()
	pipe.hgetall(key)
	pipe.delete(key)
	counts = pipe.execute()[0] or {}
	return {frappe.safe_decode(field): int(count) for field, count in counts.items()}


def get_request_group(path: str) -> str | None:
	"""The group of a Central API path. Static files and pages are not counted."""
	if path.startswith("/api/method/central.api."):
		group = path.removeprefix("/api/method/central.api.").split(".", 1)[0]
		return group if group in API_GROUPS else "other"
	if path.startswith("/api/v2/document/") or path.startswith("/api/resource/"):
		return "document"
	if path.startswith("/api/"):
		return "other"
	return None


def publish_metrics() -> None:
	"""Scheduled every minute. Does nothing until a region has Central Telemetry Region set."""
	region = get_central_telemetry_region()
	if not region:
		return

	try:
		with filelock("central:telemetry:metrics", timeout=0):
			metrics = CentralMetrics()
			try:
				metrics.collect()
			except Exception:
				# A gauge query that raises must not lose the request counts already taken.
				restore_request_counts(metrics.request_counts)
				raise
			if not send_to_datum(region, "/v1/ingest", {"samples": metrics.samples}):
				restore_request_counts(metrics.request_counts)
	except LockTimeoutError:
		return
