from __future__ import annotations

from collections import defaultdict
from typing import Any

import frappe
from frappe import _
from frappe.utils import now_datetime
from frappe.utils.caching import request_cache

CENTRAL_USER_ROLE = "Central User"
OPERATOR_BYPASS_ROLE = "System Manager"
STAFF_VIEWER_ROLE = "Staff Viewer"
SUPPORT_OPERATOR_ROLE = "Support Operator"
PRODUCT_OPERATOR_ROLE = "Product Operator"
MAIL_OPERATOR_ROLE = "Mail Operator"
STAFF_READ_ROLES = frozenset({STAFF_VIEWER_ROLE, SUPPORT_OPERATOR_ROLE})
# The roles that may use the Desk actions on mail records.
MAIL_ROLES = (OPERATOR_BYPASS_ROLE, MAIL_OPERATOR_ROLE)

# The revision of the capability taxonomy. Bump it with every change (see CAPABILITIES.md).
CAPABILITY_VERSION = 10

# Granting a key implies each capability in its value, because acting on a resource needs
# seeing it. Every grant is closed under these before it is checked.
CAP_IMPLICATIONS = {
	"server:create": ("server:view", "cluster:view"),
	"server:terminate": ("server:view",),
	"server:power": ("server:view",),
	"server:network": ("server:view",),
	"server:resize": ("server:view",),
	"server:snapshot": ("server:view",),
	"server:ssh-key": ("server:view",),
	"server:wireguard": ("server:view",),
	"server:console": ("server:view",),
	"service:manage": ("service:view",),
	"mail:manage": ("mail:view",),
	"support:manage": ("support:view",),
}

# The capabilities a grant can scope to one server. Every other capability is team-wide,
# so a grant scoped to a server or site never answers for it.
SERVER_CAPABILITIES = frozenset(
	{
		"server:view",
		"server:power",
		"server:network",
		"server:resize",
		"server:snapshot",
		"server:terminate",
		"server:console",
	}
)
# The scope of a team-wide grant. A scoped grant's scope is its server's name.
ALL_SERVERS = "*"
# The `Frappe-Authorization-Source` header value that marks a request signed with an API Key.
API_KEY_SOURCE = "API Key"


def expand_capabilities(caps: list[str]) -> list[str]:
	"""Close a capability list under CAP_IMPLICATIONS, preserving the original order
	and appending any implied caps (sorted) that weren't already granted."""
	have = set(caps)
	pending = list(caps)
	while pending:
		for implied in CAP_IMPLICATIONS.get(pending.pop(), ()):
			if implied not in have:
				have.add(implied)
				pending.append(implied)
	extra = sorted(have.difference(caps))

	return list(caps) + extra


def is_api_key_request() -> bool:
	request = getattr(frappe.local, "request", None)
	return bool(request) and request.headers.get("Frappe-Authorization-Source") == API_KEY_SOURCE


def is_oauth_request() -> bool:
	"""Whether an OAuth bearer token signed this request. Frappe names its client in the session."""
	return bool((frappe.session.data or {}).get("oauth_client"))


def refuse_credential_for_oauth_request() -> None:
	"""Call before a new credential is made. The credential would keep working after the user revokes the app."""
	if is_oauth_request():
		frappe.throw(
			_("A connected app can't create or replace credentials. Sign in to Frappe Cloud to do this."),
			frappe.PermissionError,
		)


def get_request_api_key(user: str):
	"""The API Key that signed this request for `user`, or None. `api_key.authenticate` sets it."""
	key = getattr(frappe.local, "api_key", None)
	if not key and is_api_key_request():
		# The auth hook did not narrow this key request, so it must not get the user's full rights.
		raise frappe.AuthenticationError
	return key if key and user == frappe.session.user else None


def user_has_operator_bypass(user: str | None = None) -> bool:
	"""The only non-team-membership bypass in Central IAM. An API Key never carries it."""
	if get_request_api_key(user or frappe.session.user):
		return False

	# Resolve before the cached call: the request cache must key on the concrete
	# user, never on a bare no-arg () that would pin the first caller's session
	# user (e.g. Administrator) onto every later caller in the same request.
	return _user_has_operator_bypass(user or frappe.session.user)


