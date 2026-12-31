# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Server plans available under a Team billing policy and spending limit."""

import frappe

from central.billing.catalog.composition import (
	COMPUTE,
	MEMORY,
	composition_quantities,
	parse_vcpu_steps,
)
from central.billing.catalog.entitlements import get_team_caps
from central.billing.catalog.pricing import resolve_component_rate, resolve_rate
from central.billing.catalog.rate_card import COMPONENT_UNITS
from central.billing.catalog.trials import trial_plan_names
from central.billing.doctype.billing_profile.billing_profile import get_team_currency
from central.billing.revenue.tax import is_internal_team
from central.utils.units import MIB_PER_GIB


def _allowlist(value) -> set[str] | None:
	"""A tier allow-list (JSON field) as a set of names, or None for 'no restriction'.

	An empty/unset list is *not* an empty allow-list — it means the tier places no
	restriction on this axis, so every candidate qualifies."""
	if not value:
		return None
	items = frappe.parse_json(value) if isinstance(value, str) else value
	names = {str(x).strip() for x in (items or []) if str(x).strip()}
	return names or None


# Canonical order for the grouped menu (the VM Plans optimisation profiles, the
# Plan Sub-Category masters under that category). An unset sub-category is folded
# into "General" so unclassified plans still get a real label.
_SUB_CATEGORY_ORDER = ["General", "CPU Optimised", "Memory Optimised", "Storage Optimised", "Custom"]


def get_server_plans(
	team: str,
	cluster: str | None = None,
	exclude_subscription: str | None = None,
	for_resize: int | str | None = None,
	server: str | None = None,
	include_trial_plans: bool = False,
	offering: str | None = None,
	include_console_only_plans: bool = True,
) -> dict:
	"""Return priced server plans and custom profiles authorized for this Team.

	Exclude the named subscription from existing spend when comparing resize options.
	`server` names a trial server that has no subscription yet, so its plan floor applies.
	Plans marked Available on Trial are left out unless `include_trial_plans` asks for a
	free trial site's plans. Plans marked Console Only are left out of the menus that Pilot and
	a free trial site show. `offering` names the image offering a new server boots from. Its
	plan category and minimum memory narrow the menu. A menu for an existing server uses that
	server's offering. Atlas performs placement at creation; this catalog does not promise
	regional capacity.

	`locked_plans` is for display only. Create and resize check against `plans`.
	"""
	if not server and exclude_subscription:
		server = frappe.db.get_value(
			"Subscription", {"name": exclude_subscription, "team": team}, "server_id"
		)
	image_offering = _get_image_offering(offering, server)
	minimum_memory_gib = image_offering.minimum_memory_mib / MIB_PER_GIB if image_offering else 0

	currency = get_team_currency(team)
	caps = get_team_caps(team)
	spend_cap = frappe.utils.flt(caps.max_spend)
	current_spend = _current_run_rate(team, exclude=exclude_subscription)
	available = max(0.0, frappe.utils.flt(spend_cap - current_spend))
	cluster = (cluster or "").strip() or None

	allowed_plans = _allowlist(caps.allowed_plans)
	allowed_clusters = _allowlist(caps.allowed_clusters)

	# Staging trials: narrow the menu to the plans flagged Available on Trial (none
	# flagged = no extra narrowing) and offer no design-your-own — a trial can't
	# provision a composed server without a full billing profile. Resize is the
	# way off that plan, so it sees the same catalog as a paying team.
	is_staging_trial = bool(frappe.db.get_value("Team", team, "is_staging_trial"))
	is_capped = not is_internal_team(team)
	resizing = bool(frappe.utils.cint(for_resize))
	is_trial_menu = is_staging_trial and not resizing
	allowed_plans, hidden_plans = _scope_trial_plans(allowed_plans, is_trial_menu, include_trial_plans)
	if not include_console_only_plans:
		hidden_plans = hidden_plans | set(frappe.get_all("Plan", filters={"console_only": 1}, pluck="name"))

	header = {
		"team": team,
		"cluster": cluster,
		"currency": currency,
		"tier": caps.tier,
		"max_spend": spend_cap,
		"current_spend": current_spend,
		"available": available,
		"spend_limit_enforced": is_capped,
		"included_transfer_gb": frappe.db.get_single_value("Central Settings", "included_transfer_gb"),
		"capacity": {"gated": False, "available": True, "unmeasured": True, "largest_vm": None},
	}
	# A "design your own" config needs the same three things the slider does: the
	# per-resource rate card, the profile bounds, and the headroom ceiling (#83).
	empty = {**header, "plans": {}, "locked_plans": [], "rate_card": {}, "profiles": []}

	# The tier forbids this cluster outright — nothing is provisionable here, and the
	# rate card / profiles come back empty too (no composed configs offered either).
	if cluster and allowed_clusters is not None and cluster not in allowed_clusters:
		return empty

	# Only families that provision a server belong in the create-server menu — AI
	# Tokens, storage subscriptions, etc. are billable but not provisioned here. The
	# family declares this via Plan Category.provision_target (ADR 0007); no server
	# category means nothing is provisionable.
	category_filters = {"provision_target": "Server"}
	if image_offering and image_offering.plan_category:
		category_filters["name"] = image_offering.plan_category
	server_categories = frappe.get_all("Plan Category", filters=category_filters, pluck="name", limit=0)
	if not server_categories:
		return empty

	rate_card = {} if is_trial_menu else _rate_card(currency, cluster)
	profiles = [] if is_trial_menu else _profiles(server_categories, minimum_memory_gib)

	# The whole active catalog (in server families) is wanted on purpose —
	# currency/cluster/headroom filtering happens in Python below — so opt out of
	# pagination explicitly.
	candidates = frappe.get_all(
		"Plan",
		filters={"is_active": 1, "category": ["in", server_categories]},
		fields=["name", "title", "sub_category", "billing_cycle"],
		order_by="title asc",
		limit=0,
	)
	if allowed_plans is not None:
		candidates = [p for p in candidates if p.name in allowed_plans]
	candidates = [p for p in candidates if p.name not in hidden_plans]

	# Bulk-load rates + composition for the whole candidate set up front, so the loop
	# below is in-memory work — no per-plan query (was an N+1: a rates query and a
	# get_doc per plan).
	names = [p.name for p in candidates]
	rates_by_plan = _rates_by_plan(names)
	includes_by_plan = _includes_by_plan(names)

	floor = _get_plan_floor(server, minimum_memory_gib)

	plans, locked_plans = [], []
	for p in candidates:
		rate = resolve_rate(rates_by_plan.get(p.name, []), currency, cluster)
		if rate is None:
			continue  # not priced for this currency/cluster → not available here
		if _is_below(includes_by_plan.get(p.name, []), floor):
			continue  # smaller than the image runs on, or than the plan a product trial started on
		# Every team but an internal one is held to its trust-tier headroom, trials included.
		is_locked = is_capped and frappe.utils.flt(rate) > available
		row = _plan_row(p, currency, cluster, rate, includes_by_plan.get(p.name, []))
		(locked_plans if is_locked else plans).append(row)

	# Cheapest first; the title-ordered iteration above is a stable tiebreaker.
	for rows in (plans, locked_plans):
		rows.sort(key=lambda p: frappe.utils.flt(p["rate"]))
	return {
		**header,
		"plans": _group_by_sub_category(plans),
		"locked_plans": locked_plans,
		"rate_card": rate_card,
		"profiles": profiles,
	}


