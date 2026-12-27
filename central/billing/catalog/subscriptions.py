# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Subscription intent + the two-axis state model (issue #04).

A Central Subscription is the customer's *intent/contract*. Agentless (ADR 0006):
Central provisions via the cluster manager and writes the authoritative runtime
record (the price-lock) itself, at provision time — see `provision_subscription`.
State lives on two orthogonal axes, never one enum:

  - operational (running / stopped / terminated) — Central's record of cluster-
    manager state (read from / reported by the cluster manager)
  - account standing (current / past_due / suspended) — owned by Central, here

Central never collapses the axes: a resource can be `running` and `past_due` at
once (normal grace), so one enum would lose information. Every standing transition
writes an append-only Subscription Change.
"""

import datetime
from typing import NamedTuple

import frappe
from frappe.query_builder import Order

from central.billing.doctype.subscription_change.subscription_change import (
	CLOSING_CHANGE_TYPES,
	RATED_CHANGE_TYPES,
	SEGMENT_CHANGE_TYPES,
)

# The account-standing state machine (which moves are legal) now lives in the one
# transition authority; re-exported so callers that catch `subscriptions.InvalidTransition`
# keep working. Suspension is still staged through Past Due (grace), never a direct jump.
from central.billing.states import InvalidTransition, transition
from central.infrastructure.doctype.resource_action.resource_action import ResourceAction
from central.server_models import ActionStatus


def anchor_subscription(team: str) -> str | None:
	"""The subscription an invoice's dunning / charge-routing anchors on.

	An invoice bills a team's whole consolidated set of servers. Account standing
	and the default payment method/gateway live on the Subscription, so dunning
	and on-charge routing need one representative subscription for the invoice:
	the team's earliest-created one. This mirrors the "primary subscription" the
	Invoice used to link to directly, before invoices became team-scoped rather
	than subscription-scoped.
	"""
	return frappe.db.get_value("Subscription", {"team": team}, "name", order_by="creation asc")


# The Subscription Change type that records a move *into* a standing.
_STANDING_CHANGE_TYPE = {
	"Past Due": "Past Due",
	"Suspended": "Suspended",
	"Current": "Reactivated",
}


def _record_change(
	subscription: str,
	change_type: str,
	old_value=None,
	new_value=None,
	changed_by=None,
	locked_rate=None,
	currency=None,
	included_resources=None,
	effective_at: datetime.datetime | None = None,
):
	"""Append one immutable Subscription Change row. A change that opens a segment
	carries its locked rate and currency."""
	return frappe.get_doc(
		{
			"doctype": "Subscription Change",
			"subscription": subscription,
			"change_type": change_type,
			"old_value": old_value,
			"new_value": new_value,
			"included_resources": included_resources,
			"effective_at": effective_at or frappe.utils.now_datetime(),
			"changed_by": changed_by or frappe.session.user,
			"locked_rate": locked_rate,
			"currency": currency,
		}
	).insert(ignore_permissions=True)


def create_subscription(
	team: str,
	cluster: str,
	plan: str | None = None,
	billing_cycle: str = "Monthly",
	start_date=None,
	default_payment_method: str | None = None,
	gateway: str | None = None,
	changed_by: str | None = None,
	resource_id: str | None = None,
	pricing_mode: str = "Preset",
	includes: list | None = None,
	sub_category: str | None = None,
	opening_quote: tuple[float, str] | None = None,
):
	"""Record a subscription INTENT — what the customer asked for — linked to its
	runtime VirtualMachine. The VirtualMachine is the resource Central drives on a cluster (it carries
	the region); the Subscription is the billing contract that links to it via
	`server_id`. Billing resolves the region (and so the rate snapshot) through the
	VirtualMachine (ADR 0006, cdea38e). The actual provisioning (calling the cluster manager
	and writing the price-lock) is `provision_subscription`; this captures the
	contract + its server only, so it stays usable for fixtures and intent-only flows.

	A `Composed` subscription mints no Plan: it carries `includes` (qty per Resource
	Type) as its locked composition and `sub_category` as its optimisation profile;
	billing reads the summed config rate off its Subscription Change (ADR 0009/0010).

	The cluster must be a registered Region (VirtualMachine.region is a required Link)."""
	resource_id = resource_id or f"vm-{frappe.generate_hash(length=10)}"
	if not frappe.db.exists("Virtual Machine", resource_id):
		# Pending — not Running — so the VirtualMachine status-sync does not race us to create
		# a second Subscription for this server.
		frappe.get_doc(
			{
				"doctype": "Virtual Machine",
				"resource_id": resource_id,
				"team": team,
				"region": cluster,
				"plan": plan,
				"status": "Pending",
				**_server_shape(includes),
			}
		).insert(ignore_permissions=True)

	doc = frappe.get_doc(
		{
			"doctype": "Subscription",
			"team": team,
			"server_id": resource_id,
			"pricing_mode": pricing_mode,
			"plan": plan,
			"sub_category": sub_category,
			"includes": includes or [],
			"billing_cycle": billing_cycle,
			"account_standing": "Current",
			"start_date": start_date or frappe.utils.nowdate(),
			"default_payment_method": default_payment_method,
			"gateway": gateway,
		}
	)
	# A queued creation carries the price accepted before its remote dispatch.
	doc.flags.opening_quote = opening_quote
	doc.flags.changed_by = changed_by
	doc.insert(ignore_permissions=True)

	return doc


def create_server_subscription(action, resource_id: str):
	"""Open billing from the accepted quote and configuration on a Resource Action."""
	existing = frappe.db.get_value("Subscription", {"team": action.team, "server_id": resource_id}, "name")
	if existing:
		return frappe.get_doc("Subscription", existing)

	configuration = action.get_configuration()
	return create_subscription(
		action.team,
		action.region,
		plan=configuration.plan,
		billing_cycle=configuration.billing_cycle,
		resource_id=resource_id,
		changed_by=action.requested_by,
		pricing_mode="Preset" if configuration.plan else "Composed",
		includes=None if configuration.plan else [row.model_dump() for row in configuration.includes],
		sub_category=configuration.sub_category,
		opening_quote=(action.reserved_monthly_rate, configuration.currency),
	)


def _server_shape(includes) -> dict:
	"""Record a composed config's real shape on its VirtualMachine so the running machine
	reflects what was provisioned. Empty for a preset (the Plan carries the shape)."""
	if not includes:
		return {}
	from central.billing.catalog.composition import COMPUTE, DISK, MEMORY, composition_quantities

	qty = composition_quantities(includes)
	return {
		"vcpus": qty.get(COMPUTE, 0),
		"memory_megabytes": int(qty.get(MEMORY, 0) * 1024),
		"disk_gigabytes": int(qty.get(DISK, 0)),
	}


def provision_composed_subscription(
	team: str,
	cluster: str,
	includes: list,
	sub_category: str,
	billing_cycle: str = "Monthly",
	start_date=None,
	resource_id: str | None = None,
	default_payment_method: str | None = None,
	gateway: str | None = None,
	changed_by: str | None = None,
):
	"""Provision a design-your-own compute config (ADR 0009, #80). No Plan is minted.

	The shape is validated against its optimisation profile (#81), then Central writes
	the composition onto the Subscription and stamps the summed whole-config rate on
	the opening `Created` Subscription Change (done in the controller's after_insert).
	Grandfathering holds while the config is unchanged — a later rate-card edit does
	not re-price a running config; only a resize re-resolves (#82).
	"""
	from central.billing.catalog.composition import validate_composition
	from central.billing.catalog.pricing import resolve_config_rate

	validate_composition(sub_category, includes)
	# Re-check the config fits the team's remaining headroom (#83) — the client bounds
	# are a convenience, the server is the gate.
	currency = frappe.db.get_value("Billing Profile", team, "currency")
	# Locked, so two parallel requests cannot both spend the same headroom.
	enforce_headroom(team, resolve_config_rate(includes, currency, cluster), for_update=True)
	resource_id = resource_id or f"res-{frappe.generate_hash(length=10)}"
	sub = create_subscription(
		team,
		cluster,
		plan=None,
		billing_cycle=billing_cycle,
		start_date=start_date,
		default_payment_method=default_payment_method,
		gateway=gateway,
		changed_by=changed_by,
		resource_id=resource_id,
		pricing_mode="Composed",
		includes=includes,
		sub_category=sub_category,
	)
	opening = frappe.db.get_value(
		"Subscription Change",
		{"subscription": sub.name, "change_type": "Created"},
		["locked_rate", "currency"],
		as_dict=True,
	)
	return {
		"subscription": sub.name,
		"resource_id": resource_id,
		"locked_rate": opening.locked_rate if opening else None,
		"currency": opening.currency if opening else None,
	}


def provision_subscription(
	team: str,
	cluster: str,
	plan: str,
	billing_cycle: str = "Monthly",
	start_date=None,
	resource_id: str | None = None,
	default_payment_method: str | None = None,
	gateway: str | None = None,
	changed_by: str | None = None,
):
	"""Provision a subscription the agentless way (ADR 0006): record the intent, which
	— as the *same* component — opens the authoritative billing segment.

	Central calls the cluster manager to create the resource (here the seam mints a
	`resource_id`; a real impl uses the id the cluster manager returns). Creating the
	Subscription opens its `Created` Subscription Change at the catalog rate for the
	team's currency + cluster — that segment IS the price-lock (ADR 0010), so the rate
	shown is the rate locked, with no separate ledger to keep in sync. Returns the
	subscription + the locked handles."""
	resource_id = resource_id or f"res-{frappe.generate_hash(length=10)}"
	sub = create_subscription(
		team,
		cluster,
		plan,
		billing_cycle=billing_cycle,
		start_date=start_date,
		default_payment_method=default_payment_method,
		gateway=gateway,
		changed_by=changed_by,
		resource_id=resource_id,
	)

	opening = frappe.db.get_value(
		"Subscription Change",
		{"subscription": sub.name, "change_type": "Created"},
		["locked_rate", "currency"],
		as_dict=True,
	)
	return {
		"subscription": sub.name,
		"resource_id": resource_id,
		"shown_rate": opening.locked_rate if opening else None,
		"currency": opening.currency if opening else None,
	}


def provision_service_subscription(
	team: str,
	plan: str,
	cluster: str | None = None,
	billing_cycle: str = "Monthly",
	start_date=None,
	default_payment_method: str | None = None,
	gateway: str | None = None,
	changed_by: str | None = None,
	allow_unlisted_plan: bool = False,
):
	"""Subscribe a team to a team-level metered service (ADR 0013/0015).

	Unlike a VM subscription, this mints no VirtualMachine and calls no cluster manager: it
	synthesizes a virtual subject per `(team, plan, cluster)`, records the intent, and
	opens the authoritative billing segment (the `Created` Subscription Change — the
	price-lock itself, ADR 0010) inline. A service subject is always alive while
	subscribed; there is no stop/start.

	The subject is keyed per (team, service *family*, cluster), not per plan, so
	upgrading to a different plan in the same family re-locks the SAME subject (a
	`Plan Changed` segment) and keeps its usage history continuous — never forking into a
	parallel subject. Re-subscribing the identical plan is idempotent. Returns the
	subscription + the synthesized subject + the locked handles.

	A team that already runs a plan keeps it (grandfathering). Moving onto a plan, or
	starting one, needs a plan the catalog lists today, unless an operator route passes
	`allow_unlisted_plan`. Added spend always needs a way to pay, whoever asks."""
	category = _assert_service_plan(plan)

	subject = _service_subject_id(team, category, cluster)
	existing = frappe.db.get_value(
		"Subscription", {"service_subject": subject, "enabled": 1}, ["name", "plan"], as_dict=True
	)
	if existing and existing.plan == plan:
		return _service_subscription_result(existing.name, subject, reused=True)

	rate = _require_sellable_service_plan(team, plan, cluster, allow_unlisted_plan)
	current = existing.name if existing else None
	_require_a_way_to_pay_for_more(team, current, rate)
	_enforce_service_headroom(team, plan, category, rate, current)
	if existing:
		# Same family, different plan → an upgrade/downgrade: re-lock in place.
		change_plan(existing.name, plan, changed_by=changed_by)
		return _service_subscription_result(existing.name, subject, upgraded=True)

	doc = frappe.get_doc(
		{
			"doctype": "Subscription",
			"team": team,
			"service_subject": subject,
			"cluster": cluster,
			"pricing_mode": "Preset",
			"plan": plan,
			"billing_cycle": billing_cycle,
			"account_standing": "Current",
			"enabled": 1,
			"start_date": start_date or frappe.utils.nowdate(),
			"default_payment_method": default_payment_method,
			"gateway": gateway,
		}
	)
	doc.flags.changed_by = changed_by
	doc.insert(ignore_permissions=True)
	return _service_subscription_result(doc.name, subject)


def _service_subscription_result(subscription: str, subject: str, reused=False, upgraded=False) -> dict:
	segment = latest_segment_by_subscription([subscription]).get(subscription)
	return {
		"subscription": subscription,
		"service_subject": subject,
		"reused": reused,
		"upgraded": upgraded,
		"locked_rate": frappe.utils.flt(segment.locked_rate) if segment else None,
		"currency": segment.currency if segment else None,
	}


def _assert_service_plan(plan: str) -> str:
	"""A team-level service plan is a Plan whose family is not provisioned as a
	whole Server (servers go through the VM create/resize flow, ADR 0007). Metered
	families (AI Tokens, PDF, storage) and non-Server bundles qualify. Returns its
	Plan Category (the service family)."""
	category = frappe.db.get_value("Plan", plan, "category")
	if not category:
		frappe.throw(frappe._("Unknown plan {0}.").format(plan), frappe.ValidationError)
	if frappe.db.get_value("Plan Category", category, "provision_target") == "Server":
		frappe.throw(
			frappe._(
				"Plan {0} provisions a server — subscribe it through the server flow, not as a team-level service."
			).format(plan),
			frappe.ValidationError,
		)
	return category


def _require_sellable_service_plan(team: str, plan: str, cluster: str | None, allow_unlisted: bool) -> float:
	"""Refuse a service plan that is retired or has no price for this team. Returns its rate.

	An operator may place a team on a retired plan on purpose, but never on an unpriced
	one: a segment with no rate bills nothing."""
	if not allow_unlisted and not frappe.db.get_value("Plan", plan, "is_active"):
		frappe.throw(
			frappe._("This plan is no longer offered. Choose a plan from the list."), frappe.ValidationError
		)
	currency = frappe.db.get_value("Billing Profile", team, "currency")
	rate = frappe.get_doc("Plan", plan).get_rate(currency, cluster)
	if rate is None:
		frappe.throw(
			frappe._("This plan has no price in {0} for this region. Choose another plan.").format(currency),
			frappe.ValidationError,
		)
	return frappe.utils.flt(rate)


def _enforce_service_headroom(
	team: str, plan: str, category: str, rate: float, subscription: str | None
) -> None:
	"""Hold a fixed-price service to the spending limit, as a server is. A metered service has
	only a unit price, so it adds no monthly spend that can be checked ahead."""
	if frappe.db.get_value("Plan Category", category, "billing_type") != "Fixed":
		return
	if plans_outside_spending_limit({plan}) or not get_added_rate(subscription, rate):
		return
	from central.resource_actions import reserved_rate

	enforce_headroom(team, rate, exclude=subscription, for_update=True, reserved=reserved_rate(team))


def _service_subject_id(team: str, category: str, cluster: str | None) -> str:
	"""A deterministic, collision-safe virtual subject per (team, service *family*,
	cluster). Keyed on the family — not the specific plan — so an upgrade within the
	family stays on the same subject and its usage history is continuous."""
	import hashlib

	seed = f"{team}|{category}|{cluster or ''}"
	return "svc-" + hashlib.sha1(seed.encode()).hexdigest()[:16]


def change_plan(subscription: str, new_plan: str, changed_by: str | None = None):
	"""Switch a subscription onto a curated preset (intent). The controller opens the
	new billing segment on save (the `changed`-event re-lock, ADR 0010) — this just
	mutates the contract. Switching a composed config onto a preset drops the
	composition (and so the à-la-carte pricing); picking the same preset is a no-op."""
	doc = frappe.get_doc("Subscription", subscription)
	if doc.pricing_mode != "Composed" and new_plan == doc.plan:
		return doc
	doc.pricing_mode = "Preset"
	doc.plan = new_plan
	doc.sub_category = None
	doc.set("includes", [])
	doc.flags.changed_by = changed_by
	doc.save(ignore_permissions=True)
	return doc


def begin_resize(
	subscription: str,
	*,
	plan: str | None = None,
	includes: list | None = None,
	sub_category: str | None = None,
	disk_gigabytes: int | None = None,
	changed_by: str | None = None,
) -> dict:
	"""Validate a resize and persist its durable Resource Action."""
	doc = frappe.get_doc("Subscription", subscription)
	if not _is_resizable(doc):
		return {"queued": False, "resized": False}
	# One request of a team at a time, as on create, so two cannot use the same headroom.
	frappe.db.get_value("Team", doc.team, "name", for_update=True)
	server = _locked_server(doc.server_id)
	if server and (pending := frappe.get_doc("Virtual Machine", doc.server_id).get_pending_action("resize")):
		return {"queued": True, "resized": True, **pending.customer_status()}

	is_live = _is_live_for_resize(server)
	_require_resize_target(doc, server, plan, includes, sub_category)
	target = _resize_target(doc, plan, includes, sub_category, disk_gigabytes)
	if not target.plan:
		profile = get_resize_profile(doc, target.sub_category, target.preset_plan)
		_validate_resize_shape(profile, target.includes, doc.server_id, target.preset_plan)
	quote = _plan_resize(doc, server, target.plan, target.includes, target.sub_category, target.override_rate)
	if quote is None:
		return {"queued": False, "resized": False}  # same config — nothing to do

	# No live VM to reshape → re-lock the contract inline (nothing slow to defer).
	if not is_live:
		_relock_resize(subscription, target, changed_by)
		return {"queued": False, "resized": True}

	action = _queue_resize(doc, server, target, quote, changed_by)
	return {"queued": True, "resized": True, **action.customer_status()}


def _locked_server(server_id: str | None):
	"""The server a resize reshapes, locked so two resizes cannot both pass the checks."""
	if not server_id:
		return None
	fields = [
		"region",
		"status",
		"atlas_vm_id",
		"title",
		"plan",
		"vcpus",
		"memory_megabytes",
		"disk_gigabytes",
	]
	return frappe.db.get_value("Virtual Machine", server_id, fields, as_dict=True, for_update=True)


def _is_live_for_resize(server) -> bool:
	"""Whether the resize must reshape a VM. One without a regional identity cannot be reshaped."""
	is_live = bool(server and server.status in ("Running", "Paused", "Stopped"))
	if is_live and not server.atlas_vm_id:
		frappe.throw(frappe._("This server has no verified regional identity."))
	if server and server.atlas_vm_id and not is_live:
		# The VM still runs its old size, so a new price alone would bill the wrong one.
		frappe.throw(frappe._("Resize this server when it is running, paused or stopped."))
	return is_live


def _resize_target(doc, plan, includes, sub_category, disk_gigabytes) -> frappe._dict:
	"""What the resize moves to, after the console's disk choice is applied."""
	# A plan's own disk is what a new server is created with. Resize keeps the
	# current disk, or grows it, and refuses a plan whose disk is smaller.
	original_plan = plan
	plan, includes, sub_category = _resize_disk_choice(plan, includes, sub_category, disk_gigabytes)
	# A preset grown past its own disk is now billed as a composed shape, but keeps the bundle
	# price plus the disk rate for the extra GB — never the cheaper à-la-carte total.
	preset_plan = original_plan if original_plan and plan is None else None
	override_rate = _preset_plus_disk_rate(doc, preset_plan, disk_gigabytes) if preset_plan else None
	return frappe._dict(
		plan=plan,
		includes=includes or [],
		sub_category=sub_category,
		preset_plan=preset_plan,
		override_rate=override_rate,
	)


def _relock_resize(subscription: str, target: frappe._dict, changed_by: str | None) -> None:
	if target.plan:
		resize_to_plan(subscription, target.plan, changed_by=changed_by)
		return
	resize_composed_subscription(
		subscription,
		target.includes,
		target.sub_category,
		changed_by=changed_by,
		override_rate=target.override_rate,
		preset_plan=target.preset_plan,
	)


class ResizeQuote(NamedTuple):
	"""An approved resize: the target VM shape, and the monthly rate it adds."""

	shape: dict
	added_rate: float


def _queue_resize(
	doc, server, target: frappe._dict, quote: ResizeQuote, changed_by: str | None
) -> ResourceAction:
	"""Persist the resize for the integration worker, which reshapes the VM and then re-locks billing.
	The action reserves the rate it adds, so the team cannot spend that headroom again meanwhile."""
	from central.server_models import ResizeConfiguration

	configuration = ResizeConfiguration.model_validate(
		{
			"subscription": doc.name,
			"plan": target.plan,
			"includes": target.includes,
			"sub_category": target.sub_category,
			"override_rate": float(target.override_rate) if target.override_rate is not None else None,
			"preset_plan": target.preset_plan,
			"shape": quote.shape,
			"from_plan": server.plan,
			"from_shape": get_server_shape(server),
		}
	)
	# Billing validated the target and the route already checked server:resize.
	return frappe.get_doc("Virtual Machine", doc.server_id).queue_action(
		"resize",
		requested_by=changed_by,
		request_payload=configuration.model_dump(),
		reserved_monthly_rate=quote.added_rate,
	)


def get_server_shape(server) -> dict | None:
	"""The shape the server runs now, or None while any part of it is unknown."""
	if not (server.vcpus and server.memory_megabytes and server.disk_gigabytes):
		return None
	return {
		"vcpus": float(server.vcpus),
		"memory_megabytes": int(server.memory_megabytes),
		"disk_gigabytes": int(server.disk_gigabytes),
	}


def _require_resize_target(
	doc, server, plan: str | None, includes: list | None, sub_category: str | None
) -> None:
	"""The customer names the target, so it must be one their catalog offers today, and a
	custom shape is checked row by row, and against the server's image offering, before it
	is priced."""
	if plan and plan != doc.plan:
		_require_offered_plan(doc, plan, server.region if server else doc.cluster)
	elif includes:
		from central.billing.catalog.composition import validate_shape_rows

		validate_shape_rows(includes)
		_require_offered_size(doc, includes, sub_category)


def _require_offered_size(doc, includes: list, sub_category: str | None) -> None:
	"""Refuse a custom size the server's image offering does not sell. A server keeps the
	profile it already runs, as it keeps a retired plan."""
	from central.billing.catalog.composition import MEMORY, composition_quantities

	offering = frappe.db.get_value("Virtual Machine", doc.server_id, "image_offering")
	if not offering:
		return

	document = frappe.get_cached_doc("Image Offering", offering)
	memory_gib = frappe.utils.flt(composition_quantities(includes).get(MEMORY, 0))
	profile = sub_category or doc.sub_category
	document.validate_custom_size(profile, memory_gib, is_current=profile == doc.sub_category)


def _require_offered_plan(doc, plan: str, region: str | None) -> None:
	"""Refuse a resize target the team's own catalog does not list for this region.

	The catalog is what create offers: active server plans, priced in the team's
	currency, allowed by its tier and within its headroom. A team keeps a retired plan it
	already runs, but cannot move onto one."""
	from central.billing.catalog.server_plans import get_server_plans

	catalog = get_server_plans(doc.team, cluster=region, exclude_subscription=doc.name, for_resize=1)
	offered = {row["plan"] for rows in catalog["plans"].values() for row in rows}
	if plan not in offered:
		frappe.throw(
			frappe._(
				"This plan is not available for this server. Choose a plan from the list, or contact support to review your spending limit."
			)
		)


def apply_resize_billing(action) -> None:
	"""Re-lock billing after the integration worker confirmed the target shape. The server runs
	that shape already, so the spending limit checked on request is not checked again. A converted
	trial's move has no subscription to re-lock: the server opens one on the paid plan it now runs."""
	configuration = action.get_resize_configuration()
	if not configuration.subscription:
		frappe.get_doc("Virtual Machine", action.server).ensure_subscription_enabled()
		return
	if configuration.plan:
		resize_to_plan(
			configuration.subscription,
			configuration.plan,
			changed_by=action.requested_by,
			is_approved=True,
		)
	else:
		resize_composed_subscription(
			configuration.subscription,
			[row.model_dump() for row in configuration.includes],
			configuration.sub_category,
			changed_by=action.requested_by,
			override_rate=configuration.override_rate,
			preset_plan=configuration.preset_plan,
			is_approved=True,
		)


def _plan_resize(doc, server, plan, includes, sub_category, override_rate=None) -> ResizeQuote | None:
	"""Decide a resize synchronously: return its quote, or None when it's a no-op (same
	config). Runs every check that may refuse the resize (headroom, the disk-shrink guard
	and a way to pay) before anything is queued, because the worker bills whatever the
	region accepted."""
	from central.resource_actions import reserved_rate

	currency = frappe.db.get_value("Billing Profile", doc.team, "currency")
	cluster = server.region if server else None
	if plan:
		if doc.pricing_mode == "Preset" and doc.plan == plan:
			return None
		shape = get_plan_shape(plan)
		new_rate = frappe.get_doc("Plan", plan).get_rate(currency, cluster)
	else:
		from central.billing.catalog.composition import composition_quantities
		from central.billing.catalog.pricing import resolve_config_rate

		rows = [dict(r) for r in (includes or [])]
		if doc.pricing_mode == "Composed" and composition_quantities(doc.includes) == composition_quantities(
			rows
		):
			return None
		shape = _server_shape(rows)
		new_rate = resolve_config_rate(rows, currency, cluster)
	if override_rate is not None:
		new_rate = override_rate
	added_rate = get_added_rate(doc.name, new_rate)
	reserved = reserved_rate(doc.team) if added_rate else 0.0
	enforce_headroom(doc.team, new_rate, exclude=doc.name, for_update=True, reserved=reserved)
	if server and server.status in ("Running", "Paused", "Stopped"):
		_guard_disk_shrink(doc.server_id, shape)
	if added_rate:
		_require_a_way_to_pay(doc.team, added_rate + reserved)
	return ResizeQuote(shape, added_rate)


def get_added_rate(subscription: str | None, new_rate) -> float:
	"""What a change adds to the monthly spend: all of a new subscription's rate, or the part
	over the open segment. A move down adds nothing."""
	segments = active_segments({"name": subscription}) if subscription else []
	return max(0.0, frappe.utils.flt(new_rate) - frappe.utils.flt(segments[0].locked_rate if segments else 0))


def _require_a_way_to_pay_for_more(team: str, subscription: str | None, new_rate) -> None:
	"""Added spend passes the same payment gate as a new server. A move down adds nothing, so
	a team behind on payment can still make one."""
	if added_rate := get_added_rate(subscription, new_rate):
		_require_a_way_to_pay(team, added_rate)


def _require_a_way_to_pay(team: str, added_rate: float) -> None:
	"""Hold added spend to the server-create payment gate. An internal team and a staging
	trial are not held to it, as on create."""
	from central.billing.revenue.tax import is_internal_team

	if is_internal_team(team) or frappe.db.get_value("Team", team, "is_staging_trial"):
		return
	from central.resource_actions import require_payment_method_or_credit

	require_payment_method_or_credit(team, added_rate)


def _resize_disk_choice(plan, includes, sub_category, disk_gigabytes):
	"""Apply the console's disk choice to a preset target.

	`disk_gigabytes` is omitted for an unchanged plan bundle. When it differs from
	the plan's disk, the resize becomes the plan's CPU and memory plus that disk,
	so a kept disk is neither grown nor shrunk by the plan. This is how a server
	moves to a smaller plan. `_guard_disk_shrink` still refuses a smaller disk."""
	if not plan or disk_gigabytes is None:
		return plan, includes, sub_category

	disk_gigabytes = frappe.utils.cint(disk_gigabytes)
	if disk_gigabytes == get_plan_shape(plan)["disk_gigabytes"]:
		return plan, includes, sub_category

	rows = [dict(row) for row in _plan_includes(plan) if row["resource_type"] != "Disk"]
	rows.append({"resource_type": "Disk", "quantity": disk_gigabytes, "unit": "GB"})

	profile = frappe.db.get_value("Plan", plan, "sub_category") or sub_category
	return None, rows, profile


def _plan_includes(plan: str) -> list:
	return frappe.get_all(
		"Plan Includes",
		filters={"parenttype": "Plan", "parent": plan},
		fields=["resource_type", "quantity", "unit"],
		order_by="idx asc",
	)


def _preset_plus_disk_rate(doc, plan: str, disk_gigabytes) -> float | None:
	"""A preset's bundle price plus the disk rate for the GB grown beyond the plan's own disk.
	Growing disk on a preset therefore always adds to the price, instead of dropping to the
	cheaper à-la-carte total. Returns None if the plan has no rate in the team's currency."""
	from central.billing.catalog.pricing import resolve_component_rate

	currency = frappe.db.get_value("Billing Profile", doc.team, "currency")
	cluster = frappe.db.get_value("Virtual Machine", doc.server_id, "region") if doc.server_id else None
	base = frappe.get_doc("Plan", plan).get_rate(currency, cluster)
	if base is None:
		return None
	extra = max(0, frappe.utils.cint(disk_gigabytes) - get_plan_shape(plan)["disk_gigabytes"])
	if not extra:
		return base
	return base + extra * frappe.utils.flt(resolve_component_rate("Disk", currency, cluster) or 0)


def get_resize_profile(doc, sub_category: str | None, preset_plan: str | None) -> str | None:
	"""The optimisation profile of a composed resize target. A preset with another disk keeps
	the preset's own CPU and memory, so a plan family without profiles can still resize."""
	profile = sub_category or doc.sub_category
	if not profile and not preset_plan:
		frappe.throw(frappe._("A composed config needs an optimisation profile."))
	return profile


def resize_composed_subscription(
	subscription: str,
	includes: list,
	sub_category: str | None = None,
	changed_by: str | None = None,
	override_rate: float | None = None,
	preset_plan: str | None = None,
	is_approved: bool = False,
):
	"""Resize a composed config — or slide a preset onto a custom shape — as the
	`changed`-event re-lock (#82, ADR 0010).

	Closes the open segment and opens a new one whose `locked_rate` is the config
	total **re-resolved at the current rate card**; grandfathering protects only the
	*unchanged* config. The new shape is validated against its profile (#81) and the
	team's remaining headroom before anything is written. A no-op on an identical
	composition (matching #54), and records nothing on a never-provisioned or
	terminated config. `preset_plan` names the preset whose CPU and memory the shape
	keeps with a larger disk. `is_approved` bills a shape that the server already runs, so the
	headroom is not checked again.
	"""
	doc = frappe.get_doc("Subscription", subscription)
	if not _is_resizable(doc):
		return None

	profile = get_resize_profile(doc, sub_category, preset_plan)

	rows = [dict(r) for r in includes]
	from central.billing.catalog.composition import composition_quantities, validate_shape_rows
	from central.billing.catalog.pricing import resolve_config_rate

	# A preset's rows come from its own Plan; any other shape came from the customer.
	if not preset_plan:
		validate_shape_rows(rows)
	_validate_resize_shape(profile, rows, doc.server_id, preset_plan)

	currency = frappe.db.get_value("Billing Profile", doc.team, "currency")
	region = frappe.db.get_value("Virtual Machine", doc.server_id, "region") if doc.server_id else None
	# A preset grown past its own disk keeps the bundle price plus the extra disk; a genuine
	# composed shape is priced à la carte. The headroom check uses whichever will be billed.
	new_rate = override_rate if override_rate is not None else resolve_config_rate(rows, currency, region)
	_check_resize_rate(doc, new_rate, is_approved)

	# Resizing to the identical composition already running is a no-op (no event).
	if doc.pricing_mode == "Composed" and composition_quantities(doc.includes) == composition_quantities(
		rows
	):
		return doc

	doc.pricing_mode = "Composed"
	doc.plan = None
	doc.sub_category = profile
	doc.set("includes", rows)
	doc.flags.changed_by = changed_by
	# Lock the new segment at the bundle-plus-disk price rather than the à-la-carte total.
	if override_rate is not None:
		doc.flags.locked_rate_override = (override_rate, currency)
	doc.save(ignore_permissions=True)  # controller appends the Plan Changed re-lock
	return doc


def resize_to_plan(
	subscription: str,
	new_plan: str,
	changed_by: str | None = None,
	is_approved: bool = False,
):
	"""Re-lock a server subscription on a preset. `is_approved` bills a plan that the server
	already runs, so the headroom is not checked again."""
	doc = frappe.get_doc("Subscription", subscription)
	if not _is_resizable(doc):
		return None
	if doc.pricing_mode == "Preset" and doc.plan == new_plan:
		return doc
	server = (
		frappe.db.get_value("Virtual Machine", doc.server_id, ["region"], as_dict=True)
		if doc.server_id
		else None
	)
	# Refuse a resize that would push the team past its trust-tier headroom — the same
	# gate resize_composed_subscription applies, so a preset target can't slip past the
	# spend cap.
	currency = frappe.db.get_value("Billing Profile", doc.team, "currency")
	new_rate = frappe.get_doc("Plan", new_plan).get_rate(currency, server.region if server else None)
	_check_resize_rate(doc, new_rate, is_approved)
	return change_plan(subscription, new_plan, changed_by=changed_by)


def _check_resize_rate(doc, new_rate, is_approved: bool) -> None:
	"""A refusal after the region applied the shape would leave the server on its old price, so
	only a missing price stops an approved resize."""
	if is_approved:
		_require_price(new_rate)
	else:
		enforce_headroom(doc.team, new_rate, exclude=doc.name)


def get_plan_shape(plan: str) -> dict:
	"""A preset Plan's bundled size as the _server_shape dict (vcpus/memory/disk)."""
	includes = frappe.get_all(
		"Plan Includes",
		filters={"parenttype": "Plan", "parent": plan},
		fields=["resource_type", "quantity"],
	)
	return _server_shape(includes)


def _validate_resize_shape(
	profile: str | None, rows: list, server_id: str | None, preset_plan: str | None = None
) -> None:
	"""Validate a resize shape. A disk the server already has may sit below the
	profile minimum. CPU and memory the server runs now, or that `preset_plan` sells,
	need only the disk checks, even when that shape is not what a new config would
	be allowed to design."""
	from central.billing.catalog.composition import DISK, composition_quantities, validate_composition

	if not server_id:
		validate_composition(profile, rows)
		return
	current = (
		frappe.db.get_value(
			"Virtual Machine", server_id, ["vcpus", "memory_megabytes", "disk_gigabytes"], as_dict=True
		)
		or frappe._dict()
	)
	quantities = composition_quantities(rows)
	new_disk = frappe.utils.flt(quantities.get(DISK, 0))
	if preset_plan or _is_same_compute(quantities, current):
		_validate_resize_disk(profile, server_id, new_disk)
		return
	if new_disk == frappe.utils.cint(current.disk_gigabytes):
		rows = _kept_disk_at_profile_minimum(profile, rows)
	validate_composition(profile, rows)


def _is_same_compute(quantities: dict, current) -> bool:
	"""Whether a resize keeps the CPU and memory the server runs now."""
	from central.billing.catalog.composition import COMPUTE, MEMORY

	same_vcpus = frappe.utils.flt(quantities.get(COMPUTE, 0)) == frappe.utils.flt(current.vcpus)
	memory_gigabytes = frappe.utils.flt(current.memory_megabytes) / 1024
	return same_vcpus and frappe.utils.flt(quantities.get(MEMORY, 0)) == memory_gigabytes


def _validate_resize_disk(profile: str | None, server_id: str, new_disk: float) -> None:
	"""The disk checks alone: no shrink, and no more than the profile maximum."""
	_guard_disk_shrink(server_id, {"disk_gigabytes": int(new_disk)})
	if not profile:
		return
	disk_max = frappe.utils.flt(frappe.db.get_value("Plan Sub-Category", profile, "disk_max"))
	if disk_max and new_disk > disk_max:
		frappe.throw(
			frappe._("Disk {0} GB exceeds the {1} maximum of {2} GB.").format(
				frappe.utils.flt(new_disk), profile, disk_max
			)
		)


def _kept_disk_at_profile_minimum(profile: str, rows: list) -> list:
	"""A kept disk below the profile minimum is checked as the minimum, so the server keeps it."""
	from central.billing.catalog.composition import DISK, composition_quantities

	disk_min = frappe.utils.flt(frappe.db.get_value("Plan Sub-Category", profile, "disk_min"))
	if not disk_min or composition_quantities(rows).get(DISK, 0) >= disk_min:
		return rows
	return [{**row, "quantity": disk_min} if row.get("resource_type") == DISK else dict(row) for row in rows]


def _guard_disk_shrink(server_id: str, shape: dict) -> None:
	"""Refuse a resize that would shrink the disk — Atlas can only grow a rootfs. Cheap
	and VM-free, so `begin_resize` runs it synchronously to surface the error to the user
	before the slow reshape is ever queued."""
	if not shape:
		return
	current_disk = frappe.utils.cint(frappe.db.get_value("Virtual Machine", server_id, "disk_gigabytes"))
	if shape["disk_gigabytes"] < current_disk:
		frappe.throw(
			frappe._(
				"Disk can't shrink: this server has a {0} GB disk — choose a size with at least that much storage."
			).format(current_disk)
		)


def _is_resizable(doc) -> bool:
	"""A config can be resized only while it is provisioned and live — not before its
	opening segment, after a cancellation, or once the machine is terminated."""
	latest = frappe.get_all(
		"Subscription Change",
		filters={"subscription": doc.name, "change_type": ["in", SEGMENT_CHANGE_TYPES]},
		pluck="change_type",
		order_by="effective_at desc, creation desc",
		limit=1,
	)
	if not latest or latest[0] in CLOSING_CHANGE_TYPES:
		return False
	if doc.server_id and frappe.db.get_value("Virtual Machine", doc.server_id, "status") == "Terminated":
		return False
	return True


def latest_segment_by_subscription(
	subscription_names: list[str], for_update: bool = False, before=None, types=SEGMENT_CHANGE_TYPES
) -> dict:
	"""The most-recent rate-bearing change per subscription, in ONE batched query.

	Ordered newest-first so the first row seen per subscription is its latest segment
	marker; this replaces the per-subscription query that made `team_run_rate` an N+1
	on a hot read (review notes #2).

	`for_update` reads the rows under a lock, which a caller deciding whether to
	provision needs: a plain read is answered from its transaction's snapshot, taken
	before a concurrent create committed."""
	if not subscription_names:
		return {}
	change = frappe.qb.DocType("Subscription Change")
	query = (
		frappe.qb.from_(change)
		.select(change.subscription, change.change_type, change.locked_rate, change.currency)
		.select(change.new_value, change.effective_at)
		.where(change.subscription.isin(subscription_names))
		.where(change.change_type.isin(list(types)))
		.orderby(change.effective_at, order=Order.desc)
		.orderby(change.creation, order=Order.desc)
	)
	if for_update:
		query = query.for_update()
	if before is not None:
		query = query.where(before)
	latest: dict = {}
	for r in query.run(as_dict=True):
		latest.setdefault(r.subscription, r)
	return latest


def _server_clusters(server_ids) -> dict:
	"""Map server_id to its billing cluster from the Virtual Machine region."""
	ids = [a for a in set(server_ids) if a]
	if not ids:
		return {}
	return {
		r.name: r.region
		for r in frappe.get_all("Virtual Machine", filters={"name": ["in", ids]}, fields=["name", "region"])
	}


def active_segments(filters: dict | None = None, during: tuple | None = None) -> list:
	"""Every open, rate-bearing billing segment — one row per subscription — resolved
	from the `Subscription Change` ledger (ADR 0010) in batched queries.

	This is THE single source of truth for "what is a team running", replacing the
	retired `Price Lock` reads (#86). A preset and a composed subscription are treated
	identically, so a composed config is finally visible everywhere a preset is —
	"resources used", admin consumption, team-clusters, the currency fallback.

	`filters` narrows the underlying Subscriptions (e.g. `{"team": t}` or
	`{"plan": p}`). Each row is a `frappe._dict`: subscription, team, plan,
	pricing_mode, server_id, resource_id, cluster, currency, locked_rate. With `during`, a
	(start, end), the segments open at some moment of it, each on the last plan it opened on."""
	subs = frappe.get_all(
		"Subscription",
		filters=filters or {},
		fields=["name", "team", "plan", "pricing_mode", "server_id", "service_subject", "cluster"],
	)
	if not subs:
		return []
	names = [s.name for s in subs]
	latest = _segments_open_during(names, during)
	plans = _plans_in_force(latest, during)
	clusters = _server_clusters([s.server_id for s in subs])
	out = []
	for s in subs:
		seg = latest.get(s.name)
		if not seg or seg.change_type in CLOSING_CHANGE_TYPES:
			continue
		# A VM subscription gets its billing cluster from the Virtual Machine region; a
		# team-level service subject has no VirtualMachine — its id and cluster live on the
		# Subscription itself (ADR 0013). Either way the resource_id keys metering.
		resource_id = s.server_id or s.service_subject
		out.append(
			frappe._dict(
				{
					"subscription": s.name,
					"team": s.team,
					"plan": plans.get(s.name, s.plan),
					"pricing_mode": s.pricing_mode,
					"server_id": s.server_id,
					"service_subject": s.service_subject,
					"resource_id": resource_id,
					"cluster": clusters.get(s.server_id) or s.cluster,
					"currency": seg.currency,
					"locked_rate": frappe.utils.flt(seg.locked_rate),
				}
			)
		)
	return out


def server_segments(servers: list[str] | None = None, during: tuple | None = None) -> list:
	"""The segments of these servers, or of every server, open now or at some moment of `during`."""
	if servers is not None and not servers:
		return []
	server_id = ["is", "set"] if servers is None else ["in", servers]
	return active_segments({"server_id": server_id}, during=during)


def _segments_open_during(names: list[str], during: tuple | None) -> dict:
	"""Each one's latest change, or the last rated one before the end of those open during (start, end)."""
	if during is None:
		return latest_segment_by_subscription(names)
	start, end = during
	change = frappe.qb.DocType("Subscription Change")
	rated = latest_segment_by_subscription(names, before=change.effective_at < end, types=RATED_CHANGE_TYPES)
	# One opened before the start is in the window only if nothing closed it by then.
	earlier = [name for name, seg in rated.items() if seg.effective_at < start]
	at_start = latest_segment_by_subscription(earlier, before=change.effective_at <= start)
	return {
		name: seg
		for name, seg in rated.items()
		if at_start.get(name, seg).change_type not in CLOSING_CHANGE_TYPES
	}


def _plans_in_force(latest: dict, during) -> dict:
	"""The plan each segment open during the window was on, None for a composed one; empty for now."""
	if during is None:
		return {}
	# A rated change names its plan, and a resume the plan it resumed.
	labels = {seg.new_value for seg in latest.values() if seg.new_value}
	plans = set(frappe.get_all("Plan", filters={"name": ["in", list(labels)]}, pluck="name"))
	return {
		name: seg.new_value if seg.new_value in plans else None
		for name, seg in latest.items()
		if seg.new_value
	}


def uncancelled_subscriptions(filters: dict) -> list[str]:
	"""The subscriptions matching `filters` that no Cancelled change has ended, paused or not."""
	names = frappe.get_all("Subscription", filters=filters, pluck="name")
	latest = latest_segment_by_subscription(names)
	return [name for name in names if name not in latest or latest[name].change_type != "Cancelled"]


def team_active_segments(team: str) -> list:
	"""A team's open priced segments — see `active_segments`."""
	return active_segments({"team": team})


def active_segment_for_resource(resource_id: str):
	"""The open priced segment for a metered subject, or None. A VM resource is named
	by its VirtualMachine (`server_id`); a team-level service subject is named by the synthesized
	`service_subject` (ADR 0013). Either maps to at most one subscription. Used by
	metering to grandfather a subject's terms off the ledger (#86)."""
	segs = active_segments({"server_id": resource_id})
	if not segs:
		segs = active_segments({"service_subject": resource_id})
	return segs[0] if segs else None


def current_segment_rate(subscription: str) -> float:
	"""The locked_rate of a subscription's currently-open billing segment, or 0 when
	it is paused, cancelled or never priced. The open segment is the latest rated change
	not closed by a later Paused or Cancelled (ADR 0010 — the ledger is the lock)."""
	seg = latest_segment_by_subscription([subscription]).get(subscription)
	if not seg or seg.change_type in CLOSING_CHANGE_TYPES:
		return 0.0
	return frappe.utils.flt(seg.locked_rate)


def team_run_rate(team: str, exclude: str | None = None) -> float:
	"""The team's committed monthly run-rate: the summed open-segment locked rate of
	its subscriptions (preset and composed alike). A team bills in one currency, so the
	rates are already comparable. `exclude` drops one subscription — used by resize to
	measure headroom as if the config being resized weren't there. One batched query
	via `team_active_segments` (no per-subscription N+1, review notes #2)."""
	return frappe.utils.flt(
		sum(s.locked_rate for s in active_segments({"team": team, "enabled": 1}) if s.subscription != exclude)
	)


def locked_team_run_rate(team: str, exclude: str | None = None) -> float:
	"""`team_run_rate` read under a lock, for a caller about to provision against it.

	Two creates that read the same run rate both pass, and the team ends up running
	more than it was cleared for. Reading the rows under a lock makes the second
	caller wait for the first and then see what it committed. The Billing Profile row
	is locked first, because a team with no subscription yet has no row to lock.
	"""
	return frappe.utils.flt(
		sum(s.locked_rate for s in _locked_open_segments(team) if s.subscription != exclude)
	)


def spending_limit_run_rate(team: str, exclude: str | None = None, for_update: bool = False) -> float:
	"""The part of the team's run rate that uses its spending limit. A plan whose category is
	outside the spending limit is left out (ADR 0031). `for_update` reads it under the lock
	of `locked_team_run_rate`."""
	if for_update:
		segments = _locked_open_segments(team)
	else:
		segments = active_segments({"team": team, "enabled": 1})
	outside = plans_outside_spending_limit({s.plan for s in segments})
	return frappe.utils.flt(
		sum(s.locked_rate for s in segments if s.subscription != exclude and s.plan not in outside)
	)


def _locked_open_segments(team: str) -> list:
	"""The open segment of each enabled subscription of the team, read under a lock, with the
	subscription's plan."""
	frappe.db.get_value("Billing Profile", team, "name", for_update=True)
	sub = frappe.qb.DocType("Subscription")
	plans = dict(
		frappe.qb.from_(sub)
		.select(sub.name, sub.plan)
		.where((sub.team == team) & (sub.enabled == 1))
		.for_update()
		.run()
	)
	latest = latest_segment_by_subscription(list(plans), for_update=True)
	return [
		frappe._dict(subscription=name, plan=plans[name], locked_rate=seg.locked_rate)
		for name, seg in latest.items()
		if seg.change_type not in CLOSING_CHANGE_TYPES
	]


def plans_outside_spending_limit(plans: set) -> set[str]:
	"""The plans among `plans` whose category is outside the spending limit (ADR 0031)."""
	plans = {plan for plan in plans if plan}
	if not plans:
		return set()
	plan, category = frappe.qb.DocType("Plan"), frappe.qb.DocType("Plan Category")
	return set(
		frappe.qb.from_(plan)
		.join(category)
		.on(plan.category == category.name)
		.select(plan.name)
		.where(plan.name.isin(list(plans)) & (category.is_outside_spending_limit == 1))
		.run(pluck=True)
	)


def _require_price(rate) -> None:
	if rate is None:
		frappe.throw(frappe._("This configuration cannot be priced in your currency."))


def enforce_headroom(
	team: str, new_rate, exclude: str | None = None, for_update: bool = False, reserved: float = 0.0
) -> None:
	"""Reject a config that can't be priced, or that would push the team past its
	remaining trust-tier headroom (the spend cap minus its other running run-rate).
	The authoritative server-side gate reused by provision (#83) and resize (#82).

	`for_update` is for the caller that goes on to provision: it reads the run rate
	under a lock so two creates cannot clear the same headroom. `reserved` is the rate that the
	team's pending requests already hold."""
	from central.billing.revenue.tax import is_internal_team

	_require_price(new_rate)
	if is_internal_team(team):
		return
	headroom = _headroom(team, exclude, for_update)
	headroom = headroom._replace(running=headroom.running + reserved)
	if frappe.utils.flt(new_rate) > headroom.available:
		frappe.throw(
			frappe._(
				"This adds {0} a month before tax. Your spending limit is {1} and you already run or "
				"have requested {2}. Taxes are added on top."
			).format(
				*(
					frappe.utils.fmt_money(v, currency=headroom.currency)
					for v in (new_rate, headroom.cap, headroom.running)
				)
			)
		)


def remaining_headroom(team: str, exclude: str | None = None, for_update: bool = False) -> float:
	"""The monthly spend the team can still add: its trust-tier cap minus its running run-rate."""
	return _headroom(team, exclude, for_update).available


class Headroom(NamedTuple):
	"""A team's spending limit and what it runs now, both monthly and before tax."""

	cap: float
	running: float
	currency: str

	@property
	def available(self) -> float:
		return max(0.0, self.cap - self.running)


def _headroom(team: str, exclude: str | None, for_update: bool) -> Headroom:
	from central.billing.catalog.entitlements import get_team_caps

	running = spending_limit_run_rate(team, exclude, for_update)
	caps = get_team_caps(team)
	return Headroom(frappe.utils.flt(caps.max_spend), running, caps.currency)


def project_run_rate(team: str, project: str, exclude: str | None = None) -> float:
	"""A project's committed monthly run-rate: the summed open-segment locked rate of
	the team's subscriptions tagged into it. Mirrors `team_run_rate`, scoped to one
	project's tag instead of the whole team."""
	return frappe.utils.flt(
		sum(
			s.locked_rate
			for s in active_segments({"team": team, "project": project, "enabled": 1})
			if s.subscription != exclude
		)
	)


def enforce_project_headroom(team: str, project: str | None, new_rate, exclude: str | None = None) -> None:
	"""Reject a new, resized or resumed server that would push its project's committed
	run-rate past its `spending_limit` (0/unset = unlimited). A server already running
	keeps running untouched even if the limit is lowered afterward."""
	if not project:
		return
	limit = frappe.utils.flt(frappe.db.get_value("Project", project, "spending_limit"))
	if not limit:
		return
	if new_rate is None:
		frappe.throw(frappe._("This configuration cannot be priced in your currency."))
	available = max(0.0, limit - project_run_rate(team, project, exclude=exclude))
	if frappe.utils.flt(new_rate) > available:
		frappe.throw(
			frappe._(
				"This server would exceed the project's spending limit ({0} committed, {1} available)."
			).format(frappe.utils.flt(new_rate), frappe.utils.flt(available))
		)


def change_payment_method(subscription: str, new_method: str, changed_by: str | None = None):
	doc = frappe.get_doc("Subscription", subscription)
	old_method = doc.default_payment_method
	doc.default_payment_method = new_method
	doc.save(ignore_permissions=True)
	_record_change(subscription, "Payment Method Changed", old_method, new_method, changed_by)
	return doc


def cancel_subscription(
	subscription: str, changed_by: str | None = None, effective_at: datetime.datetime | None = None
):
	"""Cancel the subscription intent. The contract record is kept; the
	cancellation is logged. Stopping/terminating the running resource is a separate
	operational step Central drives via the cluster manager (ADR 0006)."""
	_record_change(subscription, "Cancelled", changed_by=changed_by, effective_at=effective_at)
	return frappe.get_doc("Subscription", subscription)


def end_subscription(subscription: str, changed_by: str | None = None) -> None:
	"""Cancel the intent and disable the subscription, so it stops billing and a new one
	can open for the same subject."""
	cancel_subscription(subscription, changed_by=changed_by)
	frappe.get_doc("Subscription", subscription).disable()


def pause_billing(subscription: str, changed_by: str | None = None):
	"""Stop billing a server and stop the server. The Paused change closes the segment,
	so nothing on the server bills until it is resumed, and its backup key stops working. A
	no-op if already paused. If the server can't be stopped the whole pause rolls back."""
	from central.infrastructure.doctype.virtual_machine.backup_key import BackupKey

	doc = frappe.get_doc("Subscription", subscription)
	if not doc.server_id:
		frappe.throw(frappe._("Only a server's billing can be paused."))
	state = latest_segment_by_subscription([subscription], True).get(subscription)
	if state and state.change_type == "Paused":
		return doc
	if not state or state.change_type not in RATED_CHANGE_TYPES:
		frappe.throw(frappe._("Only a running server's billing can be paused."))
	# Lock the server so a start queued at the same time cannot slip past this check.
	server = frappe.get_doc("Virtual Machine", doc.server_id, for_update=True)
	if server.get_pending_action():
		frappe.throw(frappe._("Wait for the server's current action to finish, then pause its billing."))
	doc.enabled = 0
	doc.save(ignore_permissions=True)
	_record_change(subscription, "Paused", changed_by=changed_by)
	_control_subscription_server(doc, "stop")
	BackupKey.queue_replacement(name=doc.server_id)
	return doc


def resume_billing(subscription: str, changed_by: str | None = None):
	"""Bill a paused server again at the rates locked before the pause, and start it.
	Refused when the team or project has no room left for it. A no-op if already active."""
	doc = frappe.get_doc("Subscription", subscription)
	if not doc.server_id:
		frappe.throw(frappe._("Only a server's billing can be resumed."))
	# Lock the server, as a start does. A stop still on its way would leave the server billed and stopped.
	server = frappe.get_doc("Virtual Machine", doc.server_id, for_update=True)
	if is_billing_paused(subscription) and server.get_pending_action():
		frappe.throw(frappe._("Wait for the server's current action to finish, then resume its billing."))
	reopened = reopen_paused_billing(subscription, changed_by=changed_by)
	if reopened:
		_control_subscription_server(reopened, "start")
		return reopened
	if _latest_change_type(subscription) not in RATED_CHANGE_TYPES:
		frappe.throw(frappe._("Only a paused server can be resumed."))
	return doc


def is_billing_paused(subscription: str) -> bool:
	"""Whether the subscription's latest segment change is a pause."""
	return _latest_change_type(subscription) == "Paused"


def stop_paused_server(server) -> None:
	"""Stop a server that reports Running while its billing is paused, so it does not run unbilled.

	1. A free trial is left alone: it has no billing to pause.
	2. A pending action is left to finish. It is the stop itself, or a resize that bills the server again.
	3. The pause is read with a lock, so a resume that committed while the report waited wins."""
	from central.signups.trial import is_billing_deferred

	sub = frappe.db.get_value(
		"Subscription",
		{"team": server.team, "server_id": server.name},
		["name", "server_id", "enabled"],
		order_by="creation desc",
		as_dict=True,
	)
	if not sub or sub.enabled or is_billing_deferred(server.name) or server.get_pending_action():
		return

	state = latest_segment_by_subscription([sub.name], for_update=True).get(sub.name)
	if state and state.change_type == "Paused":
		_queue_power_for_billing(sub, "stop", f"Could not stop server {server.name} with paused billing")


def reopen_paused_billing(subscription: str, changed_by: str | None = None):
	"""Bill a paused server again at the rates locked before the pause, without starting it.
	Refused when the team or project has no room left for it. Returns the subscription,
	or None when its billing is not paused."""
	doc = frappe.get_doc("Subscription", subscription)
	state = latest_segment_by_subscription([subscription], True).get(subscription)
	if not state or state.change_type != "Paused":
		return None
	# A pause always follows a rated change, and the resume carries its rate, not today's price.
	change = _last_rated_change(subscription)
	rate = frappe.utils.flt(change.locked_rate)
	enforce_headroom(doc.team, rate, for_update=True)
	enforce_project_headroom(doc.team, doc.project, rate)

	doc.enabled = 1
	doc.save(ignore_permissions=True)
	_record_change(
		subscription,
		"Resumed",
		new_value=change.new_value,
		changed_by=changed_by,
		locked_rate=change.locked_rate,
		currency=change.currency,
		included_resources=change.included_resources,
	)
	return doc


def _latest_change_type(subscription: str) -> str | None:
	"""The type of the subscription's latest segment change, or None."""
	state = latest_segment_by_subscription([subscription]).get(subscription)
	return state.change_type if state else None


def _last_rated_change(subscription: str):
	"""The latest change that set a rate on the subscription, or None."""
	changes = frappe.get_all(
		"Subscription Change",
		filters={"subscription": subscription, "change_type": ["in", RATED_CHANGE_TYPES]},
		fields=["locked_rate", "currency", "new_value", "included_resources"],
		order_by="effective_at desc, creation desc",
		limit=1,
	)
	return changes[0] if changes else None


def mark_past_due(team: str) -> list[str]:
	"""Move every Current subscription of an unpaid team to Past Due. An invoice bills the
	whole team, so its standing is the team's, not one server's. Returns those moved."""
	moved = frappe.get_all(
		"Subscription", filters={"team": team, "account_standing": "Current"}, pluck="name"
	)
	for name in moved:
		set_standing(name, "Past Due", changed_by="dunning")
	return moved


def suspend_for_nonpayment(team: str) -> list[str]:
	"""Suspend every subscription of an unpaid team and stop its running servers.

	A service subscription has no server, so only its standing changes. A paused
	subscription is included: its server is stopped, but the customer could start it.
	Returns the subscriptions newly suspended. A server that will not stop is logged and
	left Running; the operator alert for suspended servers that still run picks it up."""
	rows = frappe.get_all(
		"Subscription",
		filters={"team": team, "account_standing": ["!=", "Suspended"]},
		fields=["name", "server_id", "account_standing"],
	)
	suspended = [_suspend_one(sub) for sub in rows]
	return [name for name in suspended if name]


def _suspend_one(sub) -> str | None:
	"""Suspend one subscription and return its name. One that cannot move is logged and
	skipped, so the rest of the team is still suspended."""
	save_point = "suspend_for_nonpayment"
	frappe.db.savepoint(save_point)
	try:
		if sub.account_standing == "Current":
			set_standing(sub.name, "Past Due", changed_by="dunning")
		set_standing(sub.name, "Suspended", changed_by="dunning", reason="unpaid invoice")
	except frappe.ValidationError:
		frappe.db.rollback(save_point=save_point)
		frappe.log_error(
			title=f"Dunning could not suspend subscription {sub.name}",
			reference_doctype="Subscription",
			reference_name=sub.name,
		)
		return None

	# The flag means dunning asked for the stop. If the stop fails, the server still runs
	# and the start on payment is skipped, so the flag cannot start a server by mistake.
	if _queue_power_for_billing(sub, "stop", f"Dunning could not stop server {sub.server_id}"):
		frappe.db.set_value("Subscription", sub.name, "stopped_for_nonpayment", 1)
	return sub.name


def restore_after_payment(team: str) -> list[str]:
	"""Return a team that no longer owes anything to Current, and start what dunning stopped.

	A server the customer stopped or paused themselves stays stopped. A server that will
	not start does not undo the payment that triggered this; it is logged and the customer
	can start it themselves."""
	restored = []
	for sub in frappe.get_all(
		"Subscription",
		filters={"team": team, "account_standing": ["in", ["Past Due", "Suspended"]]},
		fields=["name", "server_id", "stopped_for_nonpayment"],
	):
		set_standing(sub.name, "Current", changed_by="payment", reason="invoice settled")
		restored.append(sub.name)
		if not sub.stopped_for_nonpayment:
			continue
		frappe.db.set_value("Subscription", sub.name, "stopped_for_nonpayment", 0)
		# A server the customer paused stays stopped until they resume it.
		if not is_billing_paused(sub.name):
			_queue_power_for_billing(sub, "start", f"Could not start server {sub.server_id} after payment")
	return restored


def _queue_power_for_billing(sub, action: str, failure_title: str) -> ActionStatus | None:
	"""Stop or start a server for billing, as the system. Returns the queued action, or None.
	A server in no state for the action is skipped; a refusal undoes only its own writes
	and is logged."""
	from central.resource_actions import submit_billing_command

	status = frappe.db.get_value("Virtual Machine", sub.server_id, "status") if sub.server_id else None
	if status not in _SERVER_ACTION_FROM[action]:
		return None

	save_point = "server_power_for_billing"
	frappe.db.savepoint(save_point)
	try:
		return submit_billing_command(action, sub.server_id)
	except Exception:
		frappe.db.rollback(save_point=save_point)
		frappe.log_error(title=failure_title, reference_doctype="Subscription", reference_name=sub.name)
		return None


# States from which a stop / start is a meaningful Atlas transition; in any other
# state the action is a no-op we skip (avoids erroring on e.g. stopping a server
# that is already stopped, or one never provisioned).
_SERVER_ACTION_FROM = {"stop": {"Running"}, "start": {"Stopped", "Paused", "Failed"}}


def _control_subscription_server(sub, action: str) -> None:
	"""Drive the subscription's linked server through the very same operator methods
	the server listing uses — central.api.servers.stop_server / start_server — so
	pausing a subscription stops its VM and resuming starts it back. Skips when there
	is no provisioned resource, or when its mirrored status means the action wouldn't
	apply (e.g. stopping an already-stopped server)."""
	if not sub.server_id:
		return
	server = frappe.db.get_value("Virtual Machine", sub.server_id, ["resource_id", "status"], as_dict=True)
	if not server or not server.resource_id:
		return
	if server.status not in _SERVER_ACTION_FROM.get(action, set()):
		return
	from central.api import servers

	command = servers.stop_server if action == "stop" else servers.start_server
	command(team=sub.team, resource_id=server.resource_id)


def set_standing(subscription: str, new_standing: str, changed_by: str | None = None, reason=None):
	"""Move a subscription's account standing through the allowed transitions.

	Routes the move through the transition authority: it raises InvalidTransition for a
	forbidden move (skipping the grace step, an unknown standing) and appends a Billing
	Event. A move to the current standing is an idempotent no-op — dunning re-applies the
	same standing on each retry day and must not error or record a spurious change. The
	move is also recorded as an append-only Subscription Change (the load-bearing ledger).
	"""
	doc = frappe.get_doc("Subscription", subscription)
	current = doc.account_standing
	if current == new_standing:
		return

	transition(doc, new_standing, reason=reason, actor=changed_by)
	doc.save(ignore_permissions=True)
	_record_change(
		subscription,
		_STANDING_CHANGE_TYPE[new_standing],
		old_value=current,
		new_value=new_standing,
		changed_by=changed_by,
	)
	return doc


def reconcile_subscription_resource(subscription: str, resource_id: str) -> dict:
	"""Reconcile a subscription's intent against the open billing segment Central
	opened when it provisioned the resource (ADR 0010 — the ledger is the lock). No
	open segment for the resource means it hasn't been provisioned yet (intent
	outstanding); a plan mismatch is surfaced for follow-up.
	"""
	doc = frappe.get_doc("Subscription", subscription)
	seg = active_segment_for_resource(resource_id)
	if not seg:
		return {"reconciled": False, "reason": "no_cluster_event", "intent_plan": doc.plan}

	return {
		"reconciled": seg.plan == doc.plan,
		"intent_plan": doc.plan,
		"locked_plan": seg.plan,
		"resource_id": resource_id,
	}


# Deprecated agent-era name — agentless, Central writes the lock at provision time.
reconcile_with_agent_event = reconcile_subscription_resource


def backfill_missing_subscriptions():
	"""Daily job: create a Subscription for any Running VirtualMachine that lacks an
	active one (e.g. the VirtualMachine's status was set Running outside the normal flow).
	"""
	from central.billing.platform.jobs import each_isolated

	running_servers = frappe.get_all("Virtual Machine", filters={"status": "Running"}, pluck="name")
	each_isolated("Subscription backfill", "Virtual Machine", running_servers, _backfill_server)


def _backfill_server(server_id: str) -> None:
	"""Create the server's Subscription unless it has an active one or its billing is deferred."""
	from central.billing.doctype.subscription.subscription import create_subscription
	from central.signups.trial import is_billing_deferred

	if frappe.db.exists("Subscription", {"server_id": server_id, "enabled": 1}):
		return
	if is_billing_deferred(server_id):
		return
	create_subscription(server_id)
