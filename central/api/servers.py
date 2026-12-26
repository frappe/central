from datetime import UTC, datetime, timedelta
from typing import get_args
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import get_system_timezone
from frappe.utils.translations import _lt
from pydantic import ValidationError

from central.api.models.servers import (
	Hostname,
	IdleSleep,
	KernelState,
	OpenConsoleResponse,
	PublicIpv4Price,
	RefreshServersResponse,
	Region,
	Registry,
	RenameServerResponse,
	RescueState,
	ResizeServerResponse,
	ServerMetrics,
	ServerOverview,
	ServerOwner,
	SetServerPublicIpResponse,
)
from central.billing.payments.settlement import require_good_standing
from central.errors import handle_resource_operation
from central.iam import (
	OPERATOR_BYPASS_ROLE,
	SUPPORT_OPERATOR_ROLE,
	can,
	get_server_capabilities,
	user_has_operator_bypass,
)
from central.infrastructure.doctype.resource_action.resource_action import (
	get_creators,
	get_latest_resize_progress,
	get_open_creations,
	get_pending_labels,
	get_pending_resize_steps,
)
from central.infrastructure.doctype.site.site import Site
from central.infrastructure.doctype.virtual_machine.virtual_machine import (
	VirtualMachine,
	get_team_server,
	get_team_server_name,
)
from central.infrastructure.doctype.vm_snapshot.vm_snapshot import is_pilot_offering
from central.integrations.atlas import ConsoleMode
from central.integrations.servers import get_cached_metrics, get_console_url, reconcile
from central.server_models import ActionStatus, FirewallChange
from central.signups.access import get_locked_servers
from central.utils.guards import public_api, require_capability

METRICS_PERIOD_HOURS = {"1h": 1, "24h": 24, "7d": 168, "14d": 336, "30d": 720}

# `list_instances` reads only these non-secret Region fields — base_url, atlas_region_id
# and webhook_secret never leave this allowlist for a non-operator caller.
REGION_LIST_FIELDS = (
	"region",
	"status",
	"reachable",
	"display_name",
	"provider",
	"country_code",
	"latitude",
	"longitude",
)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@public_api
@require_capability(
	"server:view", _lt("You can't view this team's servers. Ask a team admin to review your access.")
)
def registry(team: str | None = None) -> Registry:
	"""List a team's servers and self-serve sites in one read, for the console map and panel.
	Gated on `server:view`. Terminated servers and sites stay listed with their state."""
	servers = frappe.get_list(
		"Virtual Machine",
		filters={"team": team},
		fields=[
			"name",
			"resource_id",
			"atlas_vm_id",
			"title",
			"region",
			"status",
			"sleep_state",
			"plan",
			"frappe_version",
			"vcpus",
			"memory_megabytes",
			"disk_gigabytes",
			"ipv6_address",
			"public_ipv4",
			"public_ipv6",
			"image_offering",
			"gateway_url",
			"state_observed_at",
			"has_wireguard_access",
			"creation",
		],
		order_by="region asc, resource_id asc",
		limit_page_length=0,
	)
	# Overlay the transitional label of any in-flight action, so a just-clicked
	# start/stop/terminate (or a still-provisioning create) reads as "…ing" until the
	# mirror catches up — instead of looking like nothing happened.
	pending = get_pending_labels(team)
	resize_steps = get_pending_resize_steps(team, {server["name"]: server["status"] for server in servers})
	audiences = _pilot_audiences(team)
	locked = get_locked_servers(team)
	is_idle_sleep_available = VirtualMachine.is_idle_sleep_available(team)
	plan_titles = _plan_titles({server["plan"] for server in servers if server["plan"]})
	creators = get_creators(team)
	images = {
		image.name: image
		for image in frappe.get_all("Image Offering", fields=["name", "title", "description"])
	}
	for server in servers:
		image = images.get(server["image_offering"], {})
		server["plan_title"] = plan_titles.get(server["plan"])
		server["image_title"] = image.get("title")
		server["image_description"] = image.get("description")
		server.update(
			creators.get(
				server["name"], {"created_by": None, "created_by_name": None, "created_by_email": None}
			)
		)
		server["pending_action"] = pending.get(server["resource_id"])
		server["resize_step"] = resize_steps.get(server["name"])
		server["pilot_audience"] = audiences.get(server["name"])
		server["capabilities"] = get_server_capabilities(frappe.session.user, team, server["name"])
		# A free trial gives the site, not the server: the console hides SSH, the console and Pilot.
		server["is_access_locked"] = server["name"] in locked
		server["has_wireguard_access"] = bool(server["has_wireguard_access"])
		server["is_idle_sleep_available"] = is_idle_sleep_available

	# A creation has no server row until the region accepts it, so it cannot be overlaid
	# like the pending actions above. It rides here as its own list: the console picks its
	# own request back up after a reload, and the fleet can show what is still building.
	creations = get_open_creations(team)

	rows = frappe.get_list(
		"Site",
		filters={"team": team},
		fields=["name", "server", "subdomain", "renamed_at"],
		order_by="name asc",
		limit_page_length=0,
	)

	return {"team": team, "servers": servers, "sites": _sites(rows, servers, pending), "creations": creations}


