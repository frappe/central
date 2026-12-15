from __future__ import annotations

import frappe
import requests
from frappe import _
from frappe.utils import cint, flt, nowdate
from frappe.utils.translations import N_

from central.central.doctype.activity_event.activity_event import ActivityEvent, get_detail, truncate
from central.central.doctype.activity_event.tracked import AI
from central.integrations.grove import GroveClient
from central.services.doctype.team_service.team_service import AI_SERVICE

# The top share a team can set, so a key at its alert still has room before the cap stops it.
KEY_CAP_ALERT_MAXIMUM = 95
# Connect, read. A paid creation waits this long on Grove for its key, then boots without one.
BUNDLED_MINT_TIMEOUT_SECONDS = (30, 30)


def get_ai_service(team: str) -> str | None:
	"""The team's AI Team Service, None while AI is off for it."""
	return frappe.db.get_value("Team Service", {"team": team, "add_on_service": AI_SERVICE})


def enable(team: str) -> str:
	"""Turn AI on for a team. Safe to repeat. The record registers the team at Grove before it
	saves, so a refusal there leaves no row here."""
	# Two enables at once would both pass the check below; the team row serialises them.
	frappe.db.get_value("Team", team, "name", for_update=True)
	if name := get_ai_service(team):
		return name

	service = frappe.get_doc(
		{"doctype": "Team Service", "team": team, "add_on_service": AI_SERVICE, "status": "Active"}
	)
	# The route checked service:manage; Team Service is operator-only because it holds secrets.
	service.insert(ignore_permissions=True)

	return service.name


def create_key(team: str, label: str, geography: str, cap: int) -> dict:
	"""Mint a key at Grove and record who did it. A refused mint records nothing."""
	key = GroveClient.from_settings().provision_key(team, label, geography, cap)
	details = [
		get_detail(N_("Geography"), new=key.get("geography") or geography),
		get_detail(N_("Monthly cap in USD"), new=cap),
	]
	record_event(team, "ai.key_created", label, details)
	return key


def get_bundled_credits(plan: str | None) -> int:
	"""The whole US dollars of AI usage a month that come with a server on `plan`, 0 for none."""
	return cint(frappe.db.get_value("Plan", plan, "ai_credits")) if plan else 0


def get_team_bundled_credits(team: str) -> int:
	"""The AI credits a month, in whole US dollars, of the plans of every server the team is
	billed for."""
	from central.billing.catalog.subscriptions import active_segments

	segments = active_segments({"team": team, "server_id": ["is", "set"]})
	plans = [segment.plan for segment in segments if segment.plan]
	if not plans:
		return 0

	credits = dict(frappe.get_all("Plan", {"name": ["in", plans]}, ["name", "ai_credits"], as_list=True))
	return sum(cint(credits.get(plan)) for plan in plans)


def create_bundled_key(action) -> dict | None:
	"""Mint the key a paid server boots with: the team's own, in Grove's default geography, with
	the AI credits of the server's plan as its monthly cap, and AI turned on for the team first.
	None for a free trial, a plan that bundles none and a Central not enrolled at Grove, and when
	Grove refuses or is slow, which is logged against the creation: the server boots without a
	key and the team creates one on the LLM page. A crash after the mint leaves a capped key that
	no record names; the team's keys list shows it."""
	credits = get_bundled_credits(action.get_configuration().plan)
	if action.is_free_trial or not credits or not frappe.get_cached_doc("AI Settings").is_enrolled:
		return None

	try:
		enable(action.team)
		key = GroveClient.from_settings().provision_key(
			action.team, get_server_key_title(action.title), cap=credits, timeout=BUNDLED_MINT_TIMEOUT_SECONDS
		)
	except Exception:
		frappe.log_error(
			title="Bundled AI key mint failed",
			reference_doctype="Resource Action",
			reference_name=action.name,
		)
		return None

	action.db_set("ai_key", key["name"])
	return key


def revoke_bundled_key(team: str, key: str) -> None:
	"""The queued revoke of the key a failed creation minted: no server holds its secret."""
	# ponytail: one try, a failure is the job's error; retry like a trial key's revoke if keys are left live.
	GroveClient.from_settings().revoke_key(team, key)


def get_server_key_title(title: str) -> str:
	"""A server's title with a suffix: Grove uses a title once per team, revoked keys included, so
	a retried creation and a key that replaces a revoked one each need their own."""
	return f"{title[:130]} ({frappe.generate_hash(length=6)})"


