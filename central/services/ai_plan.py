from __future__ import annotations

import datetime

import frappe
from frappe import _
from frappe.utils import flt, get_first_day, getdate
from frappe.utils.translations import N_

from central.billing.catalog.plan_setup import AI_ALLOWANCE_RESOURCE_TYPE, AI_SUBSCRIPTION_CATEGORY
from central.billing.revenue.usage_ledger import utc_day_start, utc_today
from central.central.doctype.activity_event.activity_event import get_detail
from central.integrations.grove import GroveClient, GroveUnavailable
from central.services import ai
from central.services.doctype.team_service.team_service import AI_SERVICE

# A server in one of these is gone, or never ran.
ENDED_SERVER_STATUSES = ("Failed", "Terminated")


def get_plans(team: str) -> list[dict]:
	"""The AI plans on sale, smallest first: `name`, `title`, `allowance` in USD a month, the
	`rate` in the team's `currency` (None when the plan has no price in it) and whether the team's
	trust tier lists the plan (`unlocked`). A locked plan names the lowest tier that lists it
	(`unlocked_from`)."""
	from central.billing.catalog.entitlements import get_ladder
	from central.billing.catalog.services import list_service_plans
	from central.billing.doctype.billing_profile.billing_profile import get_team_currency

	listed = get_listed_plans(team)
	ladder = get_ladder()
	plans = [
		{
			"name": row["plan"],
			"title": row["title"],
			"allowance": row["allowance"],
			"rate": row["rate"],
			"currency": row["currency"],
			"unlocked": listed is None or row["plan"] in listed,
			"unlocked_from": get_lowest_tier(row["plan"], ladder),
		}
		for row in list_service_plans(get_team_currency(team))
		if row["category"] == AI_SUBSCRIPTION_CATEGORY
	]
	return sorted(plans, key=lambda plan: plan["allowance"])


def get_listed_plans(team: str) -> set[str] | None:
	"""The plans the team's trust tier lists. None for no restriction: a tier with no list, and an
	internal team, which no tier holds. A team with no tier gets no plan."""
	from central.billing.catalog.entitlements import get_team_caps
	from central.billing.catalog.server_plans import _allowlist
	from central.billing.revenue.tax import is_internal_team

	if is_internal_team(team):
		return None
	caps = get_team_caps(team)
	return _allowlist(caps.allowed_plans) if caps.tier else set()


def get_lowest_tier(plan: str, ladder: list) -> str | None:
	"""The lowest trust tier that lists `plan`. A tier with no list lists every plan."""
	from central.billing.catalog.server_plans import _allowlist

	for level in ladder:
		listed = _allowlist(level.allowed_plans)
		if listed is None or plan in listed:
			return level.tier
	return None


def get_plan_names() -> set[str]:
	"""The plans of the AI Subscription category."""
	return set(frappe.get_all("Plan", filters={"category": AI_SUBSCRIPTION_CATEGORY}, pluck="name"))


def get_allowance(plan: str) -> float:
	"""What a plan gives its team to spend a month, in USD."""
	return flt(
		frappe.db.get_value(
			"Plan Includes",
			{"parent": plan, "parenttype": "Plan", "resource_type": AI_ALLOWANCE_RESOURCE_TYPE},
			"quantity",
		)
	)


def get_held_plan(team: str, for_update: bool = False) -> frappe._dict | None:
	"""The team's open AI plan subscription, as its `name` and `plan`. None with no plan. A caller
	that goes on to change the plan reads under the Team lock, with `for_update`: a plain read is
	answered from a snapshot taken before a concurrent change committed."""
	return frappe.db.get_value(
		"Subscription",
		{"team": team, "enabled": 1, "plan": ("in", sorted(get_plan_names()))},
		["name", "plan"],
		as_dict=True,
		for_update=for_update,
	)


def has_live_paid_pilot_server(team: str) -> bool:
	"""Whether the team runs a Pilot server it pays for, which needs an AI plan. A stopped or
	paused server counts. A free trial does not: it has no subscription."""
	from central.infrastructure.doctype.vm_snapshot.vm_snapshot import is_pilot_offering

	machine = frappe.qb.DocType("Virtual Machine")
	subscription = frappe.qb.DocType("Subscription")
	offerings = (
		frappe.qb.from_(machine)
		.join(subscription)
		.on(subscription.server_id == machine.name)
		.select(machine.image_offering)
		.distinct()
		.where((machine.team == team) & machine.status.notin(ENDED_SERVER_STATUSES))
	).run(pluck=True)

	return any(is_pilot_offering(offering) for offering in offerings)


