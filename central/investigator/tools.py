from __future__ import annotations

import math
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

import frappe
import requests
from frappe import _
from frappe.flow import ToolContext, tool
from frappe.model.document import Document
from frappe.utils import get_system_timezone

from central.integrations.atlas import AtlasClient
from central.integrations.pilot import read_pilot, write_pilot
from central.investigator.access import refuse_destruction, require_operator, require_read_write
from central.investigator.scope import (
	claim_server,
	describe_server,
	mark_untrusted,
	require_server,
	server_needs_confirmation,
)
from central.investigator.scrub import scrub_value

NAME = r"[A-Za-z0-9_][A-Za-z0-9._-]*"
PILOT_PATH = re.compile(rf"{NAME}(/{NAME})*")
# Pilot reads that return a credential, a login, or a raw backup file.
PILOT_DENIED_READ_PATHS = re.compile(
	r"(auth|bootstrap|editor|git|settings|setup)(/.*)?"
	r"|sites/[^/]+/(configuration|central|login|account-url|integrations|uploads)(/.*)?"
	r"|sites/[^/]+/backups/[^/]+/(download-links|files)(/.*)?"
)
# Pilot changes to code, credentials, or setup, or that run SQL.
PILOT_DENIED_WRITE_PATHS = re.compile(
	r"(auth|editor|git|setup|ssh-keys|database/queries)(/.*)?"
	r"|sites/[^/]+/(central|login|uploads|integrations)(/.*)?"
)
# Performance data must keep exact numbers and query text, so it is not scrubbed.
UNSCRUBBED_READ_PATHS = re.compile(
	r"(database|monitor)(/.*)?|metrics|system|storage|waf|sites/[^/]+/(monitoring|uptime|storage)"
)
MAXIMUM_TEXT_CHARACTERS = 20000
# Only these parameters go to a Pilot without approval. Any other value is text that the model wrote.
FIXED_PARAMETERS = {
	"window": ("30m", "1h", "6h", "12h", "24h", "1w"),
	"status": ("queued", "running", "success", "failed", "killed"),
	"search": ("Traceback", "Error"),
	"report_type": (
		"time_consuming_queries",
		"full_table_scan_queries",
		"unused_indexes",
		"redundant_indexes",
	),
}
NUMBER_PARAMETERS = ("lines", "limit", "offset", "start")
MAXIMUM_NUMBER_PARAMETER = 10000

READ_QUERY = re.compile(r"\s*(select|with|explain|show|describe|desc)\b", re.IGNORECASE)
# A second statement, a file write, or the password table.
REFUSED_QUERY = re.compile(r";\s*\S|\binto\s+(outfile|dumpfile)\b|__auth", re.IGNORECASE)
QUERY_TIMEOUT_SECONDS = 10
MAXIMUM_WAIT_SECONDS = 300
DASHBOARD_WORKBOOK = "Atlas"
MAXIMUM_DASHBOARD_ROWS = 50

Window = Literal["30m", "1h", "6h", "12h", "24h", "1w"]


def has_model_text(params: dict | None) -> bool:
	"""Whether the parameters carry anything but a fixed word or a small number."""
	return not all(_is_fixed_parameter(name, value) for name, value in (params or {}).items())


def _is_fixed_parameter(name: str, value: object) -> bool:
	if name in NUMBER_PARAMETERS:
		return type(value) is int and 0 <= value <= MAXIMUM_NUMBER_PARAMETER
	return value in FIXED_PARAMETERS.get(name, ())


def _call_pilot(request: Callable, server: str, *arguments) -> dict | list | str:
	"""Call a Pilot. An error status is a result too, because the server writes its reason text."""
	try:
		return request(server, *arguments)
	except requests.HTTPError as error:
		return {"error": str(error)}


def _confirm_pilot_read(arguments: dict) -> str:
	return _("Read /api/v1/{0} with {1} from the Pilot of {2}?").format(
		normalize_pilot_path(str(arguments.get("path"))),
		arguments.get("params") or {},
		describe_server(arguments.get("server")),
	)