def can_add_server_key(team: str, server: str) -> bool:
	"""Whether a site may create an AI key for its server: the server is billed, Central is
	enrolled at Grove, no converted trial's key is on its way to the team, and the server has no
	live key of its team. A key the team revoked counts as none."""
	from central.services.doctype.ai_trial_key.ai_trial_key import AITrialKey

	if not frappe.get_cached_doc("AI Settings").is_enrolled or AITrialKey.is_handover_pending(team):
		return False
	if not frappe.db.exists("Subscription", {"team": team, "server_id": server}):
		return False
	if not AITrialKey.get_team_key(server):
		return True

	return (AITrialKey.get_server_credits(server) or {}).get("state") == "Ended"


def lock_server_key(server: str) -> None:
	"""Hold the server's row until the request ends, so two calls that give the server a key run
	one after the other, and refuse the second. A locking read sees the key that the first call
	wrote. A plain read of a transaction that began before it may not."""
	locked = frappe.db.get_value("Virtual Machine", server, "ai_key", for_update=True)
	if locked != frappe.db.get_value("Virtual Machine", server, "ai_key"):
		frappe.throw(_("This server just got an AI key. Refresh the page."))


def create_server_key(server: str, cap: int) -> dict:
	"""Mint a key of the server's team in Grove's default geography, with `cap` whole USD a month,
	titled by the server, and make it the server's AI key, with AI turned on for the team first.
	→ the key as Grove answers the mint, secret included."""
	team, title = frappe.db.get_value("Virtual Machine", server, ["team", "title"])
	enable(team)
	key = create_key(team, get_server_key_title(title or server), None, cap)
	frappe.db.set_value("Virtual Machine", server, "ai_key", key["name"])
	return key


def get_key_site_config(gateway_url: str, api_key: str) -> dict:
	"""The common_site_config entry a site's apps read a Grove key from: the shape Pilot writes
	for a team's own keys."""
	return {"ai_keys": [{"gateway_url": gateway_url, "api_key": api_key}]}


def revoke_key(team: str, key: str) -> None:
	"""Revoke one of the team's keys at Grove and record who did it, by the key's title."""
	client = GroveClient.from_settings()
	keys = {row["name"]: row for row in client.get_figures(team)["keys"]}
	if key not in keys:
		frappe.throw(_("This API key isn't in this team. Refresh the page and try again."))

	client.revoke_key(team, key)
	record_event(team, "ai.key_revoked", get_key_label(keys[key]))


def set_key_caps(team: str, caps: dict[str, int]) -> list[dict]:
	"""Set several keys' monthly caps at Grove, all or none, and record one event per key."""
	rows = GroveClient.from_settings().update_caps(team, caps)
	for row in rows:
		if row["name"] in caps:
			cap = get_detail(N_("Monthly cap in USD"), new=caps[row["name"]])
			record_event(team, "ai.key_cap_changed", get_key_label(row), [cap])
	return rows


def set_prompt_logging(team: str, enabled: bool) -> bool:
	"""Whether Grove's gateways store the team's prompts and outputs. Grove holds the setting."""
	updated = bool(GroveClient.from_settings().update_team(team, log_payloads=enabled)["log_payloads"])
	record_event(
		team,
		"ai.prompt_logging_changed",
		details=[get_detail(N_("Prompt logging"), new="on" if updated else "off")],
	)
	return updated


def set_key_cap_alert(team: str, percent: int) -> None:
	"""Set the share of a key's monthly cap at which the team is told, 0 to turn it off."""
	if not 0 <= percent <= KEY_CAP_ALERT_MAXIMUM:
		frappe.throw(
			_("Set the usage alert to a percentage from 1 to {0}, or 0 to turn it off.").format(
				KEY_CAP_ALERT_MAXIMUM
			)
		)

	service = frappe.get_doc("Team Service", get_ai_service(team))
	service.db_set("key_cap_alert_percent", percent)
	service.save_version()


def get_key_label(row: dict) -> str:
	"""How the feed names a key: its title, else its masked secret, else its Grove name."""
	return row.get("title") or row.get("masked") or row["name"]


def record_event(team: str, event: str, label: str | None = None, details: list[dict] | None = None) -> None:
	"""Record an AI change on the team's AI service. Grove sees only Central, so only Central knows who."""
	service = frappe.get_doc("Team Service", get_ai_service(team))
	ActivityEvent.record(service, event, AI, label=truncate(label), details=details)