def set_plan(team: str, plan: str | None) -> None:
	"""Put the team on `plan`, or off its plan with None.

	1. A first plan and a bigger one start at once.
	2. A smaller plan is booked for the 1st of the next UTC month. Nothing about usage is checked,
	   because a month is billed on the plan held when it ends.
	3. None cancels: the plan ends on the 1st of the next UTC month. A paid Pilot server needs a
	   plan, so a team that runs one is refused.
	4. The plan the team holds clears what was booked."""
	# One change at a time for a team. A server creation takes the same lock before it asks.
	frappe.db.get_value("Team", team, "name", for_update=True)
	held = get_held_plan(team, for_update=True)

	if plan and held and plan == held.plan:
		book(team, None, None)
	elif not plan:
		book_cancel(team, held)
	elif held and get_allowance(plan) < get_allowance(held.plan):
		require_unlocked(team, plan)
		book(team, plan, get_next_month())
		record_plan_event(team, plan, get_next_month())
	else:
		start_plan(team, plan, held)


def start_plan(team: str, plan: str, held: frappe._dict | None) -> None:
	"""Start a first plan, or a bigger one, now. The catalog holds what the plan adds to the same
	payment gate as a new server, and moves a team that holds a plan onto the new one in place.
	Grove is told last, so a refusal there leaves no subscription here. A first plan starts the
	hand-over of the keys of the team's converted trials, which waited for it."""
	from central.billing.catalog.subscriptions import provision_service_subscription
	from central.services.doctype.ai_trial_key.ai_trial_key import AITrialKey

	require_unlocked(team, plan)
	if not held:
		ai.enable(team)
	provision_service_subscription(team, plan, changed_by=frappe.session.user)
	book(team, None, None)
	GroveClient.from_settings().set_allowance(team, get_allowance(plan))

	if not held:
		AITrialKey.queue_waiting_handovers(team)
	record_plan_event(team, plan)


def require_unlocked(team: str, plan: str) -> None:
	"""Refuse a plan that is not on sale in the team's currency, or that its trust tier does not
	list, whatever the page sent."""
	row = next((row for row in get_plans(team) if row["name"] == plan), None)
	if not row or row["rate"] is None:
		frappe.throw(_("This AI plan is not available. Choose a plan from the list."))
	if not row["unlocked"]:
		frappe.throw(
			_("Your trust tier does not include the {0} plan yet. Choose a smaller plan.").format(
				row["title"]
			)
		)


def book_cancel(team: str, held: frappe._dict | None) -> None:
	if not held:
		frappe.throw(_("This team has no AI plan."))
	if has_live_paid_pilot_server(team):
		frappe.throw(
			_(
				"A server needs an AI plan, so the plan cannot be cancelled while you have one. "
				"Choose a smaller plan, or terminate your servers first."
			)
		)

	book(team, None, get_next_month())
	record_plan_event(team, None, get_next_month())


def book(team: str, plan: str | None, on: datetime.date | None) -> None:
	"""Keep what the team asked for a later month on its AI service: a lower `plan` from `on`, or
	no plan from `on`. Both None clears it. A team has one booking."""
	service = ai.get_ai_service(team)
	if service:
		frappe.db.set_value("Team Service", service, {"booked_plan": plan, "booked_from": on})


def drop_booked_cancel(team: str) -> None:
	"""A new paid Pilot server needs the plan the team had cancelled. A booked lower plan stays."""
	frappe.db.set_value(
		"Team Service",
		{"team": team, "add_on_service": AI_SERVICE, "booked_plan": ("is", "not set")},
		"booked_from",
		None,
	)


def get_next_month() -> datetime.date:
	"""The 1st of the next UTC month: the gateways count a plan by the UTC month."""
	return getdate(get_first_day(utc_today(), d_months=1))


def record_plan_event(team: str, plan: str | None, on: datetime.date | None = None) -> None:
	"""Record a plan the team moved to, or with None its cancel, and the day it starts when later."""
	details = [get_detail(N_("Starts on"), new=str(on))] if on else None
	if plan:
		ai.record_event(team, "ai.plan_changed", frappe.db.get_value("Plan", plan, "title"), details)
	else:
		ai.record_event(team, "ai.plan_cancelled", details=details)