def _plan_titles(plans: set[str]) -> dict[str, str]:
	"""Each plan's title in one read. Plan titles are catalog data, the same for every team."""
	if not plans:
		return {}
	return dict(frappe.db.get_values("Plan", {"name": ["in", list(plans)]}, ["name", "title"]))


def _pilot_audiences(team: str) -> dict[str, str]:
	"""Each server's active Pilot audience, so a link from that Pilot can name its server."""
	# Credentials are system records; the team filter scopes this read.
	rows = frappe.get_all(
		"Pilot Credential",
		filters={"team": team, "status": "Active", "server": ["is", "set"]},
		fields=["server", "audience_id"],
	)
	return {row.server: row.audience_id for row in rows}


def _sites(rows: list[dict], servers: list[dict], pending: dict[str, str]) -> list[dict]:
	"""The sites on the machines already loaded, with each machine's state."""
	machines = {server["name"]: server for server in servers}
	return [
		{
			"name": row["name"],
			"subdomain": row["subdomain"] or row["name"].split(".")[0],
			"server": row["server"],
			"url": Site.get_primary_url(row["name"], row["subdomain"], row["renamed_at"]),
			"status": machine["status"],
			"region": machine["region"],
			# A site's actions run against its machine, so its in-flight label is the machine's.
			"pending_action": pending.get(row["server"]),
		}
		for row in rows
		if (machine := machines.get(row["server"]))
	]


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@public_api
@require_capability(
	"server:view",
	_lt("You can't view this team's servers. Ask a team admin to review your access."),
	server="resource_id",
)
def server_overview(team: str | None = None, resource_id: str | None = None) -> ServerOverview:
	"""One server's details and status, by its `resource_id` from `servers.registry`."""
	if not resource_id:
		frappe.throw(_("Select a server to continue."), frappe.ValidationError)

	row = _overview_server_row(resource_id, team)
	if not row:
		frappe.throw(
			_("Server '{0}' is not available on this team. Return to Servers and refresh the list.").format(
				resource_id
			),
			frappe.DoesNotExistError,
		)

	firewall_rulesets = frappe.get_all(
		"Server Firewall Ruleset",
		filters={"parent": row.resource_id, "parenttype": "Virtual Machine"},
		pluck="firewall_ruleset",
		order_by="idx asc",
	)

	server = frappe._dict(
		{
			"resource_id": row.resource_id,
			"atlas_vm_id": row.atlas_vm_id,
			"title": row.title,
			"region": row.region,
			"status": row.status,
			"plan": row.plan,
			"frappe_version": row.frappe_version,
			"image_offering": row.image_offering,
			"application": row.application,
			"documentation_url": row.documentation_url,
			"vcpus": row.vcpus,
			"memory_megabytes": row.memory_megabytes,
			"disk_gigabytes": row.disk_gigabytes,
			"ipv6_address": row.ipv6_address,
			"public_ipv4": row.public_ipv4,
			"public_ipv6": row.public_ipv6,
			"has_public_ipv6": bool(row.has_public_ipv6),
			"is_firewall_enabled": bool(row.is_firewall_enabled),
			"firewall_rulesets": firewall_rulesets,
			"is_termination_protected": bool(row.is_termination_protected),
			"allow_in_app_billing": bool(row.allow_in_app_billing),
			"has_ipv4_internet": bool(row.has_ipv4_internet),
			"has_wireguard_access": bool(row.has_wireguard_access),
			"firewall_rules": frappe.parse_json(row.firewall_rules) if row.firewall_rules else None,
			"ssh_command": _ssh_command(row),
			"ssh_keys": _server_ssh_keys(row.resource_id),
			"gateway_url": row.gateway_url,
			"public_domain": _public_domain(row),
			"creation": row.creation,
			"created_by": row.created_by,
			"created_by_name": row.created_by_name,
			"created_by_email": row.created_by_email,
		}
	)

	return {
		"server": {
			**server,
			**_overview_plan(server, team, row.name),
			"resize_progress": get_latest_resize_progress(row.resource_id, team),
			"team_name": row.team_name or team,
			"operator_links": _operator_links(row),
			"region_details": {
				"display_name": row.region_display_name or server.region,
				"provider": row.region_provider,
				"country_code": row.region_country_code,
				"has_wireguard_gateway": bool(row.region_has_wireguard_gateway),
			},
		},
	}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
