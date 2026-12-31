from __future__ import annotations

import re
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import NamedTuple
from zoneinfo import ZoneInfo

import frappe
import requests
from frappe.utils import get_system_timezone, now_datetime
from frappe.utils.file_lock import LockTimeoutError
from frappe.utils.synchronization import filelock

from central.api.pilot import get_telemetry_base_url, region_id_of
from central.sso import mint_datum_token

RESOURCE_ID = "central"
DATUM_WRITE_HOST = "telemetry-svc"
# Datum takes 12 requests a minute from Central. Each log source sends at most one.
MAXIMUM_LINES = 1_000
TRACEBACK_TAIL_CHARACTERS = 1_024
REQUEST_TIMEOUT_SECONDS = 30
MAXIMUM_VALUE_CHARACTERS = 1_000
# A session ID, key or token. With a session ID, a reader of the logs could act as that user.
TOKEN = re.compile(r"(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{32,}")
EXCEPTION_LINE = re.compile(r"^([A-Za-z_][\w.]*)(?::|$)")
ERROR_LOG_FIELDS = [
	"method",
	"error",
	"fingerprint",
	"trace_id",
	"metadata",
	"reference_doctype",
	"reference_name",
]
# The records whose changes matter for security: access, payments, mail and code.
WATCHED_DOCTYPES = (
	"User",
	"Server Script",
	"System Settings",
	"Central Settings",
	"Central SSO Settings",
	"Payment Gateway",
	"Email Account",
	"Email OAuth Provider",
	"Social Login Key",
	"OAuth Client",
	"Webhook",
	"Warpgate Access",
)
# These fields can hold the ID of a user, which is not the email.
USER_FIELDS = ("user", "actor", "owner", "docname", "deleted_name")


class LogSource(NamedTuple):
	"""The records of one DocType that Central sends to Datum."""

	doctype: str
	fields: list[str]
	get_lines: Callable[[LogSource, list[frappe._dict]], list[dict]]
	filters: tuple[list, ...] = ()
	# The field that names the event. Without it, the DocType does.
	event_field: str | None = None
	# Rows become visible this long after their creation. A slow transaction commits late.
	delay: timedelta = timedelta(minutes=1)

	@property
	def cursor_key(self) -> str:
		return f"central:telemetry:{frappe.scrub(self.doctype)}_cursor"


class LogPublisher:
	"""Sends the new records of one source to the Datum of the Central telemetry region."""

	def __init__(self, region: str, source: LogSource):
		self.region = region
		self.source = source

	def publish(self) -> None:
		rows = self.get_new_rows()
		if rows and send_to_datum(
			self.region, "/v1/logs/ingest", {"lines": self.source.get_lines(self.source, rows)}
		):
			frappe.cache.set_value(self.source.cursor_key, str(rows[-1].creation))

	def get_new_rows(self) -> list[frappe._dict]:
		"""Read after the cursor. The log store compares creation as text, so the cursor uses the same form.
		The first lower bound is stored before the first push, so a failed push does not move it forward."""
		until = now_datetime() - self.source.delay
		cursor = frappe.cache.get_value(self.source.cursor_key)
		if not cursor:
			cursor = str(until - timedelta(minutes=5))
			frappe.cache.set_value(self.source.cursor_key, cursor)
		return frappe.get_all(
			self.source.doctype,
			filters=[["creation", ">", cursor], ["creation", "<=", str(until)], *self.source.filters],
			fields=["name", "creation", *self.source.fields],
			order_by="creation asc",
			limit=MAXIMUM_LINES,
		)


def get_central_telemetry_region() -> str | None:
	"""The region whose Datum takes the Central telemetry: the one with Central Telemetry Region set."""
	return frappe.db.get_value("Region", {"is_central_telemetry_region": 1}, "name")


def get_central_datum_url(region: str) -> str | None:
	"""The public address of the Datum of a region. The reported endpoint is on the WireGuard mesh,
	which Central is not on. Central sends nothing while that Datum does not report itself Available."""
	if not get_telemetry_base_url(region):
		return None

	proxy_domain = frappe.db.get_value("Region", region, "proxy_domain")
	return f"https://{DATUM_WRITE_HOST}.{proxy_domain}" if proxy_domain else None


