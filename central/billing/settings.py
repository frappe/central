# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Reading Billing Settings.

Every billing knob is read through a named function here rather than off the
document, so a caller asks for the policy ("how many days until this invoice is
due?") instead of knowing which field on which Single holds it.

The document is read with `get_cached_doc`, which applies the DocType's field
defaults when nobody has saved the Single yet. Those defaults are therefore the
real fallbacks, and they live in one place — the JSON — instead of being repeated
as constants here. The one exception is the per-currency welcome grant: child rows
can't have defaults, so `ensure_welcome_credit_amounts` seeds them on install.
"""

from contextlib import contextmanager
from contextvars import ContextVar

import frappe

SETTINGS = "Billing Settings"

# What a projection is asking "what if" about. A context variable rather than a
# parameter because the question is asked several layers down — dunning, invoicing and
# credits all read policy — and threading a settings bundle through every one of them
# would put the simulator's concerns into code that has no business knowing it exists.
#
# Nothing here writes. An override changes what a projection *reads*, never what the
# document holds, so the answer to "what would a suspension on the 11th do" costs nobody their
# real configuration.
_overrides: ContextVar[dict | None] = ContextVar("billing_settings_overrides", default=None)


@contextmanager
def overridden(**values):
	"""Read Billing Settings as if these values were saved, for this block only.

	Nests: an inner override wins for the fields it names and leaves the rest alone.
	"""
	merged = {**(_overrides.get() or {}), **{k: v for k, v in values.items() if v is not None}}
	token = _overrides.set(merged)
	try:
		yield merged
	finally:
		_overrides.reset(token)


def active_overrides() -> dict:
	"""What is currently being pretended, if anything — for showing on the output."""
	return dict(_overrides.get() or {})


def _override(field):
	"""The overridden value for `field`, or `_MISSING` when it is not being pretended."""
	return (_overrides.get() or {}).get(field, _MISSING)


class _Missing:
	def __bool__(self):
		return False


_MISSING = _Missing()

# The launch grant, seeded once onto a Billing Settings nobody has saved yet. It is
# a starting point for the accounts team to edit, not a value the code depends on.
LAUNCH_WELCOME_CREDITS = {"INR": 1000.0, "USD": 10.0}


def _settings():
	return frappe.get_cached_doc(SETTINGS)


# The smallest charge every gateway we use accepts, per currency. Razorpay takes at least
# 100 subunits (₹1, $1). Stripe takes at least ₹0.50 or $0.50. Anything above this is charged.
GATEWAY_MINIMUM_CHARGES = {"INR": 1.0, "USD": 1.0}


def minimum_invoice_amount(currency: str | None) -> float:
	"""The smallest total worth invoicing in `currency`. Zero means no minimum."""
	for row in _settings().minimum_invoice_amounts:
		if row.currency == currency:
			return frappe.utils.flt(row.amount)
	return 0.0


def ensure_minimum_invoice_amounts() -> None:
	"""Seed the starting minimums if none is set. An operator changes them in Billing Settings."""
	doc = frappe.get_doc("Billing Settings")
	if doc.minimum_invoice_amounts:
		return
	for currency, amount in GATEWAY_MINIMUM_CHARGES.items():
		if frappe.db.exists("Currency", currency):
			doc.append("minimum_invoice_amounts", {"currency": currency, "amount": amount})
	# The system seeds these defaults during install or a patch, with no user to check.
	doc.save(ignore_permissions=True)
	frappe.clear_cache(doctype="Billing Settings")


def welcome_credit_amount(currency: str) -> float:
	"""What a team billed in `currency` is granted when its first payment method is active.

	Zero when grants are switched off or the currency has no configured amount —
	callers treat both the same way, by not granting."""
	settings = _settings()
	if not settings.grant_welcome_credits:
		return 0.0
	for row in settings.welcome_credit_amounts:
		if row.currency == currency:
			return frappe.utils.flt(row.amount)
	return 0.0


def provision_teams_as_trial() -> bool:
	"""Whether a new team is created as a staging trial — provisioning servers on
	welcome credits without a full billing profile. Off outside staging."""
	return bool(_settings().provision_teams_as_trial)


def is_upi_limit_choice_allowed_by_default() -> bool:
	"""Whether a customer can set a UPI Autopay limit below the maximum, unless the team's
	billing profile says otherwise."""
	return bool(frappe.db.get_single_value(SETTINGS, "allow_upi_limit_choice"))


DEFAULT_PROMOTIONAL_CREDIT_VALIDITY_DAYS = 60


def promotional_credit_validity_days() -> int:
	"""Days a promotional credit stays usable. Every promotional credit expires."""
	override = _override("promotional_credit_validity_days")
	days = override if override is not _MISSING else _settings().promotional_credit_validity_days
	return frappe.utils.cint(days) or DEFAULT_PROMOTIONAL_CREDIT_VALIDITY_DAYS


def invoice_due_days() -> int:
	"""Days between an invoice opening and falling due."""
	override = _override("invoice_due_days")
	if override is not _MISSING:
		return frappe.utils.cint(override)
	return frappe.utils.cint(_settings().invoice_due_days)


def dunning_retry_interval_days() -> int:
	"""Days between payment retries after the payment date. Never less than 1."""
	override = _override("dunning_retry_interval_days")
	days = override if override is not _MISSING else _settings().dunning_retry_interval_days
	return max(1, frappe.utils.cint(days))


def billing_details_grace_days() -> int:
	"""Days an invoice may wait for a team's billing details before we escalate."""
	override = _override("billing_details_grace_days")
	if override is not _MISSING:
		return frappe.utils.cint(override)
	return frappe.utils.cint(_settings().billing_details_grace_days)


def suspension_day() -> int:
	"""Day of the month on which a team with an unpaid invoice is suspended."""
	override = _override("suspension_day")
	if override is not _MISSING:
		return frappe.utils.cint(override)
	return frappe.utils.cint(_settings().suspension_day)


def terminate_after_days() -> int:
	"""Days after suspension before termination is due. Termination only alerts an operator."""
	override = _override("terminate_after_days")
	if override is not _MISSING:
		return frappe.utils.cint(override)
	return frappe.utils.cint(_settings().terminate_after_days)


# Starting points for the snapshot settings; an operator changes them in Billing Settings.
SNAPSHOT_DEFAULTS = {"daily_snapshot_retention_hours": 48, "free_snapshots_per_server": 0}


def ensure_snapshot_settings() -> None:
	"""Seed each snapshot setting that was never stored."""
	_seed_unstored(SNAPSHOT_DEFAULTS)


def _seed_unstored(defaults: dict) -> None:
	"""A saved Single does not take a new field's default, and a stored value, even 0, is the operator's and is kept."""
	singles = frappe.qb.DocType("Singles")
	stored = (
		frappe.qb.from_(singles)
		.select(singles.field)
		.where((singles.doctype == SETTINGS) & singles.field.isin(list(defaults)))
		.run(pluck=True)
	)
	for field, value in defaults.items():
		if field not in stored:
			frappe.db.set_single_value(SETTINGS, field, value)


def daily_snapshot_retention_hours() -> int:
	"""How long a daily snapshot is kept before Central deletes it."""
	return frappe.utils.cint(_settings().daily_snapshot_retention_hours)


def free_snapshots_per_server() -> int:
	"""How many of a server's newest snapshots are free. Older ones are billed by size."""
	return frappe.utils.cint(_settings().free_snapshots_per_server)


# A chargeback can arrive up to about 120 days after the charge, and its handler needs
# the webhook trail; a shorter window would delete what a dispute is matched against.
MIN_PAYMENT_LOG_RETENTION_DAYS = 180


def payment_log_retention_days() -> int:
	"""Rolling window (days) the gateway logs — Payment Attempt and Webhook Event —
	are kept before daily pruning. Never below `MIN_PAYMENT_LOG_RETENTION_DAYS`."""
	return max(frappe.utils.cint(_settings().payment_log_retention_days), MIN_PAYMENT_LOG_RETENTION_DAYS)


def default_gst_rate() -> float:
	"""Output GST rate stamped on a new Indian team's Tax Profile."""
	return frappe.utils.flt(_settings().default_gst_rate)


def gst_status_refresh_days() -> int:
	"""How old a stored GSTIN status may get before the sweep looks it up again."""
	return frappe.utils.cint(_settings().gst_status_refresh_days)


def gst_status_daily_limit() -> int:
	"""Most GSTIN lookups the daily sweep makes."""
	return frappe.utils.cint(_settings().gst_status_daily_limit)


def reporting_usd_to_inr() -> float:
	"""Rate the margin reports turn USD revenue into INR at, or 0 to leave USD out."""
	return frappe.utils.flt(_settings().reporting_usd_to_inr)


GROWTH_DEFAULTS = {"growth_minimum_mrr": 1000}


def ensure_growth_levels() -> None:
	"""Seed each customer growth level that was never stored."""
	_seed_unstored(GROWTH_DEFAULTS)


def growth_levels() -> dict:
	"""The INR MRR level of Customer Month below which a team stays out of growth figures."""
	return {field: frappe.utils.flt(_settings().get(field)) for field in GROWTH_DEFAULTS}


def exchange_rate_url() -> str:
	"""The base URL of the rate API billing reads a month's exchange rate from."""
	return (_settings().exchange_rate_url or "").strip().rstrip("/")


def forecast_notify_ratio() -> float:
	"""Share of a team's cap at which its forecast spend warning fires (0.8 = 80%)."""
	override = _override("forecast_notify_percent")
	if override is not _MISSING:
		return frappe.utils.flt(override) / 100.0
	return frappe.utils.flt(_settings().forecast_notify_percent) / 100.0


def operator_alert_channel() -> str:
	"""Where operator alerts go: Raven, Email, or Raven and Email."""
	return _settings().operator_alert_channel


def operator_alert_emails() -> list[str]:
	"""The named addresses that get operator alerts by email."""
	return _settings().alert_emails()


def muted_operator_alerts() -> list:
	"""The Muted Alerts rows in force now: no end time, or an end time still ahead."""
	now = frappe.utils.now_datetime()
	return [
		row
		for row in _settings().muted_operator_alerts
		if not row.until or frappe.utils.get_datetime(row.until) > now
	]


def raven_connection() -> dict | None:
	"""The Raven site, channel and bot credentials, or None when any one is missing."""
	doc = _settings()
	connection = {
		"site_url": (doc.raven_site_url or "").rstrip("/"),
		"channel_id": doc.raven_channel_id,
		"api_key": doc.raven_api_key,
		"api_secret": doc.get_password("raven_api_secret", raise_exception=False),
	}
	return connection if all(connection.values()) else None


def ensure_welcome_credit_amounts() -> None:
	"""Seed the launch grant amounts if no currency has an amount yet.

	Called from install (fresh sites, where patches are skipped), before tests, and
	a one-time patch (existing sites). Each of those runs once, which is what makes
	this safe: it is a starting point, not a value re-asserted on every migrate. Were
	it re-asserted, removing a currency's grant would be undone the next time anyone
	migrated — the admin would keep losing an argument with the deploy.

	The guard is "nothing is configured", not "the Single was never saved": an admin
	who opens and saves the form before this ever runs would otherwise leave the grant
	permanently unseeded, and welcome credits would quietly stop.
	"""
	settings = frappe.get_doc(SETTINGS)
	if settings.welcome_credit_amounts:
		return

	for currency, amount in LAUNCH_WELCOME_CREDITS.items():
		settings.append("welcome_credit_amounts", {"currency": currency, "amount": amount})
	settings.save(ignore_permissions=True)