def get_server_owner(resource_id: str) -> ServerOwner:
	"""Operator action: the team that owns a server so the console can open it as that team."""
	frappe.only_for((OPERATOR_BYPASS_ROLE, SUPPORT_OPERATOR_ROLE))
	team = frappe.db.get_value("Virtual Machine", {"resource_id": resource_id}, "team")
	if not team:
		frappe.throw(_("Server '{0}' does not exist.").format(resource_id), frappe.DoesNotExistError)

	return {
		"team": team,
		"label": frappe.db.get_value("Team", team, "team_name") or team,
		"is_read_only": not user_has_operator_bypass(),
	}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@public_api
@require_capability(
	"server:view",
	_lt("You can't view this team's servers. Ask a team admin to review your access."),
	server="resource_id",
)
def server_metrics(
	team: str | None = None,
	resource_id: str | None = None,
	period: str = "1h",
	start: str | None = None,
	end: str | None = None,
) -> ServerMetrics:
	"""One server's samples from its region over a preset `period`, or from `start` to `end`
	when `period` is custom. The region measures a server only while it runs."""
	window_start, window_end = _metrics_window(period, start, end)
	server = frappe.db.get_value(
		"Virtual Machine",
		{"team": team, "resource_id": resource_id},
		["name", "team", "region", "status", "atlas_vm_id", "vcpus"],
		as_dict=True,
	)
	if not server:
		frappe.throw(
			_("Server '{0}' is not available on this team. Return to Servers and refresh the list.").format(
				resource_id
			),
			frappe.DoesNotExistError,
		)

	if server.status != "Running" or not server.atlas_vm_id:
		return {"available": False}

	return get_cached_metrics(server, window_start, window_end)