def get_machine_credential(resource_id: str) -> dict[str, str]:
	"""The Datum address and a token for the Datum agent on the machine that runs Central.
	`datum_agent/refresh-token.sh` calls this. The machine has its own resource ID, because Datum limits
	the requests of each one, and the app uses its limit for its own logs."""
	if resource_id == RESOURCE_ID:
		raise ValueError(f"{RESOURCE_ID} is the resource ID of the app. Give the machine its own.")

	region = get_central_telemetry_region()
	endpoint = get_central_datum_url(region) if region else None
	if not endpoint:
		raise ValueError("No region with Central Telemetry Region set has an Available Datum.")

	return {"endpoint": endpoint, "token": mint_datum_token(region_id_of(region), resource_id)}


def send_to_datum(region: str, path: str, payload: dict) -> bool:
	"""Post one payload to the Datum of a region as Central. A failure is a warning, not an Error Log,
	so an unreachable Datum does not make a Central error each minute. Returns whether Datum took it."""
	url = get_central_datum_url(region)
	if not url:
		return False

	token = mint_datum_token(region_id_of(region), RESOURCE_ID)
	try:
		response = requests.post(
			f"{url.rstrip('/')}{path}",
			headers={"Authorization": f"Bearer {token}"},
			json=payload,
			timeout=REQUEST_TIMEOUT_SECONDS,
		)
		response.raise_for_status()
	except requests.RequestException as error:
		frappe.logger("central.telemetry").warning(f"Datum push to {path} failed: {error}")
		return False
	return True


def publish_logs() -> None:
	"""Scheduled every minute. Does nothing until a region has Central Telemetry Region set."""
	region = get_central_telemetry_region()
	if not region:
		return

	try:
		with filelock("central:telemetry:logs", timeout=0):
			# When Datum hangs, each push waits for the timeout. The next run sends what is left.
			stop_at = time.monotonic() + REQUEST_TIMEOUT_SECONDS
			for source in LOG_SOURCES:
				if time.monotonic() >= stop_at:
					return
				LogPublisher(region, source).publish()
	except LockTimeoutError:
		return


def get_error_lines(source: LogSource, rows: list[frappe._dict]) -> list[dict]:
	return [to_log_line(row) for row in rows]


def get_security_lines(source: LogSource, rows: list[frappe._dict]) -> list[dict]:
	"""One line for each record: who did what, and to which record. The values of a change stay in Central."""
	ids = {row[field] for row in rows for field in USER_FIELDS if row.get(field)}
	emails = dict(frappe.get_all("User", {"name": ["in", list(ids)]}, ["name", "email"], as_list=True))
	emails |= {user: user for user in frappe.STANDARD_USERS}
	return [to_security_line(source, row, emails) for row in rows]


def get_attributes(source: LogSource, row: frappe._dict, emails: dict[str, str]) -> dict:
	attributes = {field: row[field] for field in source.fields if field != source.event_field}
	attributes["record"] = row.name
	attributes |= {field: emails.get(row[field], row[field]) for field in USER_FIELDS if row.get(field)}
	if source.doctype == "Activity Log" and row.user not in emails:
		# A refused sign-in holds what the person typed, which can be a password.
		attributes["user"] = "unknown"
	if source.doctype == "Version":
		version = frappe.parse_json(row.data or "{}")
		attributes["data"] = get_changed_fields(version)
		attributes["new_roles"] = get_new_roles(version)
	return attributes


def to_security_line(source: LogSource, row: frappe._dict, emails: dict[str, str]) -> dict:
	return {
		"ts": to_utc(row.creation).isoformat(),
		"product": "central",
		"service": "security",
		"level": "info",
		"source": frappe.scrub(source.doctype),
		"message": row[source.event_field] if source.event_field else source.doctype,
		"attributes": {
			name: TOKEN.sub("***", str(value))[:MAXIMUM_VALUE_CHARACTERS]
			for name, value in get_attributes(source, row, emails).items()
			if value not in (None, "")
		},
	}