@request_cache
def _user_has_operator_bypass(user: str) -> bool:
	return OPERATOR_BYPASS_ROLE in frappe.get_roles(user)


def is_staff_read(user: str, ptype: str | None) -> bool:
	"""A Staff Viewer or a Support Operator reads every team's records in Desk. It grants no
	capability and no write on team records. The DocType permissions decide which DocTypes and
	fields it reads."""
	return ptype in ("read", "select") and not STAFF_READ_ROLES.isdisjoint(frappe.get_roles(user))


def is_mail_operator(user: str) -> bool:
	return MAIL_OPERATOR_ROLE in frappe.get_roles(user)


@request_cache
def get_support_session_teams(user: str) -> list[str]:
	"""The Active teams where `user`, a Support Operator, has a support session that is not ended
	and not expired."""
	if SUPPORT_OPERATOR_ROLE not in frappe.get_roles(user):
		return []

	session = frappe.qb.DocType("Support Session")
	team = frappe.qb.DocType("Team")
	rows = (
		frappe.qb.from_(session)
		.join(team)
		.on(team.name == session.team)
		.select(team.name)
		.distinct()
		.where(
			(session.operator == user)
			& session.ended_at.isnull()
			& (session.expires_at > now_datetime())
			& (team.status == "Active")
		)
		.orderby(team.name)
	).run(as_dict=True)

	return [row.name for row in rows]


def has_support_session(user: str, team: str) -> bool:
	return team in get_support_session_teams(user)


def has_team_console_access(user: str, team: str, statuses: tuple[str, ...] = ("Active",)) -> bool:
	"""Whether `user` may open `team` in the console: an active member, or a Support Operator in a
	support session on it. The capabilities then decide what the user sees."""
	return is_active_team_member(user, team, statuses) or has_support_session(user, team)


def get_all_capabilities() -> list[str]:
	return frappe.get_all("Capability", pluck="name", order_by="name")


def get_user_team_names(user: str, statuses: tuple[str, ...] = ("Active",)) -> list[str]:
	team = frappe.qb.DocType("Team")
	member = frappe.qb.DocType("Team Member")

	rows = (
		frappe.qb.from_(member)
		.join(team)
		.on(team.name == member.parent)
		.select(team.name)
		.distinct()
		.where(
			(member.parenttype == "Team")
			& (member.parentfield == "members")
			& (member.user == user)
			& (member.status == "Active")
			& team.status.isin(statuses)
		)
		.orderby(team.name)
	).run(as_dict=True)
	key = get_request_api_key(user)

	return [row.name for row in rows if not key or row.name == key.team]


def is_staff_team_member(user: str) -> bool:
	"""Whether `user` is an active member of a team that is marked as a staff team."""
	team = frappe.qb.DocType("Team")
	member = frappe.qb.DocType("Team Member")
	rows = (
		frappe.qb.from_(member)
		.join(team)
		.on(team.name == member.parent)
		.select(team.name)
		.where((member.user == user) & (member.status == "Active") & (team.is_staff_team == 1))
		.limit(1)
	).run()

	return bool(rows)


def is_active_team_member(user: str, team: str, statuses: tuple[str, ...] = ("Active",)) -> bool:
	"""
	Whether `user` is an active member of team `team` in one of `statuses`. A scoped
	existence check, cheaper than resolving grants or listing every team. An API Key
	request belongs only to the key's team.
	"""
	key = get_request_api_key(user)
	if key and team != key.team:
		return False

	member = frappe.qb.DocType("Team Member")
	team_doc = frappe.qb.DocType("Team")

	query = (
		frappe.qb.from_(member)
		.join(team_doc)
		.on(team_doc.name == member.parent)
		.select(member.name)
		.where(
			(member.parenttype == "Team")
			& (member.parentfield == "members")
			& (member.user == user)
			& (member.status == "Active")
			& (team_doc.name == team)
			& team_doc.status.isin(statuses)
		)
		.limit(1)
	)

	return bool(query.run())