def _scope_trial_plans(
	allowed_plans: set[str] | None, is_trial_menu: bool, include_trial_plans: bool
) -> tuple[set[str] | None, set[str]]:
	"""The allowed and hidden plans once trial plans are applied. A staging trial's menu offers
	only the trial plans. Every other menu hides them, because a trial plan is never sold: only
	a free trial site starts on it."""
	trial_plans = trial_plan_names()
	if is_trial_menu:
		if trial_plans is None:
			return allowed_plans, set()
		return (trial_plans if allowed_plans is None else allowed_plans & trial_plans), set()

	return allowed_plans, set() if include_trial_plans else (trial_plans or set())


def _rate_card(currency: str, cluster: str | None) -> dict:
	"""The composed-config component rate card for the team's currency + region (#79):
	`{resource_type: {rate, unit}}`. Resolved regional-over-global. A currency missing
	*any* component yields an empty card — composed configs aren't offered (not zeros)."""
	card = {}
	for resource_type, unit in COMPONENT_UNITS.items():
		rate = resolve_component_rate(resource_type, currency, cluster)
		if rate is None:
			return {}
		card[resource_type] = {"rate": frappe.utils.flt(rate), "unit": unit}
	return card


def _profiles(server_categories: list[str], minimum_memory_gib: float = 0) -> list[dict]:
	"""The optimisation profiles (#81) the slider bounds itself with: ratio, the
	allowed vCPU steps, and the storage ladder (the disk rungs within [min, max]),
	per active compute Plan Sub-Category. A vCPU step whose memory is below
	`minimum_memory_gib` is left out."""
	from central.billing.catalog.composition import disk_steps_for

	rows = frappe.get_all(
		"Plan Sub-Category",
		filters={"category": ["in", server_categories], "is_active": 1, "ram_ratio": [">", 0]},
		fields=["name", "ram_ratio", "vcpu_steps", "disk_min", "disk_max"],
		order_by="name asc",
		limit=0,
	)
	profiles = [
		{
			"sub_category": r.name,
			"ram_ratio": r.ram_ratio,
			"vcpu_steps": [
				vcpus for vcpus in parse_vcpu_steps(r.vcpu_steps) if vcpus * r.ram_ratio >= minimum_memory_gib
			],
			"disk_steps": disk_steps_for(r.disk_min, r.disk_max),
			"disk_min": r.disk_min,
			"disk_max": r.disk_max,
		}
		for r in rows
	]
	return [profile for profile in profiles if profile["vcpu_steps"]]