def stop_team_keys(team: str) -> None:
	"""Tell Grove that a team is closing. Grove revokes every live key; what else closing takes is
	Grove's to decide."""
	if get_ai_service(team):
		GroveClient.from_settings().archive_team(team)


def set_team_suspended(team: str, suspended: bool) -> None:
	"""Pause or resume every key of a team at Grove. Unlike revoking, this can be undone."""
	if get_ai_service(team):
		GroveClient.from_settings().update_team(team, suspended=suspended)


def alert_keys_near_cap() -> int:
	"""Hourly job: tell each team once about every key near its monthly cap, at the share the
	team set on its AI Team Service. Returns the count sent."""
	sent = 0
	for row in frappe.get_all(
		"Team Service",
		{"add_on_service": AI_SERVICE, "status": "Active", "key_cap_alert_percent": (">", 0)},
		["team", "key_cap_alert_percent"],
	):
		try:
			sent += alert_team_keys(row.team, row.key_cap_alert_percent)
		except (frappe.ValidationError, requests.HTTPError):
			frappe.log_error(title=f"AI key cap alert failed for {row.team}", message=frappe.get_traceback())

	return sent


def alert_team_keys(team: str, percent: int) -> int:
	"""Send at most one `ai_key_cap_near` per key, cap and month. Returns the count sent."""
	from central.notification.engine import dispatch

	month = nowdate()[:7]
	sent = 0
	for key in GroveClient.from_settings().get_figures(team)["keys"]:
		if not is_near_cap(key, percent):
			continue

		cap = round(flt(key["cap"]), 2)
		reference = f"{key['name']}:{cap}:{month}"
		if frappe.db.exists(
			"Team Notification",
			{"team": team, "event_type": "ai_key_cap_near", "reference_name": reference},
		):
			continue

		alert = dispatch(
			team,
			"ai_key_cap_near",
			reference_name=reference,
			context={
				"title": key["title"],
				"cap": "{0:.2f}".format(cap),
				"percent": int(flt(key["month_spent"]) * 100 / cap),
			},
		)
		sent += int(bool(alert.get("created")))

	return sent


def is_near_cap(key: dict, percent: int) -> bool:
	cap = flt(key.get("cap"))
	return key.get("status") == "active" and cap > 0 and flt(key.get("month_spent")) >= cap * percent / 100


def register_team(team: str) -> dict:
	"""Register the team at Grove under the team id, then send the name of its tier. Grove keeps
	nothing else about the team."""
	client = GroveClient.from_settings()
	registered = client.provision_team(team) or {}
	client.update_team(**get_team_limits(team))
	return registered


def get_team_limits(team: str) -> dict:
	"""What Central tells Grove about the team, and the body of the Webhook that carries it (a
	`jinja` hook method, rendered when the delivery runs): the name of its tier, whose key count,
	monthly spend limit and rate limits Grove holds (untiered: "", Grove's default tier), and
	`observed_at`, the Billing Profile's `modified`, which Grove keeps so a retried or reordered
	delivery never overwrites a newer one (no profile yet: None, and the body applies)."""
	from central.billing.catalog.entitlements import get_team_caps

	observed_at = frappe.db.get_value("Billing Profile", team, "modified")
	return {
		"team": team,
		"tier": get_team_caps(team).tier or "",
		"observed_at": str(observed_at) if observed_at else None,
	}


def on_level_update(doc, method: str | None = None) -> None:
	"""Trust Tier Level hook: a renamed label renames the Tier at Grove, with every team on it.
	Direct and inside the save, since a Webhook body carries no old value: with Grove down the
	save fails and is tried again later. A Central not enrolled at Grove still edits its levels."""
	before = doc.get_doc_before_save()
	if not (before and before.tier and doc.has_value_changed("tier")):
		return
	if frappe.get_cached_doc("AI Settings").is_enrolled:
		GroveClient.from_settings().rename_tier(before.tier, doc.tier)


def get_overview(team: str) -> dict:
	"""The team's AI at a glance: `spend` (this month's, and the keys' caps against the tier's
	spend limit), this month's `usage`, `awaiting_first_request` (no usage of the team has landed yet),
	the `geographies` a key may be minted in and `bundled_credits`, the AI credits a month that
	come with its servers' plans. What a key may call and how fast is the key's own: see
	`list_api_keys`."""
	client = GroveClient.from_settings()
	figures = client.get_figures(team)
	return {
		"spend": figures["spend"],
		"usage": get_month_usage(team, figures["usage"]),
		"awaiting_first_request": figures["awaiting_first_request"],
		"geographies": client.list_geographies(),
		"billing_rate": get_billing_rate(team),
		"bundled_credits": get_team_bundled_credits(team),
	}


