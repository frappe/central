from __future__ import annotations

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce
from frappe.utils import add_to_date, cint, now_datetime

from central.billing.platform.alerts import notify_operators
from central.infrastructure.doctype.pilot_credential.pilot_credential import (
	queue_in_batches,
	queue_replacements,
)
from central.sso import DATUM_TTL

# At one run an hour, all servers take about a day and Atlas gets a steady, low load.
CREDENTIALS_PER_RUN = 100
# A failed attempt waits this long. Work goes to the credential that waited longest, so a
# region that is down does not keep the others back.
RETRY_AFTER_HOURS = 6


def enforce_token_lifetime() -> None:
	"""Hourly: replace each Pilot token that is older than the lifetime in Central Settings."""
	lifetime_days = cint(frappe.db.get_single_value("Central Settings", "pilot_token_lifetime_days"))
	if not lifetime_days:
		return

	queue_replacements(get_expired(lifetime_days))
	queue_in_batches("end_old_tokens", get_waiting_on_stopped_servers(lifetime_days))
	alert_unused_tokens(lifetime_days)


def get_expired(lifetime_days: int) -> list[str]:
	"""Credentials whose current token is too old. A new token that no server used yet is not
	replaced again: not while it waits, and not on a server that is still stopped."""
	credential, server = get_tables()
	status = Coalesce(credential.replacement_status, "")

	return (
		get_attemptable()
		.where(credential.token_hash.isnotnull())
		.where(server.status.notin(("Terminating", "Terminated")))
		.where(Coalesce(credential.replaced_at, credential.creation) < days_ago(lifetime_days))
		.where(status != "Waiting for Server")
		.where((status != "Old Token Ended") | (server.status == "Running"))
		.run(pluck=True)
	)


def get_waiting_on_stopped_servers(lifetime_days: int) -> list[str]:
	"""Credentials whose new token waited too long on a server that is stopped or sleeping."""
	credential, server = get_tables()

	return (
		get_attemptable()
		.where(credential.replacement_status == "Waiting for Server")
		.where(credential.waiting_since < days_ago(lifetime_days))
		# A sleeping server reports Stopped too.
		.where(server.status == "Stopped")
		.run(pluck=True)
	)


def get_attemptable():
	"""Usable credentials with a server and no recent attempt, longest wait first."""
	credential, server = get_tables()
	now = now_datetime()
	retry_before = add_to_date(now, hours=-RETRY_AFTER_HOURS)

	return (
		frappe.qb.from_(credential)
		.join(server)
		.on(server.name == credential.server)
		.select(credential.name)
		.where(credential.status == "Active")
		.where(credential.expires_at.isnull() | (credential.expires_at > now))
		.where(credential.last_attempt_at.isnull() | (credential.last_attempt_at < retry_before))
		.orderby(Coalesce(credential.last_attempt_at, credential.creation))
		.limit(CREDENTIALS_PER_RUN)
	)


def alert_unused_tokens(lifetime_days: int) -> None:
	"""Tell the operators once about each running server that does not use its new token. Its old
	token keeps working, because the server can still depend on it."""
	credential, server = get_tables()
	# A healthy Pilot can stay quiet until it renews its telemetry token.
	wait_days = max(lifetime_days, DATUM_TTL // (24 * 60 * 60))
	unused = (
		frappe.qb.from_(credential)
		.join(server)
		.on(server.name == credential.server)
		.select(credential.name, credential.team, credential.server)
		.where(credential.status == "Active")
		.where(credential.replacement_status == "Waiting for Server")
		.where(credential.waiting_since < days_ago(wait_days))
		.where(credential.operators_alerted_at.isnull())
		.where(server.status == "Running")
		.run(as_dict=True)
	)
	if not unused:
		return

	message = _("The server is running but has not used its new token for {0} days.").format(wait_days)
	frappe.db.set_value(
		"Pilot Credential",
		{"name": ["in", [row.name for row in unused]]},
		{"operators_alerted_at": now_datetime(), "replacement_error": message},
	)
	notify_operators(
		f"Running servers that do not use their new Pilot token: {len(unused)}",
		[
			{
				"alert": "Unused Pilot token",
				"doctype": "Pilot Credential",
				"subject": row.name,
				"team": row.team,
				"detail": f"{row.server}: {message}",
			}
			for row in unused
		],
	)


def get_tables():
	return frappe.qb.DocType("Pilot Credential"), frappe.qb.DocType("Virtual Machine")


def days_ago(days: int):
	return add_to_date(now_datetime(), days=-days)