def get_team_names_with_role(role: str, teams: list[str]) -> list[str]:
	"""The teams among `teams` where at least one member holds `role`."""
	return frappe.get_all(
		"Team Member",
		filters={"parenttype": "Team", "role": role, "parent": ("in", teams)},
		pluck="parent",
		distinct=True,
	)


def get_active_team_member_users(team: str, role: str | None = None) -> list[str]:
	"""The users with an Active membership in `team`, only those holding `role` when it is given."""
	filters = {"parenttype": "Team", "parentfield": "members", "parent": team, "status": "Active"}
	if role:
		filters["role"] = role
	return frappe.get_all(
		"Team Member",
		filters=filters,
		pluck="user",
		distinct=True,
	)


def resolve_team(user: str, team: str | None = None, statuses: tuple[str, ...] = ("Active",)) -> str:
	"""The team to act on: the one given, else the user's sole team in `statuses`. With
	zero or many teams and none specified, the caller must pick one."""
	if team:
		return team

	teams = get_user_team_names(user, statuses)
	if len(teams) != 1:
		frappe.throw(_("Specify a team."), frappe.ValidationError)

	return teams[0]


def get_user_team_names_with_capability(user: str, capability: str) -> list[str]:
	"""Teams where the user holds `capability` team-wide or on at least one server."""
	return sorted(get_allowed_servers(user, capability))


def _get_membership_capability_rows(user: str) -> list[dict[str, Any]]:
	team = frappe.qb.DocType("Team")
	member = frappe.qb.DocType("Team Member")
	team_role = frappe.qb.DocType("Team Role")
	role_capability = frappe.qb.DocType("Role Capability")
	site = frappe.qb.DocType("Site")
	server = frappe.qb.DocType("Virtual Machine")

	return (
		frappe.qb.from_(member)
		.join(team)
		.on(team.name == member.parent)
		.join(team_role)
		.on(team_role.name == member.role)
		.join(role_capability)
		.on(
			(role_capability.parent == team_role.name)
			& (role_capability.parenttype == "Team Role")
			& (role_capability.parentfield == "capabilities")
		)
		# A scoped grant counts only while its resource belongs to the team. A site is one
		# machine, so a grant on a site is a grant on its server.
		.left_join(server)
		.on(
			(member.resource_type == "Server")
			& (server.name == member.resource_name)
			& (server.team == team.name)
		)
		.left_join(site)
		.on((member.resource_type == "Site") & (site.name == member.resource_name) & (site.team == team.name))
		.select(
			team.name.as_("team"),
			member.role,
			member.resource_type,
			server.name.as_("server"),
			site.server.as_("site_server"),
			team_role.is_system,
			team_role.team.as_("role_team"),
			role_capability.capability,
		)
		.where(
			(member.parenttype == "Team")
			& (member.parentfield == "members")
			& (member.user == user)
			& (member.status == "Active")
			& (team.status == "Active")
		)
		.orderby(team.name, member.idx, role_capability.idx)
	).run(as_dict=True)


@request_cache
def resolve_user_grants(user: str) -> dict[str, list[dict[str, Any]]]:
	"""The user's grants per team: Team Member, then Team Role, then Capability.
	Cached per request, because permission checks call it once per row."""
	grants_by_team: dict[str, list[dict[str, Any]]] = defaultdict(list)

	if user_has_operator_bypass(user):
		caps = get_all_capabilities()
		for team in frappe.get_all("Team", filters={"status": "Active"}, pluck="name", order_by="name"):
			grants_by_team[team].append(
				{
					"role": OPERATOR_BYPASS_ROLE,
					"source": "operator",
					"scope": ALL_SERVERS,
					"caps": caps,
				}
			)
		return dict(grants_by_team)

	grants_by_key = {}
	for row in _get_membership_capability_rows(user):
		if not row.is_system and row.role_team != row.team:
			continue

		scope = _get_grant_scope(row)
		if scope is None:
			continue

		key = (row.team, row.role, scope)
		if key not in grants_by_key:
			grants_by_key[key] = {"role": row.role, "source": "member", "scope": scope, "caps": []}
			grants_by_team[row.team].append(grants_by_key[key])

		if row.capability not in grants_by_key[key]["caps"]:
			grants_by_key[key]["caps"].append(row.capability)

	# Close every grant under the implication rules so enforcement (`can`, the SSO
	# mint, the capability reads) always sees a self-consistent set — never
	# server:create without the server:view/cluster:view it depends on. A scoped
	# grant then keeps only the capabilities one server can carry.
	for grant in grants_by_key.values():
		caps = expand_capabilities(grant["caps"])
		if grant["scope"] != ALL_SERVERS:
			caps = [cap for cap in caps if cap in SERVER_CAPABILITIES]
		grant["caps"] = caps

	for team in get_support_session_teams(user):
		grants_by_team[team].append(get_support_session_grant())

	for row in get_support_access_servers(user):
		grants_by_team[row.team].append(get_support_access_grant(row.server))

	return _narrow_to_api_key(user, dict(grants_by_team))


