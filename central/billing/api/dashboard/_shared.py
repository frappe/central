# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Shared helpers for the customer dashboard endpoints.

Team resolution + access gating, currency/gateway lookups, and the line-item
humaniser. Endpoint modules (account/invoices/methods) build on these.
"""

from datetime import timedelta
from typing import NoReturn

import frappe
from frappe import _

from central.billing import authz
from central.billing.catalog.subscriptions import team_active_segments
from central.billing.doctype.billing_profile.billing_profile import (
	get_missing_field_labels as _missing_profile_labels,
)
from central.billing.doctype.billing_profile.billing_profile import (
	get_missing_fields as _missing_profile_fields,
)
from central.billing.doctype.billing_profile.billing_profile import (
	get_team_currency as _team_currency,
)
from central.billing.doctype.billing_profile.billing_profile import (
	is_complete as _profile_complete,
)
from central.billing.doctype.billing_profile.billing_profile import (
	require_billing_profile,
)
from central.billing.doctype.payment_method.payment_method import held_method_filters
from central.billing.gateways import capabilities
from central.iam import can

# Tier caps (max_spend) are stored in INR; convert to the team's billing currency
# so a USD team sees a coherent cap-vs-spend comparison.
_FX_TO_INR = {"INR": 1.0, "USD": 83.0}


def _default_team() -> str | None:
	"""The team to show by default: the caller's own, or — for an operator browsing
	without a team — any team with data, so the portal is never empty/broken."""
	team = authz.get_user_team()
	if not team and authz.is_operator():
		team = frappe.db.get_value("Subscription", {}, "team")
	return team


def _resolve_team(team: str | None, require: str = authz.VIEW) -> str:
	"""The team to serve: the caller's own (default), gated by capability.

	Reads require `billing:view` (the default); pass `require=authz.MANAGE` on a
	mutation endpoint that takes a `team` argument."""
	team = team or _default_team()
	if not team:
		frappe.throw(_("Select a team before opening Billing."), frappe.ValidationError)
	authz.require_capability(team, require)
	return team


def _resolve_resize_team(team: str | None, server: str | None) -> str:
	"""The team for a read that prices a resize of `server`. A member who may resize the
	server may see what the resize costs; anyone else needs `billing:view`."""
	if team and server and can(frappe.session.user, team, "server:resize", server=server):
		return team
	return _resolve_team(team)


def _require_view(team: str) -> str:
	"""Gate a read endpoint whose team is derived from a record (e.g. an invoice)."""
	authz.require_billing_view(team)
	return team


def _require_manage(team: str) -> str:
	"""Gate a mutation whose team is derived from a record (e.g. a payment method)."""
	authz.require_billing_manage(team)
	return team


def _project_titles(names) -> dict:
	"""name -> title for a batch of Project ids, one query regardless of how many
	rows reference them (list_subscriptions resolves its `project` link to a
	display title this way instead of one lookup per row)."""
	names = [n for n in set(names) if n]
	if not names:
		return {}
	return {
		p.name: p.title
		for p in frappe.get_all("Project", filters={"name": ["in", names]}, fields=["name", "title"])
	}


def _team_resource_count(team: str) -> int:
	"""How many resources the team is running: its open billing segments (ADR 0010),
	preset and composed alike (#86)."""
	return len(team_active_segments(team))


def _team_clusters(team: str) -> list[str]:
	return sorted({s.cluster for s in team_active_segments(team) if s.cluster})


def currency_for_country(country: str | None) -> str:
	"""Billing currency follows the customer's country: India bills in INR, every
	other country in USD. Derived, not chosen — so a customer can't pick a currency
	that mismatches where they are."""
	from central.billing.india_gst import INDIA

	return "INR" if (country or "").strip() == INDIA else "USD"


def _require_billing_setup(team: str):
	"""Server-side backstop: refuse money movement until the profile is complete."""
	require_billing_profile(team, "add credits or a payment method")


def _has_money_activity(team: str) -> bool:
	"""True once anything denominated in the team's currency exists — a credit
	ledger entry, a payment method, or an invoice. Currency is locked thereafter,
	so a wallet can't end up holding mixed-currency value."""
	return bool(
		frappe.db.exists("Credit Ledger Entry", {"team": team})
		or frappe.get_all("Payment Method", filters={"team": team}, or_filters=held_method_filters(), limit=1)
		or frappe.db.exists("Invoice", {"team": team})
	)


def _gateway_for_currency(currency: str) -> str:
	"""Pick the enabled gateway that is the default for this currency.

	Delegates to the canonical resolver so config (is_default row in the
	Payment Gateway Currency child table) is the single source of truth."""
	from central.billing.gateways.registry import GatewayNotFound, resolve_gateway_for_currency

	try:
		return resolve_gateway_for_currency(currency)
	except GatewayNotFound:
		frappe.throw(
			_(
				"No payment gateway is configured for {0} top-ups. Contact support to add credit to this team."
			).format(currency),
			frappe.ValidationError,
		)


def _enabled_gateway_for_currency(currency: str, adapter_key: str) -> str | None:
	"""Name of the enabled gateway for this adapter, if it is a rail for this currency.

	Unlike the default-resolver this picks by adapter regardless of the is_default
	flag, for a flow that needs a specific rail. A gateway row is named after its
	adapter, so "the Stripe gateway" is a primary-key read, not a search with a tiebreak."""
	if not capabilities.is_rail_for(adapter_key, currency):
		return None
	return _settling_gateway(currency, adapter_key)


def _settling_gateway(currency: str, adapter_key: str) -> str | None:
	"""Name of the enabled gateway for this adapter if it settles this currency, rail or not.

	Only PayPal "Via Razorpay" needs this: it settles USD on Razorpay."""
	if not frappe.db.get_value("Payment Gateway", adapter_key, "is_enabled"):
		return None
	handles = frappe.db.exists("Payment Gateway Currency", {"parent": adapter_key, "currency": currency})
	return adapter_key if handles else None


def _named_gateway(gateway: str | None, currency: str) -> str | None:
	"""Stored name of the gateway the caller named, or None when the caller named none.

	The stored row's adapter_key decides, not the caller's string: the database matches
	a name in any case, so "razorpay" must not pass a check that only "Razorpay" fails."""
	if not gateway:
		return None
	adapter_key = frappe.db.get_value("Payment Gateway", gateway, "adapter_key")
	name = adapter_key and _enabled_gateway_for_currency(currency, adapter_key)
	if not name:
		_refuse_gateway(gateway, currency)
	return name


def _refuse_gateway(gateway: str, currency: str) -> NoReturn:
	"""Refuse a gateway the caller named that cannot take this currency."""
	frappe.throw(_("{0} is not a payment gateway for {1}.").format(gateway, currency), frappe.ValidationError)


def _paypal_gateway_for_currency(currency: str) -> str:
	"""Enabled PayPal gateway that handles this currency (ADR 0007).

	PayPal is a directly-settled standalone gateway — its own merchant account pays
	us out, so a top-up carries a native PayPal capture id the reconciliation job
	(#21) matches against PayPal's ledger. It need not be the currency default (that
	stays Stripe, which serves card top-ups)."""
	gw = _enabled_gateway_for_currency(currency, "Paypal")
	if gw:
		return gw
	frappe.throw(
		_(
			"No enabled PayPal gateway supports {0} top-ups. Choose another payment method, or contact support."
		).format(currency),
		frappe.ValidationError,
	)


def _add_method_gateway(currency: str):
	"""Gateway to add a payment method in this currency.

	Resolves the default gateway for the currency. Where Razorpay is a rail (INR), it
	is preferred over any other default because only Razorpay carries UPI Autopay;
	the adapter drives what rails are shown, not a separate flag."""
	from central.billing.gateways.registry import GatewayNotFound, resolve_gateway_for_currency

	try:
		gw_name = resolve_gateway_for_currency(currency)
	except GatewayNotFound:
		return frappe._dict()

	gw = frappe.db.get_value("Payment Gateway", gw_name, ["name", "adapter_key"], as_dict=True)
	if gw and gw.adapter_key == "Razorpay":
		return gw

	# The default gateway is not Razorpay. Prefer Razorpay for UPI only where it is
	# an enabled rail for this currency (INR).
	if _enabled_gateway_for_currency(currency, "Razorpay"):
		return frappe._dict(name="Razorpay", adapter_key="Razorpay")

	return gw or frappe._dict()


def _card_gateway(currency: str) -> str | None:
	"""The Stripe gateway that saves a card in the console's Stripe card field, where
	Stripe is the default gateway for the currency (ADR 0029). INR cards are saved on
	Razorpay, so INR has none, although Stripe keeps an INR row for its old cards."""
	from central.billing.payments import instruments

	gateway = instruments.gateway_for(instruments.CARD, currency)
	if gateway and frappe.db.get_value("Payment Gateway", gateway, "adapter_key") == "Stripe":
		return gateway
	return None


def _from_inr(amount: float, currency: str) -> float:
	return frappe.utils.flt(frappe.utils.flt(amount) / _FX_TO_INR.get(currency, 1.0), 2)


def _describe_line(team: str, li, period: tuple) -> dict:
	"""Turn a stored line item into a human-readable charge row.

	Resource slugs and plan IDs mean nothing to a customer, so we resolve the
	plan TITLE and spell out what drove the charge: a plan's monthly fee
	(prorated days), or a metered overage above the plan's included allowance.
	"""
	from central.billing.projection.basis import MEASURED

	row = {
		"resource_type": li.resource_type,
		"plan": li.plan,
		"subscription_resource": li.subscription_resource,
		"days": li.days,
		"hours": li.hours,
		"quantity": li.quantity,
		"rate": li.rate,
		"amount": li.amount,
		"unit": li.unit,
		"charge_date": li.charge_date,
		# A projected line knows whether its quantity was observed or inferred; a
		# stored line item is always a fact by the time it reaches an invoice.
		"basis": li.get("basis") or MEASURED,
		# Which Project this resource was tagged into, if any — stamped at generation
		# time on a real Invoice Line Item, or by the same tagging step on a live
		# forecast line (generate._tag_projects), so both read identically here.
		"project": li.get("project"),
		"project_title": li.get("project_title"),
	}
	if li.resource_type == "bundle":
		title = frappe.db.get_value("Plan", li.plan, "title") if li.plan else None
		row["item"] = title or li.plan or "Subscription plan"
		row["kind"] = "Plan"
		# Which machine this line belongs to. A team running three VMs gets three
		# sets of lines, and on the same plan they are otherwise indistinguishable —
		# the plan title alone says what was billed but never what it was billed for.
		# The machine's technical id — what a Virtual Machine is actually named by, and what
		# support and the cluster logs know it as. A friendly name is optional and
		# may be absent or duplicated; this never is.
		row["server"], row["server_id"] = _plan_line_server(li)
		# Hourly lines come from a start, plan-change or stop day: they're
		# tied to one calendar date, so name it. Daily lines span a range within the
		# period — the invoice already carries the period dates, so no suffix.
		# Say WHEN, not just how long. A month with a resize in it is several lines
		# for one server, and "13 day(s)" / "16 hour(s)" leaves the reader to work out
		# the order and the changeover themselves.
		row["detail"] = _billed_window(li)
	else:
		row.update(_describe_metered(team, li, period))
	return row


def _describe_metered(team: str, li, period: tuple) -> dict:
	"""The item, kind and detail of a metered line."""
	from central.billing.revenue.metering import metered_plan_for

	metered_plan = metered_plan_for(li.resource_type)
	title = frappe.db.get_value("Plan", metered_plan.name, "title") if metered_plan else None
	item = title or f"{li.resource_type.title()} overage"
	# A server's own bucket bills on the server; name it so two servers' lines differ.
	if server := _metered_server(li.subscription_resource):
		item += f" · {server}"
	detail = _metered_detail(team, li, period)
	# Such as the AI model and the rate it was converted at, which tell its lines apart.
	if li.get("description"):
		detail += f" · {li.description}"
	return {"item": item, "kind": "Overage", "detail": detail}


def _metered_detail(team: str, li, period: tuple) -> str:
	"""How much a metered line used, and how much of it was included."""
	# Surface the included allowance the usage ran past, so the bill is legible.
	allowance = _rollup_allowance(team, li, period)
	# li.quantity is the BILLABLE overage (usage already minus the allowance). Spell
	# out the metered story so the charge is legible: total used, what was included,
	# and the units actually billed (used − included). Unit is a plain label (Nos, GB).
	unit = li.unit or "units"
	billed = frappe.utils.flt(li.quantity)
	allowance = frappe.utils.flt(allowance)
	if allowance > 0:
		# Legacy plans that still carry a free tier: show used vs included vs billed.
		return (
			f"Metered · {_qty(billed + allowance)} {unit} used · "
			f"{_qty(billed)} billed over {_qty(allowance)} included"
		)
	# No free tier — every used unit is billed at the per-unit rate.
	return f"Metered · {_qty(billed)} {unit} used"


def _rollup_allowance(team: str, li, period: tuple) -> float:
	"""The allowance of the usage month, or else the rollup, that the line billed in its own period."""
	# Each month of a server has its own row and its own bundle.
	start, end = (frappe.utils.getdate(on) for on in period)
	month = frappe.db.get_value(
		"Usage Month",
		[
			["team", "=", team],
			["resource_id", "=", li.subscription_resource],
			["resource_type", "=", li.resource_type],
			["counted_at", "is", "set"],
			["month", "between", [start, end]],
		],
		"locked_allowance",
		order_by="month desc",
	)
	if month is not None:
		return frappe.utils.flt(month)
	filters = [
		["team", "=", team],
		["resource_id", "=", li.subscription_resource],
		["resource_type", "=", li.resource_type],
		["superseded_by", "is", "not set"],
		["period_start", ">=", start],
		["period_start", "<", frappe.utils.add_days(end, 1)],
	]
	return frappe.utils.flt(
		frappe.db.get_value("Usage Rollup", filters, "locked_allowance", order_by="period_start desc")
	)


def _server_name(resource_id: str | None) -> str | None:
	"""The server's own name, falling back to the id metering keys it by."""
	if not resource_id:
		return None
	return frappe.db.get_value("Virtual Machine", resource_id, "title") or resource_id


def _plan_line_server(li) -> tuple[str | None, str | None]:
	"""The server's name and id of a plan line. A monthly service plan line has no server: its
	resource is a service subject (ADR 0031)."""
	if li.unit == "month":
		return None, None
	return _server_name(li.subscription_resource), li.subscription_resource


def _metered_server(resource_id: str | None) -> str | None:
	"""The server's name when the resource is a server, else None."""
	if not resource_id:
		return None
	found = frappe.db.get_value("Virtual Machine", resource_id, ["name", "title"])
	return (found[1] or found[0]) if found else None


def _billed_window(li) -> str | None:
	"""The span a line covers, in the words someone would use for it.

	Whole days read as a date range ("1–13 Aug"); a plan-change date reads as the clock
	hours on that date ("14 Aug, 20:00–24:00"), because that is the day a plan
	changed and the hours are the whole reason it is billed differently.
	"""
	start, end = li.get("period_from"), li.get("period_to")
	if not start or not end:
		# Pre-window invoices (issued before the span was recorded) still say how
		# long, which is what they have.
		if li.unit == "hour" and li.hours:
			on = f" on {frappe.utils.getdate(li.charge_date).strftime('%-d %b')}" if li.charge_date else ""
			return f"{frappe.utils.flt(li.hours):g} hour(s){on}"
		return f"{li.days} day(s)" if li.days else None

	start = frappe.utils.get_datetime(start)
	end = frappe.utils.get_datetime(end)
	if li.unit == "hour":
		# The exclusive end lands on the next midnight; "24:00" reads as the end of
		# the same day, where "00:00" would look like it ran for no time at all.
		finish = "24:00" if end.date() > start.date() else end.strftime("%H:%M")
		return f"{start.strftime('%-d %b')}, {start.strftime('%H:%M')}–{finish}"

	last = end - timedelta(days=1)  # the window's end is exclusive
	if start.date() == last.date():
		return start.strftime("%-d %b")
	if start.month == last.month:
		return f"{start.strftime('%-d')}–{last.strftime('%-d %b')}"
	return f"{start.strftime('%-d %b')} – {last.strftime('%-d %b')}"


def _qty(value) -> str:
	"""Format a metered quantity with thousands separators (90,000), keeping up to two
	decimals only when the count is fractional (e.g. GB)."""
	value = frappe.utils.flt(value)
	return f"{value:,.0f}" if value == int(value) else f"{value:,.2f}"