@tool(
	requires_confirmation=lambda arguments: server_needs_confirmation(
		arguments.get("server"), has_model_text(arguments.get("params"))
	),
	confirm_prompt=_confirm_pilot_read,
	needs_user=True,
)
def send_pilot_read_request(
	server: Annotated[str, "Virtual Machine name."],
	path: Annotated[str, "Admin API path after /api/v1/, such as tasks or sites/<site>/monitoring."],
	params: Annotated[
		dict | None,
		'Query parameters, such as {"status": "failed"} or {"lines": 500, "search": "Traceback"}.',
	] = None,
	*,
	ctx: ToolContext,
) -> dict:
	"""Read any GET path of the Pilot Admin API of one server. Pilot runs the benches and sites inside the VM.

	Search the Pilot knowledge base for docs/admin-api-reference.md to find a path and its parameters.
	Paths that return a credential, a login, or a backup file are refused. Performance data (database,
	monitor, metrics, system, storage, site monitoring) comes back exact. Other results are scrubbed.
	Text output keeps its last 20000 characters. The user approves the first call to a server, each call to
	another server, and parameters other than a window, a status, a count, or a search for Traceback or Error.
	"""
	require_server(ctx, server, has_model_text(params))
	path = normalize_pilot_path(path)
	if not PILOT_PATH.fullmatch(path) or PILOT_DENIED_READ_PATHS.fullmatch(path):
		frappe.throw(_("The agent cannot read the Pilot path {0}.").format(path), frappe.PermissionError)

	result = _call_pilot(read_pilot, server, f"/api/v1/{path}", params)
	if not UNSCRUBBED_READ_PATHS.fullmatch(path):
		result = scrub_value(result)
	if isinstance(result, str):
		result = result[-MAXIMUM_TEXT_CHARACTERS:]
	return mark_untrusted(server, result)


def _confirm_snapshot(arguments: dict) -> str:
	return _("Read the performance data of {0}?").format(describe_server(arguments.get("server")))


@tool(
	requires_confirmation=lambda arguments: server_needs_confirmation(arguments.get("server")),
	confirm_prompt=_confirm_snapshot,
	needs_user=True,
)
def get_performance_snapshot(
	server: Annotated[str, "Virtual Machine name."],
	site: Annotated[str | None, "Site name. Without it, only the server and database are read."] = None,
	window: Window = "1h",
	*,
	ctx: ToolContext,
) -> dict:
	"""Read the first pass of a performance investigation in one call. Nothing is scrubbed.

	Returns, keyed by Pilot path: system, monitor/status (with each service process), monitor/history,
	database/diagnostics, processlist, and lockwaits. With a site, also its monitoring (slowest requests,
	jobs, reports, and queries) and the database performance report for time consuming and full table
	scan queries. A path that fails has {"error": ...} and does not stop the others.
	"""
	require_server(ctx, server)
	if site and not re.fullmatch(NAME, site):
		frappe.throw(_("{0} is not a site name.").format(site))

	snapshot = {}
	for label, path, params in _snapshot_reads(site, window):
		try:
			snapshot[label] = read_pilot(server, f"/api/v1/{path}", params)
		except Exception as error:
			snapshot[label] = {"error": str(error)}
	return mark_untrusted(server, snapshot)


def _snapshot_reads(site: str | None, window: str) -> list[tuple[str, str, dict | None]]:
	reads = [
		("system", "system", None),
		("monitor/status", "monitor/status", None),
		("monitor/history", "monitor/history", {"window": window}),
		("database/diagnostics", "database/diagnostics", None),
		("database/processlist", "database/processlist", None),
		("database/lockwaits", "database/lockwaits", None),
	]
	if site:
		reads.append((f"sites/{site}/monitoring", f"sites/{site}/monitoring", {"window": window}))
		for report_type in ("time_consuming_queries", "full_table_scan_queries"):
			params = {"report_type": report_type, "site": site, "limit": 10}
			reads.append(
				(f"database/performance-report/{report_type}", "database/performance-report", params)
			)
	return reads


def _confirm_database_query(arguments: dict) -> str:
	question = _("Run this query on the database of {0} on {1}?").format(
		arguments.get("site"), describe_server(arguments.get("server"))
	)
	return "{0}\n\n{1}".format(question, arguments.get("query"))


