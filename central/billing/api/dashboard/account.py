# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Account-scope dashboard endpoints: identity, billing profile/settings, the
team header, and trust-tier progress.
"""

import frappe
from frappe import _
from frappe.query_builder.functions import Count, Max, Min, Sum
from frappe.rate_limiter import rate_limit

from central.api.models.billing import (
	BillingGeo,
	BillingProfile,
	BillingSettings,
	BillingStanding,
	CollectionModeState,
	CollectionStatus,
	GstRecheck,
	SaveBillingProfileResponse,
	SaveBillingSettingsResponse,
	TeamOverview,
	TrustTier,
	Whoami,
)
from central.billing import authz, settings
from central.billing.api.dashboard._shared import (
	_default_team,
	_has_money_activity,
	_missing_profile_fields,
	_missing_profile_labels,
	_profile_complete,
	_resolve_member_team,
	_resolve_team,
	_team_clusters,
	_team_currency,
	_team_resource_count,
	currency_for_country,
)
from central.billing.doctype.billing_profile.billing_profile import (
	DEFAULT_PAYMENT_DAY,
	LAST_PAYMENT_DAY,
	PAYMENT_DAY_CHANGES_PER_CYCLE,
)
from central.billing.revenue import dunning, gst_status
from central.iam import can

# The one hold a customer clears; the others are Central's to fix.
DETAILS_HOLD = "Billing Details"

# The stored profile fields the edit forms read. Internal and collection fields stay out.
PROFILE_FIELDS = (
	"team",
	"currency",
	"legal_name",
	"email",
	"phone",
	"gstin",
	"gst_status",
	"gst_category",
	"gst_status_checked_at",
	"address_line1",
	"address_line2",
	"city",
	"state",
	"country",
	"pincode",
)


@frappe.whitelist()
def whoami() -> Whoami:
	"""Smoke endpoint: who the SPA is talking as, and their team scope."""
	return Whoami(user=frappe.session.user, team=_default_team(), is_operator=authz.is_operator())


@frappe.whitelist()
def get_billing_profile(team: str | None = None) -> BillingProfile:
	"""The team's billing profile, plus the derived setup state the dashboard
	gates on:

	- `complete` — required fields (currency + legal name + address) all filled;
	  the gate for top-ups / buying credits / adding a payment method.
	- `missing` — required fields still blank.
	- `currency_locked` — true once a wallet credit, payment method, or invoice
	  exists, so the UI disables the currency picker.
	- `supported_currencies` — the allowed set (gateway-backed; not stored on the
	  profile).
	- `gst_state_missing` — an Indian profile with no state; its GST is IGST until one is set.
	- `igst_rate` — the GST rate charged as IGST while the state is missing; None when
	  the state is set or no GST is charged.
	- `payment_method_required`, `welcome_credit`, `open_trial` — see `signups.credit.get_purchase_state`.

	The stored fields (currency, legal name, address, GSTIN, …) come straight off
	the doc for the edit forms; the derived fields drive routing and locking.
	"""
	from central.billing.gateways.registry import supported_currencies
	from central.billing.payments.profile import igst_rate, is_state_missing
	from central.signups.credit import get_purchase_state

	team = _resolve_team(team)
	profile = (
		frappe.db.get_value("Billing Profile", team, PROFILE_FIELDS, as_dict=True)
		if frappe.db.exists("Billing Profile", team)
		else {"team": team}
	)
	missing = _missing_profile_fields(team)
	profile.update(
		{
			"complete": not missing,
			"missing": missing,
			"missing_labels": _missing_profile_labels(team),
			"currency_locked": _has_money_activity(team),
			"supported_currencies": supported_currencies(),
			"gst_lapsed": gst_status.standing(team).lapsed,
			"gst_state_missing": is_state_missing(team),
			"igst_rate": igst_rate(team),
			**get_purchase_state(team),
		}
	)
	return BillingProfile(**profile)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=5, seconds=60 * 60, methods="POST")
def recheck_gst_status(team: str | None = None) -> GstRecheck:
	"""Ask the GST portal about the team's GSTIN again, e.g. after reactivating it.

	The lookup runs in the background; `queued` says whether one was started. The
	profile carries the answer once it is in.
	"""
	team = _resolve_team(team, authz.MANAGE)
	queued = gst_status.recheck(team)
	return GstRecheck(
		team=team,
		queued=queued,
		gst_status=frappe.db.get_value("Billing Profile", team, "gst_status"),
		gst_lapsed=gst_status.standing(team).lapsed,
	)


@frappe.whitelist()
def get_billing_geo() -> BillingGeo:
	"""Dropdown feeds for the billing-address form: the full country list, and
	India's GST states (the single source of truth the Billing Profile validates
	the GSTIN against)."""
	from central.billing.india_gst import india_state_options

	return BillingGeo(
		countries=frappe.get_all("Country", pluck="name", order_by="name asc"),
		india_states=india_state_options(),
	)


def _validate_currency(team: str, currency: str | None):
	"""Currency must be gateway-supported, and is locked once money has moved."""
	if not currency:
		return
	from central.billing.gateways.registry import supported_currencies

	supported = supported_currencies()
	if currency not in supported:
		frappe.throw(
			_("{0} is not a supported billing currency. Choose one of: {1}.").format(
				currency, ", ".join(supported) or "none configured"
			),
			frappe.ValidationError,
		)
	current = frappe.db.get_value("Billing Profile", team, "currency")
	if current and current != currency and _has_money_activity(team):
		frappe.throw(
			_(
				"Billing currency is locked to {0}: this team already has a wallet, payment method, or invoice, so it can't be changed."
			).format(current),
			frappe.ValidationError,
		)


@frappe.whitelist(methods=["POST"])
def save_billing_profile(team: str | None = None, **fields) -> SaveBillingProfileResponse:
	"""Create/update the team's billing identity: currency, legal name, address,
	GSTIN (validated in the controller). Currency is constrained to gateway-
	supported values and locked once the team has money activity."""
	team = _resolve_team(team, authz.MANAGE)
	allowed = (
		"currency",
		"legal_name",
		"email",
		"phone",
		"gstin",
		"address_line1",
		"address_line2",
		"city",
		"state",
		"country",
		"pincode",
	)
	values = {k: v for k, v in fields.items() if k in allowed}

	# Billing currency is derived from the country (India → INR, else USD), not
	# chosen — until money moves, at which point it's locked and left untouched.
	if values.get("country") and not _has_money_activity(team):
		values["currency"] = currency_for_country(values["country"])
	_validate_currency(team, values.get("currency"))

	from central.billing.payments import profile

	profile = profile.create_or_update_billing_profile(team, **values)

	# Once the profile is complete the team is a real customer: assign its entry
	# trust tier, a tax profile, and welcome credits (idempotent — a no-op once
	# each has happened).
	setup_complete = _profile_complete(team)
	if setup_complete:
		from central.billing.payments.provisioning import provision_billing_profile

		provision_billing_profile(team)

	return SaveBillingProfileResponse(
		saved=True,
		team=team,
		gstin=profile.gstin,
		currency=profile.currency,
		setup_complete=setup_complete,
		missing=_missing_profile_fields(team),
		missing_labels=_missing_profile_labels(team),
	)


@frappe.whitelist()
def get_billing_settings(team: str | None = None) -> BillingSettings:
	"""Alert thresholds, the payment day, and the ladder days the payment day form explains."""
	team = _resolve_team(team)
	limits = {
		"last_payment_day": LAST_PAYMENT_DAY,
		"payment_day_changes_per_cycle": PAYMENT_DAY_CHANGES_PER_CYCLE,
		"suspension_day": settings.suspension_day(),
		"last_payment_day_with_retries": dunning.get_last_payment_day_with_retries(),
	}
	if not frappe.db.exists("Billing Profile", team):
		return BillingSettings(
			team=team,
			min_balance=0,
			spend_alert_threshold=0,
			payment_day=DEFAULT_PAYMENT_DAY,
			payment_day_changes_left=PAYMENT_DAY_CHANGES_PER_CYCLE,
			**limits,
		)
	p = frappe.get_doc("Billing Profile", team)
	return BillingSettings(
		team=team,
		min_balance=p.min_balance,
		spend_alert_threshold=p.spend_alert_threshold,
		payment_day=p.payment_day,
		payment_day_changes_left=p.get_payment_day_changes_left(),
		**limits,
	)


@frappe.whitelist(methods=["POST"])
def save_billing_settings(
	team: str | None = None,
	min_balance: float | None = None,
	spend_alert_threshold: float | None = None,
	payment_day: int | None = None,
) -> SaveBillingSettingsResponse:
	"""Update the low-balance / spend alert thresholds and the payment day."""
	team = _resolve_team(team, authz.MANAGE)
	if frappe.db.exists("Billing Profile", team):
		doc = frappe.get_doc("Billing Profile", team)
	else:
		doc = frappe.get_doc({"doctype": "Billing Profile", "team": team})
	if min_balance is not None:
		doc.min_balance = frappe.utils.flt(min_balance)
	if spend_alert_threshold is not None:
		doc.spend_alert_threshold = frappe.utils.flt(spend_alert_threshold)
	if payment_day is not None:
		doc.change_payment_day(payment_day)
	# The team's billing:manage capability was checked above; Billing Profile has no team role.
	doc.save(ignore_permissions=True)
	return SaveBillingSettingsResponse(saved=True)


@frappe.whitelist()
def get_collection_status(team: str | None = None) -> CollectionStatus:
	"""Collection mode + the "Action Required" banner feed (ADR 0005, #50).

	Returns the state the banner renders from: the mode, whether action is required
	and why, the threshold, the numbers (projected total, wallet balance, shortfall),
	and `top_up_due`: the credit to add before the next payment date when the card or
	UPI would be asked for more than its limit (#191). The forecast only informs: a
	team moves to Action Required when a bill is charged, never on this read.

	It also carries `mandate_gap_note`: the networks no rail will auto-charge. This
	is the screen where a customer decides how they want to pay, so it is the honest
	place to say that an Amex or Diners card leaves the wallet as their option —
	before they pick auto-pay and discover it at authorisation (ADR 0023)."""
	team = _resolve_team(team)
	from central.billing.api.dashboard.invoices import get_forecast
	from central.billing.payments import collection_mode, instruments
	from central.billing.revenue import credits

	forecast = get_forecast(team)
	projected = forecast.projected_total
	st = collection_mode.status(team)
	wallet = frappe.utils.flt(credits.get_balance(team)["balance"])
	return CollectionStatus(
		**st,
		top_up_due=None if st["action_required"] else _top_up_due(team, projected),
		projected_total=projected,
		tax_note=forecast.tax_note,
		# The tax the amounts the limit caps include, as the Action Required notice names it.
		limit_tax_note=forecast.limit_tax_note,
		wallet_balance=wallet,
		shortfall=forecast.shortfall,
		currency=_team_currency(team),
		mandate_gap_note=instruments.mandate_gap_note(_team_currency(team)),
	)


def _top_up_due(team: str, projected: float) -> dict | None:
	"""The top-up the banner asks for before the next payment date (#191)."""
	from central.billing.payments import top_up_reminders

	due = top_up_reminders.get_top_up_due(team, forecast=projected)
	if not due:
		return None
	# `labels` are formatted as the reminder email shows them, so both read the same.
	return {
		**{
			key: due[key]
			for key in (
				"amount",
				"amount_with_gst",
				"tax_label",
				"date",
				"limit",
				"has_method",
				"includes_earlier_gst",
			)
		},
		"labels": top_up_reminders.format_due(due),
	}


@frappe.whitelist(methods=["POST"])
def set_collection_mode(team: str | None = None, mode: str | None = None) -> CollectionModeState:
	"""Customer picks how they are collected — Manual Checkout, Prepaid, or back to
	Auto Charge once there is a method that can be charged."""
	team = _resolve_team(team, authz.MANAGE)
	from central.billing.payments import collection_mode

	return CollectionModeState(**collection_mode.choose(team, mode))


@frappe.whitelist()
def get_team_overview(team: str | None = None) -> TeamOverview:
	"""Team header: trust tier, account standing, payment mode, resource count."""
	from central.billing.catalog import entitlements

	team = _resolve_team(team)
	caps = entitlements.get_team_caps(team)
	standing = frappe.db.get_value("Subscription", {"team": team}, "account_standing") or "Current"
	resources = _team_resource_count(team)
	clusters = len(_team_clusters(team))
	currency = _team_currency(team)
	# Caps resolve live from the team's tier level × its currency — no FX.
	return TeamOverview(
		team=team,
		tier=caps.tier,
		max_spend=frappe.utils.flt(caps.max_spend),
		standing=standing,
		resources=resources,
		clusters=clusters,
		currency=currency,
	)


@frappe.whitelist()
def get_trust_tier(team: str | None = None) -> TrustTier:
	"""What the team's trust tier offers, and how to reach the next level.

	Returns the current tier's limits (spend cap in billing currency, resource
	cap), the team's progress (resources used, paid invoices, cumulative paid,
	when it first paid, its last paid invoice amount), and the NEXT tier's
	promotion criteria — so a customer can see what unlocks more headroom.
	"""
	from central.billing.catalog import entitlements
	from central.billing.catalog.subscriptions import team_run_rate

	team = _resolve_team(team)
	currency = _team_currency(team)
	caps = entitlements.get_team_caps(team)
	current_tier = caps.tier

	# The ladder carries per-currency thresholds; everything below reads the row
	# for THIS team's currency, so caps are native (no FX conversion).
	levels = entitlements.get_ladder()
	current_seq = next((l.sequence for l in levels if l.tier == current_tier), None)
	current = next((l for l in levels if l.tier == current_tier), None)
	nxt = next((l for l in levels if current_seq is not None and l.sequence == current_seq + 1), None)

	# Progress signals toward the next level. A team bills in one currency, so its
	# paid invoices are already in that currency — sum them directly.
	resources_used = _team_resource_count(team)
	paid_invoices = frappe.db.count("Invoice", {"team": team, "status": "Paid", "invoice_type": "Billable"})
	paid_rows = frappe.get_all(
		"Invoice",
		{"team": team, "status": "Paid", "invoice_type": "Billable"},
		["amount_paid", "credit_applied", "paid_at"],
	)
	# "Paid to date" is what actually settled each invoice — the card-collected
	# `amount_paid` PLUS credits applied. A credits-settled invoice carries
	# amount_paid=0 (no gateway charge), so summing amount_paid alone reports 0
	# even though the customer's prepaid credits cleared the bill.
	cumulative_paid = sum(
		frappe.utils.flt(r.amount_paid) + frappe.utils.flt(r.credit_applied) for r in paid_rows
	)
	# First/last paid only look at rows with a real settlement time. An invoice paid
	# before `paid_at` existed has no reliable timestamp — falling back to its
	# creation would understate first_paid_at (it can sit Outstanding for days before
	# actually settling), so it's excluded from tenure rather than guessed at.
	timed_rows = sorted((r for r in paid_rows if r.paid_at), key=lambda r: r.paid_at)
	first_paid_at = timed_rows[0].paid_at if timed_rows else None
	last_paid_row = timed_rows[-1] if timed_rows else None
	last_paid_invoice_amount = (
		frappe.utils.flt(last_paid_row.amount_paid) + frappe.utils.flt(last_paid_row.credit_applied)
		if last_paid_row
		else 0
	)

	def level_view(l):
		if not l:
			return None
		row = entitlements.threshold_for(l, currency)
		return {
			"tier": l.tier,
			"sequence": l.sequence,
			"max_spend": frappe.utils.flt(row.max_spend) if row else None,
			"max_resource_count": l.max_resource_count,
			"min_paid_invoices": l.min_paid_invoices,
			"min_cumulative_paid": frappe.utils.flt(row.min_cumulative_paid) if row else None,
		}

	return TrustTier.model_validate(
		{
			"team": team,
			"currency": currency,
			"current": level_view(current),
			"next": level_view(nxt),
			"is_top_tier": nxt is None,
			# What the server-create check compares: the limit (with any override) and the
			# monthly cost before tax of what runs now.
			"spending_limit": frappe.utils.flt(caps.max_spend),
			"running_monthly": team_run_rate(team),
			"progress": {
				"resources_used": resources_used,
				"paid_invoices": paid_invoices,
				"cumulative_paid": frappe.utils.flt(cumulative_paid),
				"first_paid_at": first_paid_at,
				"last_paid_invoice_amount": frappe.utils.flt(last_paid_invoice_amount),
			},
			"all_levels": [level_view(l) for l in levels],
		}
	)


# The in-app notification feed endpoints (list/badge/mark) moved to
# central.notification.api — billing hosts only the email writer now.


@frappe.whitelist()
def get_billing_standing(team: str | None = None) -> BillingStanding:
	"""What the app-wide billing banner shows: the team's overdue invoices, and its invoices
	held until it adds billing details. Each is None when there are none.

	1. A user who may open the team in the console (`has_team_console_access`) may read it,
	   because an overdue invoice stops every member adding spend. The operator bypass may too.
	2. Anyone else is refused.
	3. Amounts and the currency are given only to a user with `billing:view`."""
	team = _resolve_member_team(team)
	shows_amounts = can(frappe.session.user, team, authz.VIEW)
	invoice = frappe.qb.DocType("Invoice")
	held = (
		(invoice.status == "Outstanding") & invoice.due_date.isnull() & (invoice.hold_reason == DETAILS_HOLD)
	)
	return BillingStanding(
		overdue=_invoice_group(team, invoice.status == "Overdue", shows_amounts),
		held=_invoice_group(team, held, shows_amounts),
	)


def _invoice_group(team: str, condition, shows_amounts: bool) -> dict | None:
	"""How many of the team's billable invoices match `condition`, what they ask for, and the
	earliest suspension date among them."""
	invoice = frappe.qb.DocType("Invoice")
	# The route checked console access; totals of the caller's own team read no single document.
	row = (
		frappe.qb.from_(invoice)
		.select(
			Count(invoice.name).as_("count"),
			Sum(invoice.expected_collection).as_("amount"),
			Max(invoice.currency).as_("currency"),
			Min(invoice.suspends_on).as_("suspends_on"),
		)
		.where((invoice.team == team) & (invoice.invoice_type == "Billable") & condition)
	).run(as_dict=True)[0]
	if not row.count:
		return None
	return {
		"count": row.count,
		"amount": frappe.utils.flt(row.amount) if shows_amounts else None,
		"currency": row.currency if shows_amounts else None,
		"suspends_on": row.suspends_on,
	}