def apply_booked_plans() -> None:
	"""Hourly job: start each lower plan, and end each plan, that was booked for a UTC day that has
	come. A team that fails, with Grove down for example, keeps its booking for the next hour."""
	due = frappe.get_all(
		"Team Service",
		filters=[
			["add_on_service", "=", AI_SERVICE],
			# A comparison alone also matches an empty date.
			["booked_from", "is", "set"],
			["booked_from", "<=", utc_today()],
		],
		pluck="team",
	)
	for team in due:
		try:
			apply_booked_plan(team)
			frappe.db.commit()
		except Exception:
			frappe.db.rollback()
			frappe.log_error(title=f"AI plan change failed for {team}")


def apply_booked_plan(team: str) -> None:
	"""Apply the team's booking once its day has come. A lower plan is not checked against the
	trust tier again: it was unlocked when the team asked. A cancel is dropped while the team runs
	a paid Pilot server."""
	from central.billing.catalog.subscriptions import change_plan

	frappe.db.get_value("Team", team, "name", for_update=True)
	booked = frappe.db.get_value(
		"Team Service",
		{"team": team, "add_on_service": AI_SERVICE},
		["booked_plan", "booked_from"],
		as_dict=True,
		for_update=True,
	)
	if not booked.booked_from or getdate(booked.booked_from) > utc_today():
		return

	held = get_held_plan(team, for_update=True)
	if booked.booked_plan and held:
		change_plan(held.name, booked.booked_plan)
		book(team, None, None)
		GroveClient.from_settings().set_allowance(team, get_allowance(booked.booked_plan))
	elif booked.booked_plan or has_live_paid_pilot_server(team):
		book(team, None, None)
	else:
		# The start of the booked day, so a job that runs hours late does not move the plan's end.
		end_plan(team, effective_at=utc_day_start(booked.booked_from))


def end_plan(team: str, effective_at: datetime.datetime | None = None) -> None:
	"""End the team's AI plan, at `effective_at` or now: its subscription closes, Grove holds no
	allowance, and every live Subscription key of the team is revoked, or it would work again on
	the team's next plan. API keys stay. Safe to repeat."""
	from central.billing.catalog.subscriptions import cancel_subscription, latest_segment_by_subscription

	if held := get_held_plan(team, for_update=True):
		# Never before the plan's last change: the ledger would read that change as still open,
		# and the month would bill a plan that ended.
		last_change = latest_segment_by_subscription([held.name])[held.name].effective_at
		ends_at = max(effective_at, last_change) if effective_at else None
		cancel_subscription(held.name, effective_at=ends_at)
		frappe.get_doc("Subscription", held.name).disable()
	book(team, None, None)

	client = GroveClient.from_settings()
	client.set_allowance(team, 0)
	live = [
		row["name"] for row in client.get_figures(team)["subscription"]["keys"] if row["status"] == "active"
	]
	if live:
		client.revoke_keys(team, live)


def undo_first_plan(team: str, server: str) -> None:
	"""Queued when the creation of `server` carried the team's first plan and failed: the team
	asked for a server, not for a plan alone, so the plan ends now and is not billed. The plan
	stays when it is in use: the team runs a paid Pilot server, or holds a Subscription key that is
	not this server's. With Grove down, the end is booked for today and the hourly job tries again."""
	frappe.db.get_value("Team", team, "name", for_update=True)
	if not get_held_plan(team, for_update=True) or has_live_paid_pilot_server(team):
		return

	frappe.db.savepoint("undo_first_plan")
	try:
		keys = GroveClient.from_settings().get_figures(team)["subscription"]["keys"]
		if any(row["status"] == "active" and row.get("server") != server for row in keys):
			return
		end_plan(team)
	except GroveUnavailable:
		frappe.db.rollback(save_point="undo_first_plan")
		book(team, None, utc_today())