@tool(
	requires_confirmation=lambda arguments: server_needs_confirmation(
		arguments.get("server"), sends_text=True
	),
	confirm_prompt=_confirm_database_query,
	needs_user=True,
)
def run_database_query(
	server: Annotated[str, "Virtual Machine name."],
	site: Annotated[str, "Site whose database the query reads."],
	query: Annotated[str, "One SELECT, WITH, EXPLAIN, SHOW, or DESCRIBE statement."],
	*,
	ctx: ToolContext,
) -> dict:
	"""Run one read-only query on a site database, such as EXPLAIN of a slow query or SHOW INDEX FROM a table.

	The query runs in a read-only transaction and stops after 10 seconds. Prefer EXPLAIN to running a slow
	query. The result is exact and is not scrubbed. The password table is refused.
	The user approves each query.
	"""
	require_server(ctx, server, sends_text=True)
	query = query.strip().removesuffix(";")
	if not READ_QUERY.match(query) or REFUSED_QUERY.search(query):
		frappe.throw(_("The agent can run only one read-only query."), frappe.PermissionError)

	if re.match(r"\s*(select|with)\b", query, re.IGNORECASE):
		query = f"SET STATEMENT max_statement_time={QUERY_TIMEOUT_SECONDS} FOR {query}"
	payload = {"site": site, "query": query, "read_only": True}
	return mark_untrusted(
		server, _call_pilot(write_pilot, server, "POST", "/api/v1/database/queries", payload)
	)


def _confirm_pilot_write(arguments: dict) -> str:
	return _("Send {0} /api/v1/{1} to the Pilot of {2} with {3}?").format(
		arguments.get("method"),
		arguments.get("path"),
		describe_server(arguments.get("server")),
		arguments.get("payload") or {},
	)


@tool(requires_confirmation=True, confirm_prompt=_confirm_pilot_write)
def send_pilot_write_request(
	server: Annotated[str, "Virtual Machine name."],
	method: Literal["POST", "PUT", "PATCH"],
	path: Annotated[str, "Admin API path after /api/v1/, such as sites/<site>/actions/clear-cache."],
	payload: Annotated[dict | None, 'JSON body, such as {"process_id": 42}.'] = None,
	*,
	ctx: ToolContext,
) -> dict:
	"""Change something through the Pilot Admin API of one server. Needs a read-write session.

	Examples: POST sites/<site>/actions/clear-cache, sites/<site>/actions/migrate, benches/<bench>/actions/restart,
	tasks/<task>/actions/retry, task-worker/actions/start, migrations/<id>/actions/retry, database/processlist/kill.
	Code, credentials, setup, SQL, and any destruction are refused. Every result is scrubbed.
	"""
	require_read_write(ctx)
	path = normalize_pilot_path(path)
	if not PILOT_PATH.fullmatch(path) or PILOT_DENIED_WRITE_PATHS.fullmatch(path):
		frappe.throw(_("The agent cannot change the Pilot path {0}.").format(path), frappe.PermissionError)
	refuse_destruction(path)
	claim_server(ctx, server)

	result = _call_pilot(write_pilot, server, method, f"/api/v1/{path}", payload)
	return mark_untrusted(server, scrub_value(result))


@tool
def start_region_investigation(
	region: Annotated[str, "Region name, such as pl-waw-1."],
	problem: Annotated[str, "The problem to investigate, with the symptom and when it started."],
	context: Annotated[
		dict | None, "Facts that help, such as the Atlas VM ID, the Atlas host ID, alert names, and times."
	] = None,
	*,
	ctx: ToolContext,
) -> dict:
	"""Hand a host-side problem to the read-only investigator of one region.

	The investigator reads that region's telemetry, records, and Metal hosts, and changes nothing.
	It takes a few minutes. Poll get_region_investigation_status, with wait between polls, until the status is completed or failed,
	then read the report once with get_region_investigation.
	"""
	require_operator(ctx)
	client = AtlasClient.for_operator(frappe.get_doc("Region", region))
	investigation = client.create_investigation(problem, context, ctx.user)
	return {"region": region, "id": investigation["id"], "status": investigation["status"]}


@tool
def get_region_investigation_status(
	region: Annotated[str, "Region name."],
	investigation_id: Annotated[str, "ID from start_region_investigation."],
	*,
	ctx: ToolContext,
) -> dict:
	"""Read only the status of one regional investigation, and its error when it failed. Use it to poll."""
	require_operator(ctx)
	investigation = AtlasClient.for_operator(frappe.get_doc("Region", region)).get_investigation(
		investigation_id
	)
	return {key: investigation.get(key) for key in ("id", "status", "error")}