def get_changed_fields(version: dict) -> str:
	"""The names of the fields that a Version changed. The old and new values can be secrets."""
	changes = (
		change
		for kind in ("changed", "added", "removed", "row_changed")
		for change in version.get(kind) or []
	)
	return ", ".join(sorted({change[0] for change in changes}))


def get_new_roles(version: dict) -> str:
	"""The roles that a change gives to a user, in a new row or in a row that had another role. A role name is not
	a secret. Has Role cannot show this, because its rows take the creation time of the user."""
	roles = {row["role"] for table, row in version.get("added") or [] if table == "roles"}
	for table, _index, _name, changes in version.get("row_changed") or []:
		if table == "roles":
			roles |= {new for field, _old, new in changes if field == "role"}
	return ", ".join(sorted(roles))


def to_utc(moment: datetime) -> datetime:
	return moment.replace(tzinfo=ZoneInfo(get_system_timezone())).astimezone(UTC)


def to_log_line(row: frappe._dict) -> dict:
	"""One Datum log line. The form data in the metadata stays out, because it can hold secrets."""
	metadata = frappe.parse_json(row.metadata or "{}") or {}
	traceback = (row.error or "").strip()
	last_line = traceback.splitlines()[-1] if traceback else ""
	match = EXCEPTION_LINE.match(last_line)
	title = (row.method or last_line).strip()
	attributes = {
		"error_log": row.name,
		"fingerprint": row.fingerprint or "",
		"request_id": row.trace_id or "",
		"exception": match.group(1) if match else "",
		"unhandled": "1" if is_unhandled(title, last_line, metadata) else "0",
		"kind": metadata.get("type") or "",
		"path": metadata.get("path") or metadata.get("job_name") or "",
		"traceback": TOKEN.sub("***", traceback)[-TRACEBACK_TAIL_CHARACTERS:],
		"reference_doctype": row.reference_doctype or "",
		"reference_name": row.reference_name or "",
	}
	return {
		"ts": to_utc(row.creation).isoformat(),
		"product": "central",
		"service": "central",
		"level": "error",
		"source": "error_log",
		"message": title,
		"attributes": {name: value for name, value in attributes.items() if value},
	}


def is_unhandled(title: str, last_line: str, metadata: dict) -> bool:
	"""A job or request that raised, as opposed to an error that Central logs on purpose."""
	if metadata.get("type") == "background_job":
		return title == metadata.get("job_name")
	return metadata.get("type") == "http_request" and bool(last_line) and last_line.endswith(title)


LOG_SOURCES = (
	LogSource("Error Log", ERROR_LOG_FIELDS, get_error_lines, delay=timedelta()),
	LogSource(
		"Activity Log",
		["user", "owner", "operation", "status", "ip_address"],
		get_security_lines,
		(["operation", "in", ["Login", "Logout", "Impersonate"]],),
		event_field="operation",
	),
	LogSource(
		"Activity Event",
		["actor", "event", "category", "resource_type", "resource_label", "server", "team"],
		get_security_lines,
		(["category", "in", ["access", "action", "member", "team"]],),
		event_field="event",
	),
	# Frappe writes these every 15 minutes, with the time of the export.
	LogSource(
		"Access Log",
		["user", "export_from", "report_name", "file_type"],
		get_security_lines,
		delay=timedelta(minutes=20),
	),
	LogSource(
		"Version",
		["owner", "ref_doctype", "docname", "data"],
		get_security_lines,
		(["ref_doctype", "in", WATCHED_DOCTYPES],),
	),
	LogSource(
		"Deleted Document",
		["owner", "deleted_doctype", "deleted_name"],
		get_security_lines,
		(["deleted_doctype", "in", WATCHED_DOCTYPES],),
	),
	# A Version does not record a new record, so new scripts and accounts come from their own tables.
	LogSource("Server Script", ["owner", "script_type", "disabled"], get_security_lines),
	# A System User is an account that got a role with Desk access when it was created.
	LogSource("User", ["owner", "email", "user_type"], get_security_lines),
)