def get_billing_rate(team: str) -> dict | None:
	"""The rate this month's AI cost is billed at in the team's currency. None unless that is not USD."""
	from central.billing.revenue.exchange_rates import month_rate
	from central.billing.revenue.usage_ledger import utc_today

	# The same currency the team is subscribed and billed in; a team with none is not billed.
	currency = frappe.db.get_value("Billing Profile", team, "currency")
	if not currency or currency == "USD":
		return None
	month = utc_today().replace(day=1)
	try:
		found = month_rate("USD", currency, month)
	except Exception as error:
		# The page still shows the usage in USD. Not an Error Log: every page view would add one.
		frappe.logger("billing").warning(f"No USD to {currency} rate for {month}: {error!r}")
		return None
	return {"currency": currency, "rate": found.rate, "rate_date": str(found.rate_date), "month": str(month)}


def get_month_usage(team: str, usage: dict) -> dict:
	"""This month's requests, tokens and cost off the team's figures, with the window, Grove's
	as-of time and one total per day so far (`daily`) for the overview's sparklines."""
	return {
		**(usage.get(team) or {"requests": 0, "tokens": 0, "cost": 0}),
		"from_date": usage["from_date"],
		"to_date": usage["to_date"],
		"as_of": usage["as_of"],
		"daily": get_day_totals(usage),
	}


def get_day_totals(usage: dict) -> list[dict]:
	"""Every day of the period in order, each with the team's requests, tokens and cost summed
	over its models, zeros on a quiet day: one point per day for a sparkline."""
	days = frappe.utils.date_diff(usage["to_date"], usage["from_date"]) + 1
	totals = {
		str(frappe.utils.add_days(usage["from_date"], offset)): {"requests": 0, "tokens": 0, "cost": 0}
		for offset in range(days)
	}
	for row in usage["daily_summary"]:
		for field in ("requests", "tokens", "cost"):
			totals[row["day"]][field] += row[field]
	return [{"day": day, **fields} for day, fields in totals.items()]


def get_models(team: str, geography: str | None = None) -> list[dict]:
	"""The published models a key of `team` in `geography` (Grove's default when None) may call,
	what each takes and gives, and the API surfaces it answers on. Grove decides; Central only
	shows them."""
	return shape_models(GroveClient.from_settings().list_models(team=team, geography=geography))


def shape_models(rows: list[dict]) -> list[dict]:
	return [
		{
			"name": row["name"],
			"provider": row.get("provider"),
			"provider_display_name": row.get("provider_display_name"),
			"model_id": row.get("model_id"),
			"display_name": row.get("display_name"),
			"zero_data_retention": bool(row.get("zero_data_retention")),
			"input_modalities": row.get("input_modalities", []),
			"output_modalities": row.get("output_modalities", []),
			"dialects": row["dialects"],
		}
		for row in rows
	]


def get_usage_report(team: str, period: str, key_hash: str | None = None) -> dict:
	"""What the team used over a period, or one key of theirs by `key_hash`: requests and cost,
	in total, per model, and per day for a chart. Grove does the sums and charged the cost."""
	usage = GroveClient.from_settings().get_usage([team], period=period, key_hash=key_hash)
	return {
		"period": period,
		"from_date": usage["from_date"],
		"to_date": usage["to_date"],
		"as_of": usage["as_of"],
		"totals": usage.get(team) or {"requests": 0, "tokens": 0, "cost": 0},
		"models": usage["model_summary"],
		"daily": get_every_day(usage),
	}


def get_every_day(usage: dict) -> list[dict]:
	"""Grove's per-day rows with the quiet days filled in: one row per day of the period and
	model, zeros where the model was not used, so a chart shows the whole period."""
	used = {(row["day"], row["model"]): row for row in usage["daily_summary"]}
	models = [row["model"] for row in usage["model_summary"]]
	days = frappe.utils.date_diff(usage["to_date"], usage["from_date"]) + 1

	return [
		used.get((day, model)) or {"day": day, "model": model, "requests": 0, "tokens": 0, "cost": 0}
		for day in (str(frappe.utils.add_days(usage["from_date"], offset)) for offset in range(days))
		for model in models
	]