def _rates_by_plan(names: list[str]) -> dict[str, list]:
	"""Every Plan's `Catalog Rate` rows in one query, grouped by plan name."""
	if not names:
		return {}
	grouped: dict[str, list] = {}
	for r in frappe.get_all(
		"Catalog Rate",
		filters={"priced_doctype": "Plan", "priced_for": ["in", names]},
		fields=["priced_for", "cluster", "currency", "rate"],
		limit=0,  # all rates for the candidate set (get_all is unbounded, but be explicit)
	):
		grouped.setdefault(r.priced_for, []).append(r)
	return grouped


def _includes_by_plan(names: list[str]) -> dict[str, list]:
	"""Every Plan's `Plan Includes` rows in one query, grouped by parent (in `idx` order)."""
	if not names:
		return {}
	grouped: dict[str, list] = {}
	for r in frappe.get_all(
		"Plan Includes",
		filters={"parenttype": "Plan", "parent": ["in", names]},
		fields=["parent", "resource_type", "quantity", "unit"],
		order_by="idx asc",
		limit=0,  # every composition row for the candidate set, not a 20-row page
	):
		grouped.setdefault(r.parent, []).append(r)
	return grouped


def _group_by_sub_category(rows: list[dict]) -> dict[str, list]:
	"""Group plan rows by sub-category into a `{sub_category: [rows]}` map. Keys are
	emitted in canonical order (then any unknown sub-categories, alphabetically); `rows`
	keeps the caller's order within each group (so cheapest-first survives)."""
	grouped: dict[str, list] = {}
	for row in rows:
		grouped.setdefault(row["sub_category"], []).append(row)
	known = [c for c in _SUB_CATEGORY_ORDER if c in grouped]
	extra = sorted(c for c in grouped if c not in _SUB_CATEGORY_ORDER)
	return {c: grouped[c] for c in [*known, *extra]}


def _current_run_rate(team: str, exclude: str | None = None) -> float:
	"""The part of the team's monthly run rate that uses its spending limit, off the
	Subscription Change ledger (ADR 0010, ADR 0031). `exclude` drops one subscription:
	resize uses it to free the server's own spend."""
	from central.billing.catalog.subscriptions import spending_limit_run_rate

	return spending_limit_run_rate(team, exclude=exclude)


def _get_image_offering(offering: str | None, server: str | None):
	"""The Image Offering that narrows the menu: the one named, or the one `server` runs."""
	if not offering and server:
		offering = frappe.db.get_value("Virtual Machine", server, "image_offering")
	return frappe.get_cached_doc("Image Offering", offering) if offering else None


def _get_plan_floor(server: str | None, minimum_memory_gib: float) -> dict:
	"""The smallest composition the menu offers: the plan a trial server started on, raised
	to the memory its image offering needs."""
	from central.signups.trial import get_trial_plan_floor

	floor = dict((get_trial_plan_floor(server) if server else None) or {})
	floor[MEMORY] = max(floor.get(MEMORY, 0.0), minimum_memory_gib)
	return floor


def _is_below(includes, floor: dict) -> bool:
	quantities = composition_quantities(includes)
	return any(quantities.get(resource, 0.0) < floor.get(resource, 0.0) for resource in (COMPUTE, MEMORY))


def _plan_row(plan, currency: str, cluster: str | None, rate, includes) -> dict:
	"""A create-server menu entry: identity, composition (specs), and resolved rate.
	`plan` is a bulk-fetched Plan row; `includes` its pre-loaded Plan Includes rows."""
	return {
		"plan": plan.name,
		"title": plan.title,
		"sub_category": plan.sub_category or "General",  # unset sub-category groups under General
		"billing_cycle": plan.billing_cycle,
		"currency": currency,
		"cluster": cluster,
		"rate": frappe.utils.flt(rate),
		"includes": [
			{"resource_type": i.resource_type, "quantity": i.quantity, "unit": i.unit} for i in includes
		],
	}
