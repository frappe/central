# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Operator alerts — the daily sweeps detect trouble; this is what pages a human.

Every alert here is a condition the system already knows about and cannot fix by
itself. Silence is the success case.
"""

import frappe
import requests

from central.billing import settings
from central.billing.payments import decline, first_payment_risk
from central.billing.platform import invariants, kinds, metrics
from central.billing.report import status_figures
from central.billing.revenue import usage_checks

# A webhook we failed to process is a settlement we have not applied. An hour is long
# enough to rule out a retry that is still in flight.
WEBHOOK_FAILED_HOURS = 1

# Past this, an in-flight attempt is one reconciliation has had every chance to answer.
ATTEMPT_STALE_HOURS = 24

# How long an unchanged alert stays quiet after being sent, so an unfixed problem does
# not mail the operators every hour.
REPEAT_AFTER_HOURS = 6

_CACHE_KEY = "billing:last_alert_digest"

RAVEN_SEND_PATH = "/api/method/raven.api.raven_message.send_message"
RAVEN_TIMEOUT_SECONDS = (5, 10)

# One message or email carries at most this many alerts; the Error Log keeps them all.
MAX_ROWS = 50


def stale_attempts() -> list[dict]:
	"""Attempts still in flight long after reconciliation should have answered them."""
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-ATTEMPT_STALE_HOURS)
	return [
		{
			"alert": "stale_attempt",
			"doctype": "Payment Attempt",
			"subject": a.name,
			"team": a.team,
			"detail": f"{a.status} since {a.initiated_at}",
		}
		for a in invariants.unheld_attempts_in_flight(
			cutoff, ["name", "team", "status", "initiated_at"], limit=100
		)
	]


def failed_webhooks() -> list[dict]:
	"""Webhooks that failed to process and have not been retried since."""
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-WEBHOOK_FAILED_HOURS)
	return [
		{
			"alert": "failed_webhook",
			"doctype": "Webhook Event",
			"subject": e.name,
			"team": None,
			"detail": f"{e.gateway} {e.event_type}: {e.error}",
		}
		for e in frappe.get_all(
			"Webhook Event",
			filters={"status": "Failed", "creation": ["<", cutoff]},
			fields=["name", "gateway", "event_type", "error"],
			limit=100,
		)
	]


def invariant_violations() -> list[dict]:
	"""Money the system derives two ways and gets two answers for."""
	return [
		{
			"alert": "invariant",
			"check": v.check,
			"meaning": kinds.get_check_meaning("invariant", v.check),
			"doctype": v.subject_doctype,
			"subject": v.subject,
			"team": v.team,
			"detail": v.detail,
		}
		for v in invariants.audit()
	]


def readiness_gaps() -> list[dict]:
	"""What the next billing run would bill wrongly or not at all."""
	from central.billing.platform import readiness

	return [
		{
			"alert": "readiness",
			"check": v.check,
			"meaning": kinds.get_check_meaning("readiness", v.check),
			"doctype": v.subject_doctype,
			"subject": v.subject,
			"team": v.team,
			"detail": v.detail,
		}
		for v in invariants.audit(checks=readiness.CHECKS)
	]


def held_invoices() -> list[dict]:
	"""Bills still unissued long after their period closed — missing billing details,
	accounting records that never synced, or a GSTIN never checked.

	This is money we are not collecting on resources that are still running, and
	nothing else surfaces it: the invoice has no due date, so dunning never sees it.
	"""
	from central.billing.revenue.invoicing.lifecycle import held_drafts

	# A customer may take time over billing details. A failed sync or GSTIN check is ours to fix.
	details_cutoff = frappe.utils.getdate(
		frappe.utils.add_days(frappe.utils.nowdate(), -settings.billing_details_grace_days())
	)
	yesterday = frappe.utils.add_days(frappe.utils.nowdate(), -1)
	return [
		{
			"alert": "held_invoice",
			"doctype": "Invoice",
			"subject": i.name,
			"team": i.team,
			"detail": f"{i.currency} {i.total} still unissued ({i.hold_reason or 'not opened'}), period closed {i.period_end}",
		}
		for i in held_drafts(held_before=yesterday, limit=100)
		if i.hold_reason != "Billing Details" or frappe.utils.getdate(i.period_end) <= details_cutoff
	]


def suspended_servers_running() -> list[dict]:
	"""Servers dunning suspended but could not stop. The team is not paying for them."""
	sub = frappe.qb.DocType("Subscription")
	vm = frappe.qb.DocType("Virtual Machine")
	rows = (
		frappe.qb.from_(sub)
		.join(vm)
		.on(sub.server_id == vm.name)
		.select(sub.name, sub.team, sub.server_id)
		.where((sub.account_standing == "Suspended") & (vm.status == "Running"))
		.limit(100)
	).run(as_dict=True)
	return [
		{
			"alert": "suspended_server_running",
			"doctype": "Subscription",
			"subject": r.name,
			"team": r.team,
			"detail": f"Server {r.server_id} is suspended for non-payment but still running",
		}
		for r in rows
	]


def termination_due() -> list[dict]:
	"""Overdue invoices past the termination day. A person decides; nothing is deleted for them."""
	from central.billing.revenue import dunning

	policy = dunning.dunning_policy()
	today = frappe.utils.nowdate()
	found = []
	invoices = frappe.get_all(
		"Invoice",
		filters={"invoice_type": "Billable", "status": "Overdue"},
		fields=[
			"name",
			"currency",
			"total",
			*dunning.LADDER_FIELDS,
		],
		limit=100,
	)
	ladders = dunning.get_ladder_dates_by_invoice(invoices)
	for invoice in invoices:
		schedule = dunning.dunning_schedule(ladders[invoice.name], policy)
		if "Terminate" in dunning.stages_reached(schedule, today):
			found.append(
				{
					"alert": "termination_due",
					"doctype": "Invoice",
					"subject": invoice.name,
					"team": invoice.team,
					"detail": f"{invoice.currency} {invoice.total} unpaid since {invoice.due_date}; termination is due",
				}
			)
	return found


def failed_refunds() -> list[dict]:
	"""Refunds a gateway refused. The customer is still owed the money, whether the invoice is
	Cancelled or still Paid (a partial refund, or a charge captured after the invoice was paid)."""
	return [
		{
			"alert": "failed_refund",
			"doctype": "Invoice",
			"subject": r.invoice,
			"team": r.team,
			"detail": f"{r.currency} {r.amount} {'captured after the invoice was paid, ' if r.late_capture else ''}"
			f"not refunded ({r.name}); retry it from the invoice",
		}
		for r in frappe.get_all(
			"Refund",
			filters={"status": "Failed"},
			fields=["name", "invoice", "team", "currency", "amount", "late_capture"],
			limit=100,
		)
	]


def unsettled_captures() -> list[dict]:
	"""Money a gateway took for an invoice that is still unpaid a day later.

	The capture webhook was lost, and reconciliation could not confirm the payment at the gateway.
	"""
	cutoff = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-ATTEMPT_STALE_HOURS)
	attempt = frappe.qb.DocType("Payment Attempt")
	invoice = frappe.qb.DocType("Invoice")
	captures = (
		frappe.qb.from_(attempt)
		.join(invoice)
		.on(invoice.name == attempt.invoice)
		.select(attempt.name, attempt.team, attempt.currency, attempt.amount, attempt.invoice)
		.where(
			(attempt.status == "Captured")
			& invoice.status.isin(("Outstanding", "Overdue"))
			& (attempt.initiated_at < cutoff)
		)
		.limit(100)
		.run(as_dict=True)
	)
	return [
		{
			"alert": "unsettled_capture",
			"doctype": "Payment Attempt",
			"subject": a.name,
			"team": a.team,
			"detail": f"{a.currency} {a.amount} captured, but invoice {a.invoice} is still unpaid",
		}
		for a in captures
	]


def refused_charges() -> list[dict]:
	"""Charges a gateway would not create because our request was wrong, on invoices still unpaid.
	No retry fixes these; the request or the billing profile must be corrected."""
	attempt = frappe.qb.DocType("Payment Attempt")
	invoice = frappe.qb.DocType("Invoice")
	refused = (
		frappe.qb.from_(attempt)
		.join(invoice)
		.on(invoice.name == attempt.invoice)
		.select(attempt.name, attempt.team, attempt.invoice, attempt.failure_reason)
		.where(
			(attempt.failure_code == decline.REQUEST_REFUSED)
			& invoice.status.isin(("Outstanding", "Overdue"))
		)
		.limit(100)
		.run(as_dict=True)
	)
	return [
		{
			"alert": "refused_charge",
			"doctype": "Payment Attempt",
			"subject": a.name,
			"team": a.team,
			"detail": f"Gateway refused the charge for {a.invoice}: {a.failure_reason}",
		}
		for a in refused
	]


def failed_accounting_syncs() -> list[dict]:
	"""Paid invoices the accounting sync gave up on. The customer is not affected; the books are short."""
	return [
		{
			"alert": "failed_accounting_sync",
			"doctype": "Invoice",
			"subject": i.name,
			"team": i.team,
			"detail": f"Accounting sync failed: {i.erpnext_sync_error}",
		}
		for i in frappe.get_all(
			"Invoice",
			filters={"erpnext_sync_status": "Failed"},
			fields=["name", "team", "erpnext_sync_error"],
			limit=100,
		)
	]


SOURCES = (
	invariant_violations,
	readiness_gaps,
	failed_webhooks,
	stale_attempts,
	unsettled_captures,
	refused_charges,
	held_invoices,
	failed_refunds,
	failed_accounting_syncs,
	suspended_servers_running,
	termination_due,
	usage_checks.silent_services,
	usage_checks.usage_mismatches,
	status_figures.figures_at_act,
	first_payment_risk.first_payments_at_risk,
)


def collect() -> list[dict]:
	"""Every open alert. One broken source must not blind the others.

	An alert that does not say what it means takes its source's docstring, so the person who
	reads it knows what is wrong."""
	found = []
	for source in SOURCES:
		try:
			meaning = kinds.get_first_paragraph(source.__doc__)
			found.extend({"meaning": meaning, **alert} for alert in source())
		except Exception:
			frappe.log_error(
				title=f"Billing alert source {source.__name__} failed", message=frappe.get_traceback()
			)
	return found


def notify_operators(title: str, alerts: list[dict]) -> list[str]:
	"""Send alerts to the channel set in Billing Settings and return where they went.

	A failed Raven post falls back to the alert email addresses, so an alert is not dropped.
	"""
	channel = settings.operator_alert_channel()
	sent_to = []
	if "Raven" in channel and _post_to_raven(title, alerts):
		sent_to.append("Raven")
	if ("Email" in channel or not sent_to) and _email(title, alerts):
		sent_to.append("Email")
	return sent_to


def _post_to_raven(title: str, alerts: list[dict]) -> bool:
	"""Post the alerts to the Raven channel as the bot user. Log and return False on failure."""
	raven = settings.raven_connection()
	if not raven:
		frappe.log_error(
			title="Billing operator alert not posted to Raven", message="Raven is not configured."
		)
		return False

	try:
		response = requests.post(
			raven["site_url"] + RAVEN_SEND_PATH,
			headers={"Authorization": f"token {raven['api_key']}:{raven['api_secret']}"},
			json={"channel_id": raven["channel_id"], "text": _raven_message(title, alerts)},
			timeout=RAVEN_TIMEOUT_SECONDS,
		)
		response.raise_for_status()
	except requests.RequestException as error:
		frappe.log_error(title="Billing operator alert not posted to Raven", message=str(error))
		return False
	return True


def _email(title: str, alerts: list[dict]) -> bool:
	"""Mail the alerts to the named addresses. Return False when there are none."""
	recipients = settings.operator_alert_emails()
	if not recipients:
		return False

	frappe.sendmail(
		recipients=recipients,
		subject=title,
		template="operator_alert",
		args={"count": len(alerts), "groups": _groups(alerts), "hidden": max(len(alerts) - MAX_ROWS, 0)},
		delayed=True,
	)
	return True


def _raven_message(title: str, alerts: list[dict]) -> str:
	"""The alerts as Raven message HTML: the title, then each group with what it means and its rows."""
	parts = [f"<p><strong>{frappe.utils.escape_html(title)}</strong></p>"]
	for group in _groups(alerts):
		parts.append(
			f"<p><strong>{group['heading']}</strong> ({len(group['rows'])})<br>{group['meaning']}</p>"
		)
		parts.append(
			"<ul>"
			+ "".join(f"<li>{reference}: {detail}</li>" for reference, detail in group["rows"])
			+ "</ul>"
		)
	hidden = len(alerts) - MAX_ROWS
	if hidden > 0:
		parts.append(f"<p>{hidden} more alerts are in the Error Log.</p>")
	return "".join(parts)


def _groups(alerts: list[dict]) -> list[dict]:
	"""The alerts grouped under a readable name, each group with what it means and its rows.

	Every text is escaped HTML, because a detail can carry a gateway error."""
	escape = frappe.utils.escape_html
	groups: dict[str, dict] = {}
	for alert in alerts[:MAX_ROWS]:
		heading = kinds.get_heading(alert)
		group = groups.setdefault(
			heading, {"heading": escape(heading), "meaning": escape(alert.get("meaning") or ""), "rows": []}
		)
		group["rows"].append(_row(alert))
	return list(groups.values())


def _row(alert: dict) -> list[str]:
	"""Reference and detail as escaped HTML. The reference links to the record in Desk when
	the alert names its DocType."""
	escape = frappe.utils.escape_html
	reference = escape(str(alert["subject"]))
	if alert.get("doctype") and alert["subject"]:
		url = frappe.utils.get_url_to_form(alert["doctype"], alert["subject"])
		reference = f'<a href="{escape(url)}">{reference}</a>'
	if alert["team"]:
		reference += f" ({escape(str(alert['team']))})"
	return [reference, escape(str(alert["detail"]))]


def _digest(alerts: list[dict]) -> str:
	counts: dict[str, int] = {}
	for a in alerts:
		counts[a["alert"]] = counts.get(a["alert"], 0) + 1
	return ", ".join(f"{n} {name}" for name, n in sorted(counts.items()))


def _recently_sent(signature: str) -> bool:
	"""True if this exact digest already went out inside the repeat window."""
	return frappe.cache().get_value(_CACHE_KEY) == signature


def run_operator_alerts() -> dict:
	"""Hourly: tell the operators about anything the sweeps cannot resolve alone.

	An alert muted in Billing Settings is counted but not sent, so a known issue does not
	repeat in the channel while its fix is in progress."""
	muted = kinds.get_muted_keys(settings.muted_operator_alerts())
	found = collect()
	alerts = [alert for alert in found if not kinds.is_muted(alert, muted)]
	silenced = len(found) - len(alerts)
	if not alerts:
		frappe.cache().delete_value(_CACHE_KEY)
		metrics.emit("billing.alerts", open=0, muted=silenced)
		return {"alerts": 0, "muted": silenced, "notified": False}

	signature = _digest(alerts)
	metrics.emit("billing.alerts", open=len(alerts), muted=silenced, digest=signature)
	if _recently_sent(signature):
		return {"alerts": len(alerts), "muted": silenced, "notified": False, "reason": "already sent"}

	sent_to = notify_operators(f"Billing needs attention: {signature}", alerts)
	frappe.cache().set_value(_CACHE_KEY, signature, expires_in_sec=REPEAT_AFTER_HOURS * 3600)
	frappe.log_error(title=f"Billing operator alert: {signature}", message=frappe.as_json(alerts, indent=1))
	return {
		"alerts": len(alerts),
		"muted": silenced,
		"notified": bool(sent_to),
		"sent_to": sent_to,
		"digest": signature,
	}