def get_overview(team: str) -> dict:
	"""The team's AI plan for its page: the `plan` it holds (None for none), what is booked for a
	later month (`booked_from`, with `booked_plan`, None for a cancel), the `plans` it can pick,
	`has_server` (a paid Pilot server needs the plan, so no cancel) and what its Subscription keys
	used this week and this month (`usage`, off Grove's records; None with no plan, and while
	Grove is down, which `unavailable` says). It never fails on Grove: the route that changes the
	plan answers with it, after Grove took the change."""
	held = get_held_plan(team)
	booked = frappe._dict()
	if service := ai.get_ai_service(team):
		booked = frappe.db.get_value("Team Service", service, ["booked_plan", "booked_from"], as_dict=True)

	usage, is_unavailable = None, False
	if held:
		try:
			usage = GroveClient.from_settings().get_figures(team)["subscription"]
			usage = {field: value for field, value in usage.items() if field != "keys"}
		except GroveUnavailable:
			is_unavailable = True
	return {
		"unavailable": is_unavailable,
		"plan": held.plan if held else None,
		"booked_plan": booked.booked_plan,
		"booked_from": str(booked.booked_from) if booked.booked_from else None,
		"plans": get_plans(team),
		"has_server": has_live_paid_pilot_server(team),
		"usage": usage,
	}


def create_key(team: str, label: str, server: str | None = None, expiry: str | None = None) -> dict:
	"""Mint a Subscription key by hand for a team that holds a plan. It draws on the plan in
	Grove's default geography and has no cap.

	1. With no `server` it can take an `expiry`.
	2. With a `server` it never expires. Grove keeps the server, so that terminating it revokes
	   the key, and Central writes the key into the sites it knows on the server. `written` is
	   false when a site did not take it: the secret is on the screen once, for a paste."""
	if not get_held_plan(team):
		frappe.throw(_("Choose an AI plan before you create a key."))
	if server and expiry:
		frappe.throw(_("A key for a server does not expire. Remove the expiry, or the server."))
	if server and not frappe.db.exists(
		"Virtual Machine", {"name": server, "team": team, "status": ("not in", ENDED_SERVER_STATUSES)}
	):
		frappe.throw(_("This server isn't in this team. Refresh the page and try again."))

	key = GroveClient.from_settings().provision_key(
		team, label, expiry=expiry, profile="Subscription", server=server
	)
	if server:
		key["written"] = write_to_sites(server, key)

	details = [get_detail(N_("Server"), new=server)] if server else None
	ai.record_event(team, "ai.key_created", label, details)
	return key


def mint_server_key(action) -> dict | None:
	"""The site config of a Subscription key for a paid Pilot creation whose team holds an AI
	plan. Grove keeps the server the key is for, and Central keeps nothing. None for a free trial,
	for a team with no plan, and when Grove refuses or is slow, which is logged against the
	creation: the server boots without AI. A retried creation mints again, because Central kept no
	secret. Every key of the server ends with it."""
	from central.services.doctype.ai_trial_key.ai_trial_key import ASSIGNMENT_MINT_TIMEOUT_SECONDS

	if action.is_free_trial or not get_held_plan(action.team):
		return None

	try:
		key = GroveClient.from_settings().provision_key(
			action.team,
			None,
			profile="Subscription",
			server=action.server_id,
			timeout=ASSIGNMENT_MINT_TIMEOUT_SECONDS,
		)
	except Exception:
		frappe.log_error(
			title="Subscription key mint failed",
			reference_doctype="Resource Action",
			reference_name=action.name,
		)
		return None
	return get_site_config(key)


def revoke_server_keys(team: str, server: str) -> None:
	"""Queued when a server is terminated or its creation fails: Grove revokes the Subscription
	keys it holds for the server. A team with no plan has no live key: the end of its plan revoked
	them all."""
	if get_held_plan(team):
		# ponytail: one try, and a failure is this job's error. The key then lives until the
		# plan ends. Add a retry if Grove outages leave keys of dead servers behind.
		GroveClient.from_settings().revoke_keys(team, server=server)


def write_to_sites(server: str, key: dict) -> bool:
	"""Write a key into the config of each site Central knows on the server, where it replaces
	the key the server booted with. A sleeping server wakes. False when a site did not take the
	key, or the server has no site that Central knows: the team pastes it."""
	from central.integrations.pilot import update_site_configuration

	sites = frappe.get_all("Site", {"server": server, "trial_state": ("!=", "Deleted")}, pluck="name")
	is_written = bool(sites)
	for site in sites:
		try:
			names = frappe.get_doc("Site", site).get_pilot_site_names()
			update_site_configuration(server, names, get_site_config(key))
		except Exception:
			frappe.log_error(title=f"AI key write failed on server {server}")
			is_written = False
	return is_written


def get_site_config(key: dict) -> dict:
	"""The site config entry a site's apps read a Grove key from, as a trial key writes it."""
	return {"ai_keys": [{"gateway_url": key["gateway_url"], "api_key": key["api_key"]}]}