def _narrow_to_api_key(user: str, grants_by_team: dict[str, list[dict[str, Any]]]):
	"""An API Key request keeps only the key's team and the capabilities its scopes grant."""
	key = get_request_api_key(user)
	if not key:
		return grants_by_team

	return {
		team: [
			{**grant, "caps": [cap for cap in grant["caps"] if cap in key.capabilities]} for grant in grants
		]
		for team, grants in grants_by_team.items()
		if team == key.team
	}


def get_support_session_grant() -> dict[str, Any]:
	"""The team-wide grant of a support session: every view capability and support, so the
	operator sees the console as the team does and raises tickets, but changes nothing."""
	caps = [cap for cap in get_all_capabilities() if cap.endswith(":view")]
	return {
		"role": SUPPORT_OPERATOR_ROLE,
		"source": "support",
		"scope": ALL_SERVERS,
		"caps": expand_capabilities([*caps, "support:manage"]),
	}


@request_cache
def get_support_access_servers(user: str) -> list[dict[str, str]]:
	"""The team, server and ticket of each server a customer lets support access now, when `user` is a
	Support Operator in their own open support session on that team."""
	if SUPPORT_OPERATOR_ROLE not in frappe.get_roles(user):
		return []

	access = frappe.qb.DocType("Support Access")
	team = frappe.qb.DocType("Team")
	machine = frappe.qb.DocType("Virtual Machine")
	session = frappe.qb.DocType("Support Session")
	now = now_datetime()
	# A server that moved to another team or was terminated takes no access with it.
	return (
		frappe.qb.from_(access)
		.join(team)
		.on(team.name == access.team)
		.join(machine)
		.on(
			(machine.name == access.server) & (machine.team == access.team) & (machine.status != "Terminated")
		)
		.join(session)
		.on(
			(session.team == access.team)
			& (session.operator == user)
			& session.ended_at.isnull()
			& (session.expires_at > now)
		)
		.select(access.team, access.server, access.ticket)
		.distinct()
		.where((access.status == "Accepted") & (access.access_allowed_till > now) & (team.status == "Active"))
	).run(as_dict=True)


def get_support_access_grant(server: str) -> dict[str, Any]:
	"""The grant of an open Support Access: console access to that server only, so support
	opens every site, Pilot and the terminal as a member with `server:console` does."""
	return {
		"role": SUPPORT_OPERATOR_ROLE,
		"source": "support_access",
		"scope": server,
		"caps": expand_capabilities(["server:console"]),
	}


def _get_grant_scope(row) -> str | None:
	"""ALL_SERVERS for a team-wide row, the server a scoped row grants on, or None when
	a scoped row names nothing this team owns, so the row grants nothing."""
	if not row.resource_type or row.resource_type == "*":
		return ALL_SERVERS
	if row.resource_type == "Server":
		return row.server or None
	if row.resource_type == "Site":
		return row.site_server or None

	return None


def clear_grants_cache() -> None:
	"""Drop the request-cached grants after a Team write, so later checks in the same request
	see the new membership."""
	cache = getattr(frappe.local, "request_cache", None)
	if cache is not None:
		cache.clear()