def _metrics_window(period: str, start: str | None, end: str | None) -> tuple[datetime, datetime | None]:
	"""A preset period runs until now. A custom window reads `start` and `end` on the site's
	clock, the way the console's date pickers send them."""
	if period in METRICS_PERIOD_HOURS:
		now = datetime.now(UTC).replace(second=0, microsecond=0)
		return now - timedelta(hours=METRICS_PERIOD_HOURS[period]), None

	if period != "custom" or not start or not end:
		frappe.throw(_("Choose a metrics period or a start and end."), frappe.ValidationError)

	timezone = ZoneInfo(get_system_timezone())
	try:
		window_start = datetime.fromisoformat(start).replace(tzinfo=timezone)
		window_end = datetime.fromisoformat(end).replace(tzinfo=timezone)
	except ValueError:
		frappe.throw(_("The start or end is not a valid date and time."), frappe.ValidationError)

	if window_end <= window_start:
		frappe.throw(_("The end must be after the start."), frappe.ValidationError)

	longest = max(METRICS_PERIOD_HOURS.values())
	if window_end - window_start > timedelta(hours=longest):
		frappe.throw(_("Choose {0} days or less.").format(longest // 24), frappe.ValidationError)

	return window_start, window_end


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability(
	"server:view",
	_lt("You can't view this team's servers. Ask a team admin to review your access."),
	server="resource_id",
)
def server_hostnames(team: str | None = None, resource_id: str | None = None) -> list[Hostname]:
	"""The site and custom-domain hostnames a server answers. They stop working when the
	server is terminated, so the console lists them before it asks. Gated on `server:view`."""
	server = get_team_server_name(team, resource_id)
	sites = frappe.get_list(
		"Site",
		filters={"team": team, "server": server},
		fields=["name", "subdomain", "renamed_at"],
	)
	routes = frappe.get_list(
		"Site Domain",
		filters={"team": team, "server": server},
		fields=["domain", "route_type"],
		order_by="domain asc",
	)

	# A renamed site answers on its old and new names; it shows once, at its primary address.
	site_names = set()
	hostnames = []
	for site in sites:
		site_names.add(site.name)
		if site.subdomain:
			site_names.add(f"{site.subdomain}.{site.name.split('.', 1)[1]}")
		primary = Site.get_primary_url(site.name, site.subdomain, site.renamed_at)
		hostnames.append({"hostname": primary.removeprefix("https://"), "kind": "Site"})

	hostnames += [
		{"hostname": route.domain, "kind": "Site" if route.route_type == "Site" else "Custom domain"}
		for route in routes
		if route.domain not in site_names
	]

	return hostnames


def _server_ssh_keys(server: str) -> list[dict]:
	"""The team keys that can sign in to one server, in the order the server holds them."""
	link = frappe.qb.DocType("Server SSH Key")
	key = frappe.qb.DocType("Team SSH Key")

	return (
		frappe.qb.from_(link)
		.join(key)
		.on(key.name == link.team_ssh_key)
		.select(key.name, key.title, key.fingerprint)
		.where((link.parent == server) & (link.parenttype == "Virtual Machine"))
		.orderby(link.idx)
		.run(as_dict=True)
	)


def _overview_server_row(resource_id: str, team: str):
	"""VirtualMachine + region + team + creator in one query."""
	server = frappe.qb.DocType("Virtual Machine")
	region = frappe.qb.DocType("Region")
	team_table = frappe.qb.DocType("Team")
	creation_action = frappe.qb.DocType("Resource Action")
	creator = frappe.qb.DocType("User")
	rows = (
		frappe.qb.from_(server)
		# VirtualMachine.region links straight to Region.
		.left_join(region)
		.on(region.name == server.region)
		.left_join(team_table)
		.on(team_table.name == server.team)
		# A discovered server has no create action, so its creator stays empty.
		.left_join(creation_action)
		.on((creation_action.server == server.name) & (creation_action.action == "create"))
		.left_join(creator)
		.on(creator.name == creation_action.requested_by)
		.select(
			server.name,
			server.resource_id,
			server.atlas_vm_id,
			server.title,
			server.region,
			server.status,
			server.plan,
			server.frappe_version,
			server.image_offering,
			server.application,
			server.documentation_url,
			server.vcpus,
			server.memory_megabytes,
			server.disk_gigabytes,
			server.ipv6_address,
			server.public_ipv4,
			server.public_ipv6,
			server.has_public_ipv6,
			server.is_firewall_enabled,
			server.is_termination_protected,
			server.allow_in_app_billing,
			server.has_ipv4_internet,
			server.has_wireguard_access,
			server.firewall_rules,
			server.gateway_url,
			server.creation,
			region.display_name.as_("region_display_name"),
			region.provider.as_("region_provider"),
			region.country_code.as_("region_country_code"),
			region.has_wireguard_gateway.as_("region_has_wireguard_gateway"),
			region.base_url.as_("region_base_url"),
			team_table.team_name.as_("team_name"),
			creation_action.requested_by.as_("created_by"),
			creator.full_name.as_("created_by_name"),
			creator.email.as_("created_by_email"),
		)
		.where((server.resource_id == resource_id) & (server.team == team))
		.limit(1)
		.run(as_dict=True)
	)

	return rows[0] if rows else None


def _operator_links(row) -> dict | None:
	"""Desk and Atlas form links for an operator. Other users get None, so the region URL stays private."""
	if not user_has_operator_bypass():
		return None

	atlas_url = None
	if row.region_base_url and row.atlas_vm_id:
		atlas_url = f"{row.region_base_url.rstrip('/')}/desk/virtual-machine/{row.atlas_vm_id}"

	return {
		"desk_url": frappe.utils.get_url_to_form("Virtual Machine", row.resource_id),
		"atlas_url": atlas_url,
	}


def _ssh_command(row) -> str | None:
	"""The command that signs in to a server over its public address."""
	address = row.public_ipv6 or row.public_ipv4
	if not address:
		return None

	return f"ssh root@{address}"


def _public_domain(row) -> str | None:
	"""The hostname the regional proxy routes to port 80 of a server that has no Frappe bench."""
	if not row.image_offering or is_pilot_offering(row.image_offering):
		return None

	return frappe.get_cached_doc("Region", row.region).get_vm_site_host(row.ipv6_address)


def _overview_plan(server: dict, team: str, machine: str) -> dict:
	"""The server's plan name and billed rate, read from its open priced segment through the
	billing module, which owns how a segment resolves. A free trial server shows no rate,
	because it is not billed."""
	from central.billing.catalog.subscriptions import active_segment_for_resource
	from central.signups.trial import is_billing_deferred

	currency = frappe.db.get_value("Billing Profile", team, "currency") or "INR"
	billing_cycle = "Monthly"
	title = None
	rate = None
	plan_name = server.plan

	segment = active_segment_for_resource(server.resource_id)
	if segment:
		plan_name = segment.plan or plan_name
		# Only adopt the segment's currency/rate once a plan is attached: a Virtual Machine can
		# open a Subscription during bootstrap before a plan exists, and that segment
		# has no meaningful price to show (keep the profile-default currency then).
		if plan_name:
			currency = segment.currency or currency
			# A priced open segment carries a locked_rate; an unpriced one (0/None)
			# falls through to the catalog rate below.
			if segment.locked_rate:
				rate = frappe.utils.flt(segment.locked_rate)

	if plan_name:
		plan = frappe.db.get_value("Plan", plan_name, ["title", "billing_cycle"], as_dict=True)
		if plan:
			title = plan.title
			billing_cycle = plan.billing_cycle or "Monthly"
			if rate is None and not is_billing_deferred(machine):
				rate = frappe.get_cached_doc("Plan", plan_name).get_rate(currency, server.region)
	else:
		# VirtualMachine bootstrap may open a Subscription before a plan is attached — no rate to show.
		rate = None

	return {
		"plan_title": title,
		"plan_rate": rate,
		"plan_currency": currency,
		"plan_billing_cycle": billing_cycle,
	}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@public_api
@require_capability(
	"cluster:view", _lt("You can't view clusters for this team. Ask a team admin to review your access.")
)
def list_instances(team: str | None = None) -> list[Region]:
	"""The Active regions a team can place a new server in. It does not list servers: use
	`servers.registry` for that. Gated on `cluster:view`, the same as `registry`. The team only
	resolves the gate, because every team sees the same regions."""
	# Region carries Atlas's credentials (base_url, webhook_secret, atlas_region_id),
	# so the DocType is locked to System Manager. `cluster:view` already authorizes
	# this read, so we bypass DocType RBAC and read only the non-secret allowlist —
	# otherwise a Central User (e.g. a team Owner) gets an empty list.
	regions = frappe.get_all(
		"Region",
		filters={"status": "Active"},
		fields=list(REGION_LIST_FIELDS),
		order_by="region asc",
	)
	for region in regions:
		region["reachable"] = bool(region["reachable"])

	return regions


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability(
	"server:view", _lt("You can't refresh this team's servers. Ask a team admin to review your access.")
)
def refresh_servers(team: str | None = None) -> RefreshServersResponse:
	"""Manually reconcile this team's mirror from every Active Atlas — the on-demand
	twin of the scheduled reconcile. Gated on `server:view`."""
	return reconcile(team)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
@require_capability(
	"server:console",
	_lt("You can't open this server's console. Ask a team admin to review your access."),
	server="resource_id",
)
def open_console(
	team: str | None = None, resource_id: str | None = None, *, mode: ConsoleMode
) -> OpenConsoleResponse:
	"""Return a single-use web console URL for one server in SSH or TTY mode.
	Gated on `server:console`."""
	# Frappe skips type checks on a Literal of strings, so check the mode here.
	if mode not in get_args(ConsoleMode):
		frappe.throw(_("Choose SSH or TTY to open the console."))

	server = frappe.get_doc("Virtual Machine", {"team": team, "resource_id": resource_id})

	return {"url": get_console_url(server, mode)}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@handle_resource_operation
def start_server(team: str | None = None, resource_id: str | None = None) -> ActionStatus:
	"""Start a stopped server. Gated on `server:power`."""
	return _run_command("start", team, resource_id)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@handle_resource_operation
def stop_server(team: str | None = None, resource_id: str | None = None) -> ActionStatus:
	"""Stop a running server. Gated on `server:power`."""
	return _run_command("stop", team, resource_id)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@handle_resource_operation
def restart_server(team: str | None = None, resource_id: str | None = None) -> ActionStatus:
	"""Restart a running server. Gated on `server:power`."""
	return _run_command("restart", team, resource_id)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@handle_resource_operation
@require_capability(
	"server:resize",
	_lt("You can't resize this team's servers. Ask a team admin to review your access."),
	server="resource_id",
)
def resize_server(
	team: str | None = None,
	resource_id: str | None = None,
	plan: str | None = None,
	includes: list | str | None = None,
	sub_category: str | None = None,
	disk_gigabytes: int | None = None,
) -> ResizeServerResponse:
	"""Resize a server's CPU, memory and disk. Gated on `server:resize`.
	A compute change stops the server first. A larger disk does not, and a smaller disk is refused.
	On an open trial it keeps the paid plan the site moves to when the trial converts."""
	from central.signups.trial import Trial

	if not resource_id:
		frappe.throw(_("A server is required."))

	machine = get_team_server(team, resource_id)
	machine.require_live()
	server = machine.name
	subscription = frappe.db.get_value("Subscription", {"team": team, "server_id": server}, "name")
	if not subscription and (trial := Trial.find_open(server)):
		# The chosen plan is what the team pays once the trial converts.
		if not can(frappe.session.user, team, "billing:manage"):
			frappe.throw(
				_("You can't manage this team's billing. Ask a team admin to review your access."),
				frappe.PermissionError,
			)
		Trial.load(trial.site.name, for_update=True).choose_plan(plan)
		return {"queued": False, "resized": False}
	if not subscription:
		frappe.throw(
			_("This server cannot be resized because its billing subscription is missing. Contact support.")
		)

	from central.billing.catalog.subscriptions import begin_resize

	includes = frappe.parse_json(includes)
	result = begin_resize(
		subscription,
		plan=plan or None,
		includes=includes,
		sub_category=sub_category or None,
		disk_gigabytes=disk_gigabytes,
	)

	return {"subscription": subscription, **result}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@require_capability(
	"server:resize",
	_lt("You can't rename this server. Ask a team admin to review your access."),
	server="resource_id",
)
def rename_server(
	team: str | None = None, resource_id: str | None = None, title: str = ""
) -> RenameServerResponse:
	"""Rename one server. Gated on `server:resize`, the capability to change a server."""
	server = get_team_server(team, resource_id, for_update=True)
	server.require_live()
	server.title = title
	# Customers cannot write a Virtual Machine; this route checks server:resize.
	server.save(ignore_permissions=True)

	return {"title": server.title}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@handle_resource_operation
@require_capability(
	"server:terminate",
	_lt("You can't change termination protection on this server. Ask a team admin to review your access."),
	server="resource_id",
)
def set_termination_protection(
	team: str | None = None, resource_id: str | None = None, enabled: bool | int | str = False
) -> None:
	"""Turn termination protection on or off. Gated on `server:terminate`."""
	server = get_team_server(team, resource_id)
	server.set_termination_protection(bool(frappe.utils.cint(enabled)))


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
@require_capability(
	"billing:manage",
	_lt("You can't change billing for this team. Ask a team admin to review your access."),
)
def set_in_app_billing(
	team: str | None = None, resource_id: str | None = None, enabled: bool | int | str = False
) -> None:
	"""Turn in-app cloud billing on or off for the server's sites. Gated on `billing:manage`."""
	get_team_server(team, resource_id).set_in_app_billing(bool(frappe.utils.cint(enabled)))


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability(
	"server:view", _lt("You can't view this team's servers. Ask a team admin to review your access.")
)
def public_ipv4_pricing(team: str | None = None, region: str | None = None) -> PublicIpv4Price:
	"""The monthly price of one public IPv4 in `region`, shown before the customer commits."""
	from central.billing.catalog.public_ips import get_public_ipv4_rate

	rate, currency = get_public_ipv4_rate(team, region)
	return {"rate": rate, "currency": currency}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@handle_resource_operation
@require_capability(
	"server:network",
	_lt("You can't change the network of this server. Ask a team admin to review your access."),
	server="resource_id",
)
def set_server_public_ip(
	team: str | None = None,
	resource_id: str | None = None,
	version: int | str = 4,
	is_attached: bool | int | str = True,
) -> SetServerPublicIpResponse:
	"""Attach or detach the public IPv4 or IPv6 address. Gated on `server:network`. Returns
	`is_pending` when Atlas is still applying the change. A public IPv4 is billed, so attaching
	one is refused on a free trial server and while the team is behind on payment."""
	version = frappe.utils.cint(version)
	if version not in (4, 6):
		frappe.throw(_("Choose IPv4 or IPv6."))

	server = get_team_server(team, resource_id)
	is_attached = bool(frappe.utils.cint(is_attached))
	if is_attached and version == 4:
		require_good_standing(team)
	is_done = server.set_public_ip(version, is_attached)
	return {"is_pending": not is_done}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@handle_resource_operation
@require_capability(
	"server:network",
	_lt("You can't change the network of this server. Ask a team admin to review your access."),
	server="resource_id",
)
def set_server_ipv4_internet(
	team: str | None = None, resource_id: str | None = None, enabled: bool | int | str = True
) -> None:
	"""Turn IPv4 internet access on or off. Gated on `server:network`."""
	server = get_team_server(team, resource_id)
	server.set_ipv4_internet(bool(frappe.utils.cint(enabled)))


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
@require_capability(
	"server:network",
	_lt("You can't change the network of this server. Ask a team admin to review your access."),
	server="resource_id",
)
def set_server_wireguard_access(
	team: str | None = None, resource_id: str | None = None, enabled: bool | int | str = True
) -> None:
	"""Turn WireGuard device access on or off. Gated on `server:network`."""
	server = get_team_server(team, resource_id)
	server.set_wireguard_access(bool(frappe.utils.cint(enabled)))


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@handle_resource_operation
@require_capability(
	"server:network",
	_lt("You can't change the network of this team's servers. Ask a team admin to review your access."),
)
def update_server_firewall(
	team: str | None = None,
	resource_ids: list[str] | str | None = None,
	firewall: dict | str | None = None,
) -> dict[str, str | None]:
	"""Change the firewall of each server in `resource_ids`. Gated on `server:network` on each
	server. Returns each server's error, or None when it changed."""
	change = _validate_firewall_change(firewall or {})

	return {
		resource_id: _update_one_firewall(team, resource_id, change)
		for resource_id in frappe.parse_json(resource_ids) or []
	}


def _validate_firewall_change(firewall: dict | str) -> FirewallChange:
	try:
		return FirewallChange.model_validate(frappe.parse_json(firewall))
	except ValidationError as error:
		detail = error.errors(include_input=False)[0]
		# Only our own validators raise a translated sentence; Pydantic's type errors are English.
		if detail["type"] != "value_error":
			field = ".".join(str(part) for part in detail["loc"])
			if not field:
				frappe.throw(_("Check the firewall rules and try again."))
			frappe.throw(_("Check {0} in the firewall rules and try again.").format(field))
		frappe.throw(detail["msg"].removeprefix("Value error, "))


def _update_one_firewall(team: str, resource_id: str, change: FirewallChange) -> str | None:
	if not can(frappe.session.user, team, "server:network", server=resource_id):
		return _("You can't change the network of this server. Ask a team admin to review your access.")

	try:
		server = get_team_server(team, resource_id)
		server.update_firewall(change)
	except (frappe.ValidationError, frappe.DoesNotExistError) as error:
		# The error goes back in this server's result, not as a page-wide message.
		frappe.clear_messages()
		return str(error)

	return None


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@handle_resource_operation
def terminate_server(
	team: str | None = None, resource_id: str | None = None, take_snapshot: bool | int | str = False
) -> ActionStatus:
	"""Terminate a server. Gated on `server:terminate`. With `take_snapshot`, it first takes
	a final snapshot, which also needs `server:snapshot`."""
	return _run_command("terminate", team, resource_id, take_snapshot=bool(frappe.utils.cint(take_snapshot)))


def _run_command(action: str, team: str | None, resource_id: str | None, take_snapshot: bool = False) -> dict:
	from central.resource_actions import submit_command

	return submit_command(action, team, resource_id, take_snapshot=take_snapshot)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@public_api
@handle_resource_operation
def create_server(
	team: str,
	region: str,
	title: str,
	request_key: str,
	plan: str,
	offering: str = "",
	image_id: str = "",
	hostname: str | None = None,
	ssh_keys: list[str] | None = None,
	ssh_key_ids: list[str] | None = None,
	has_public_ipv4: bool = False,
	has_public_ipv6: bool = False,
	is_firewall_enabled: bool = False,
	user_data: str = "",
	app_inputs: dict[str, str] | None = None,
	snapshot: str | None = None,
) -> ActionStatus:
	"""Create a server from an image, or restore one from a `snapshot`."""
	from central.resource_actions import submit_request

	return submit_request(
		team=team,
		region=region,
		title=title,
		offering=offering,
		image_id=image_id,
		request_key=request_key,
		plan=plan,
		hostname=hostname,
		ssh_keys=ssh_keys,
		ssh_key_ids=ssh_key_ids,
		has_public_ipv4=has_public_ipv4,
		has_public_ipv6=has_public_ipv6,
		is_firewall_enabled=is_firewall_enabled,
		user_data=user_data,
		app_inputs=app_inputs,
		snapshot=snapshot,
	)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
def create_composed_server(
	team: str,
	region: str,
	title: str,
	request_key: str,
	includes: list[dict],
	sub_category: str,
	offering: str = "",
	image_id: str = "",
	hostname: str | None = None,
	ssh_keys: list[str] | None = None,
	ssh_key_ids: list[str] | None = None,
	has_public_ipv4: bool = False,
	has_public_ipv6: bool = False,
	is_firewall_enabled: bool = False,
	user_data: str = "",
	app_inputs: dict[str, str] | None = None,
	snapshot: str | None = None,
) -> ActionStatus:
	"""Create a custom-sized server from an image, or restore one from a `snapshot`."""
	from central.resource_actions import submit_request

	return submit_request(
		team=team,
		region=region,
		title=title,
		offering=offering,
		image_id=image_id,
		request_key=request_key,
		includes=includes,
		sub_category=sub_category,
		hostname=hostname,
		ssh_keys=ssh_keys,
		ssh_key_ids=ssh_key_ids,
		has_public_ipv4=has_public_ipv4,
		has_public_ipv6=has_public_ipv6,
		is_firewall_enabled=is_firewall_enabled,
		user_data=user_data,
		app_inputs=app_inputs,
		snapshot=snapshot,
	)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@public_api
def action_status(name: str) -> ActionStatus:
	from central.resource_actions import get_status

	return get_status(name)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
def retry_action(name: str) -> ActionStatus:
	"""Send a failed creation again on its own record. Gated on `server:create`."""
	from central.resource_actions import retry

	return retry(name)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@handle_resource_operation
@require_capability("server:view", _lt("You cannot view this server."), server="resource_id")
def get_rescue_state(team: str | None = None, resource_id: str | None = None) -> RescueState:
	"""Read the region's boot selection and last boot mode for this server."""
	from central.integrations.servers import get_rescue_state

	server = get_team_server(team, resource_id)
	server.require_live()
	return get_rescue_state(server)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
@require_capability("server:power", _lt("You cannot change this server's boot mode."), server="resource_id")
def set_rescue_mode(enabled: bool, team: str | None = None, resource_id: str | None = None) -> None:
	"""Select the next boot mode without starting or restarting the server."""
	server = get_team_server(team, resource_id)
	server.set_rescue_mode(enabled)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@handle_resource_operation
@require_capability("server:view", _lt("You cannot view this server."), server="resource_id")
def get_kernel_state(team: str | None = None, resource_id: str | None = None) -> KernelState:
	"""Read the kernel this server boots and the kernels its region offers for it."""
	from central.integrations.kernels import get_kernel_state

	server = get_team_server(team, resource_id)
	server.require_live()
	return get_kernel_state(server)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
@require_capability("server:power", _lt("You cannot change this server's kernel."), server="resource_id")
def change_kernel(kernel_id: str, team: str | None = None, resource_id: str | None = None) -> None:
	"""Boot another kernel. The region restarts the server at once."""
	server = get_team_server(team, resource_id)
	server.change_kernel(kernel_id)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@handle_resource_operation
@require_capability("server:view", _lt("You cannot view this server."), server="resource_id")
def get_idle_sleep(team: str | None = None, resource_id: str | None = None) -> IdleSleep:
	"""Read how long this server stays idle before it sleeps. Zero means it never sleeps."""
	server = get_team_server(team, resource_id)
	return {"sleep_after_idle_seconds": server.get_idle_sleep_seconds()}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
@require_capability(
	"server:resize",
	_lt("You can't change when this server sleeps. Ask a team admin to review your access."),
	server="resource_id",
)
def set_idle_sleep(seconds: int, team: str | None = None, resource_id: str | None = None) -> None:
	"""Turn sleep when idle on or off. Gated on `server:resize`, the capability to change a server."""
	server = get_team_server(team, resource_id)
	server.set_idle_sleep_seconds(seconds)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@handle_resource_operation
@require_capability("server:view", _lt("You cannot view this server."), server="resource_id")
def get_usage_alert_limits(team: str | None = None, resource_id: str | None = None) -> dict:
	"""Read this server's CPU, memory, and disk usage alert percentages."""
	server = get_team_server(team, resource_id)
	return server.get_usage_alert_limits()


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
@require_capability(
	"server:resize",
	_lt("You can't change this server's usage alerts. Ask a team admin to review your access."),
	server="resource_id",
)
def set_usage_alert_limits(
	limits: dict | str, team: str | None = None, resource_id: str | None = None
) -> None:
	"""Change this server's usage alert percentages. Pilot owns the values."""
	server = get_team_server(team, resource_id)
	server.set_usage_alert_limits(frappe.parse_json(limits))