@tool
def run_region_dashboard_queries(
	region: Annotated[str, "Region name."],
	queries: Annotated[list[str], "Query names of the Atlas Insights workbook, such as q-region-health."],
	*,
	ctx: ToolContext,
) -> dict:
	"""Run Atlas dashboard queries on the telemetry of one region. Batch the queries in one call.

	Each query returns its title, columns, and at most 50 rows. A query that fails returns its error.
	"""
	require_operator(ctx)
	region_doc = frappe.get_doc("Region", region)
	return {name: get_dashboard_query_result(region_doc, name) for name in queries}


def get_dashboard_query_result(region: Document, name: str) -> dict:
	if not frappe.db.exists("Insights Query v3", name):
		return {"error": _("Query {0} does not exist.").format(name)}

	query = frappe.get_doc("Insights Query v3", name)
	if frappe.db.get_value("Insights Workbook", query.workbook, "title") != DASHBOARD_WORKBOOK:
		return {"error": _("{0} is not a query of the {1} workbook.").format(name, DASHBOARD_WORKBOOK)}

	sql = next(
		(
			operation.get("raw_sql")
			for operation in frappe.parse_json(query.operations)
			if operation.get("raw_sql")
		),
		None,
	)
	try:
		columns, rows = region.run_telemetry_sql(sql)
	except Exception as error:
		return {"title": query.title, "error": str(error)}
	return {
		"title": query.title,
		"columns": columns,
		"rows": frappe.parse_json(
			frappe.as_json([[_finite(value) for value in row] for row in rows[:MAXIMUM_DASHBOARD_ROWS]])
		),
		"truncated": len(rows) > MAXIMUM_DASHBOARD_ROWS,
	}


def _finite(value):
	# ClickHouse returns NaN or inf for a division by zero, which JSON cannot hold.
	return None if isinstance(value, float) and not math.isfinite(value) else value


@tool
def get_current_time(*, ctx: ToolContext) -> dict:
	"""Return the current time in UTC and in the time zone of this site."""
	utc = datetime.now(UTC)
	time_zone = get_system_timezone()
	return {
		"utc": utc.isoformat(timespec="seconds"),
		"local": utc.astimezone(ZoneInfo(time_zone)).isoformat(timespec="seconds"),
		"time_zone": time_zone,
	}


@tool
def wait(seconds: Annotated[int, "Seconds to wait, at most 300."], *, ctx: ToolContext) -> dict:
	"""Wait before the next tool call, such as between polls of a regional investigation."""
	seconds = max(0, min(seconds, MAXIMUM_WAIT_SECONDS))
	time.sleep(seconds)
	return {"waited_seconds": seconds}


@tool
def get_region_investigation(
	region: Annotated[str, "Region name."],
	investigation_id: Annotated[str, "ID from start_region_investigation."],
	*,
	ctx: ToolContext,
) -> dict:
	"""Read one regional investigation: its status, its report, and the log of its tool calls.

	When the status is completed or failed, use its report as evidence and name the investigation ID.
	"""
	require_operator(ctx)
	return AtlasClient.for_operator(frappe.get_doc("Region", region)).get_investigation(investigation_id)


def normalize_pilot_path(path: str) -> str:
	return path.strip().removeprefix("/").removeprefix("api/v1/").strip("/")


def _confirm_infra_message(arguments: dict) -> str:
	question = _("Post this message to the infra {0} Raven channel?").format(
		str(arguments.get("kind")).lower()
	)
	return "{0}\n\n{1}".format(question, arguments.get("markdown_message"))


@tool(requires_confirmation=True, confirm_prompt=_confirm_infra_message)
def send_infra_message_to_raven(
	kind: Annotated[Literal["Alert", "Report"], "Alert for a problem, Report for a summary."],
	markdown_message: Annotated[str, "The message in Markdown."],
	*,
	ctx: ToolContext,
) -> dict:
	"""Post an infrastructure alert or report to its Raven channel that Central Settings names."""
	require_operator(ctx)
	url = frappe.get_cached_doc("Central Settings").get_password(
		f"infra_{kind.lower()}_webhook_url", raise_exception=False
	)
	if not url:
		frappe.throw(_("Set the Infra {0} Webhook URL in Central Settings.").format(kind))

	response = requests.post(
		url, json={"message": markdown_message[:MAXIMUM_TEXT_CHARACTERS]}, timeout=(5, 10)
	)
	response.raise_for_status()
	return {"status": "sent"}