def can(user: str, team: str, capability: str, server: str | None = None) -> bool:
	"""Whether `user` holds `capability` in `team`.

	1. An operator always does.
	2. With no `server`, only a team-wide grant counts: this is the team-level question.
	3. With a `server`, a team-wide grant or a grant scoped to that server counts."""
	# Grants cover only Active teams and are cached per request, so an unknown team or
	# capability is False with no extra query.
	if user_has_operator_bypass(user):
		return True

	for grant in resolve_user_grants(user).get(team, []):
		if capability in grant["caps"] and grant["scope"] in (ALL_SERVERS, server):
			return True

	return False


def get_role_capabilities(roles: set[str]) -> list[str]:
	"""Every capability the given Team Roles carry."""
	if not roles:
		return []

	return frappe.get_all(
		"Role Capability",
		filters={"parenttype": "Team Role", "parent": ("in", list(roles))},
		pluck="capability",
		distinct=True,
	)


def check_can_grant(user: str, team: str, capabilities: list[str]) -> None:
	"""Refuse a grant that carries a capability `user` does not hold team-wide in `team`."""
	missing = [
		capability for capability in expand_capabilities(capabilities) if not can(user, team, capability)
	]
	if missing:
		frappe.throw(
			_(
				"You can't grant {0}, because you don't hold it. Ask a team admin to review your access."
			).format(", ".join(missing)),
			frappe.PermissionError,
		)


def can_on_any_server(user: str, team: str, capability: str) -> bool:
	"""Whether `user` holds `capability` team-wide or on at least one server of `team`.
	It gates a list, which the permission rules then narrow to the allowed servers. For a
	capability that cannot be scoped, it is the same as `can` without a server."""
	return user_has_operator_bypass(user) or team in get_allowed_servers(user, capability)


def get_allowed_servers(user: str, capability: str) -> dict[str, str | frozenset[str]]:
	"""For each team where `user` holds `capability`: ALL_SERVERS for a team-wide grant,
	else the servers that scoped grants name. Teams without the capability are left out."""
	allowed: dict[str, str | frozenset[str]] = {}
	for team, team_grants in resolve_user_grants(user).items():
		scopes = {grant["scope"] for grant in team_grants if capability in grant["caps"]}
		if ALL_SERVERS in scopes:
			allowed[team] = ALL_SERVERS
		elif scopes:
			allowed[team] = frozenset(scopes)

	return allowed


def get_capability_gate(capability_field, server_field, team: str, user: str):
	"""A query builder condition for the team rows `user` may see. A row with no required
	capability is visible to every member. A team-wide grant sees a row it has the
	capability for. A grant scoped to servers sees a row only about one of those servers."""
	gate = capability_field.isnull() | (capability_field == "")
	capabilities = {cap for grant in resolve_user_grants(user).get(team, []) for cap in grant["caps"]}
	for capability in sorted(capabilities):
		servers = get_allowed_servers(user, capability)[team]
		if servers == ALL_SERVERS:
			gate = gate | (capability_field == capability)
		else:
			gate = gate | ((capability_field == capability) & server_field.isin(sorted(servers)))

	return gate


def is_support_access_approver(user: str | None, team: str, server: str) -> bool:
	"""Whether `user` may allow support to access `server`.
	1. An Active member of the Active `team`. The operator bypass or a support session alone does not count.
	2. Who holds `server:console` on `server`, because support opens every site, Pilot and the terminal."""
	return (
		bool(user)
		and team in _get_active_member_team_names(user)
		and can(user, team, "server:console", server=server)
	)


@request_cache
def _get_active_member_team_names(user: str) -> frozenset[str]:
	return frozenset(get_user_team_names(user))


def get_server_capabilities(user: str, team: str, server: str) -> list[str]:
	"""The capabilities `user` holds on one server, for the console's buttons."""
	return sorted(cap for cap in SERVER_CAPABILITIES if can(user, team, cap, server=server))


def get_effective_permissions(user: str, team: str | None = None) -> dict[str, Any]:
	grants = resolve_user_grants(user)
	if team:
		grants = {team: grants.get(team, [])}

	effective = {}
	for team_name, team_grants in grants.items():
		caps = sorted({cap for grant in team_grants for cap in grant.get("caps", [])})
		effective[team_name] = {"caps": caps, "grants": team_grants}

	return {"user": user, "teams": effective}
