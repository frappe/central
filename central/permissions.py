import frappe
from frappe import _
from frappe.realtime import has_permission as has_realtime_permission
from frappe.utils import get_email_address

from central.iam import (
	ALL_SERVERS,
	SUPPORT_OPERATOR_ROLE,
	can,
	can_on_any_server,
	get_allowed_servers,
	get_support_session_teams,
	get_user_team_names,
	get_user_team_names_with_capability,
	has_support_session,
	is_active_team_member,
	is_mail_operator,
	is_staff_read,
	user_has_operator_bypass,
)

MUTATING_PERMISSION_TYPES = {"create", "write", "delete", "submit", "cancel", "amend"}


def _team_filter(user: str) -> str:
	teams = get_user_team_names(user)
	if not teams:
		return "1 = 0"

	return f"`tabTeam`.`name` in ({_escape_values(teams)})"


def team_query_conditions(user: str | None = None) -> str:
	"""1. An operator sees every team.
	2. A Staff Viewer or a Support Operator sees every team.
	3. A user sees each team they are an active member of, and no other."""
	user = user or frappe.session.user
	if user_has_operator_bypass(user) or is_staff_read(user, "read"):
		return ""

	return _team_filter(user)


def team_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. An operator may do anything.
	2. A Staff Viewer or a Support Operator may read every team.
	3. Create: a new team may hold only its creator, as Owner. Others join by invitation.
	4. Write: `team:edit` or `team:manage_members`.
	5. Delete: `team:delete`.
	6. Read: an active member."""
	user = user or frappe.session.user
	if user_has_operator_bypass(user) or is_staff_read(user, ptype):
		return True
	if ptype == "create":
		return all(member.user == user and member.role == "Owner" for member in doc.members)
	if ptype == "write":
		return can(user, doc.name, "team:edit") or can(user, doc.name, "team:manage_members")
	if ptype == "delete":
		return can(user, doc.name, "team:delete")

	return doc.name in get_user_team_names(user)


def team_role_query_conditions(user: str | None = None) -> str:
	"""1. An operator sees every role.
	2. A user sees the system roles.
	3. A user sees the custom roles of each team they are a member of."""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return ""

	teams = get_user_team_names(user)
	if not teams:
		return "`tabTeam Role`.`is_system` = 1"

	return f"(`tabTeam Role`.`is_system` = 1 or `tabTeam Role`.`team` in ({_escape_values(teams)}))"


def team_role_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. An operator may do anything.
	2. A system role is allowed to everyone.
	3. A custom role is allowed to members of its team. Writes go through the API, which
	   checks `team:manage_members`, and the DocType grants customers no write."""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return True

	return bool(doc.is_system) or doc.team in get_user_team_names(user)


def team_invitation_query_conditions(user: str | None = None) -> str:
	"""1. An operator sees every invitation.
	2. A user sees invitations addressed to their email.
	3. A user sees the invitations of each team where they hold `team:manage_members`."""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return ""

	conditions = [f"`tabTeam Invitation`.`email` = {frappe.db.escape(get_email_address(user))}"]
	teams = get_user_team_names_with_capability(user, "team:manage_members")
	if teams:
		conditions.append(f"`tabTeam Invitation`.`team` in ({_escape_values(teams)})")

	return f"({' or '.join(conditions)})"


def team_invitation_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. An operator may do anything.
	2. Create: `team:manage_members` on the team.
	3. Anything else: the invitee, or `team:manage_members` on the team."""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return True
	if ptype == "create":
		return can(user, doc.team, "team:manage_members")

	return doc.email == get_email_address(user) or can(user, doc.team, "team:manage_members")


def server_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every server.
	2. A Staff Viewer or a Support Operator sees every server.
	3. A user sees every server of a team where the user holds server:view team-wide.
	4. A user sees each server that a scoped grant with server:view names.
	5. A user without such a grant sees no server."""
	return _staff_readable_query_conditions("Virtual Machine", "name", user)


def server_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. A Staff Viewer or a Support Operator may read every server.
	3. Read needs server:view team-wide or on this server.
	4. Create, write, and delete are denied. Customers change servers through the API."""
	return is_staff_read(user or frappe.session.user, ptype) or _server_scoped_has_permission(
		doc, "name", user, ptype
	)


def team_ssh_key_query_conditions(user: str | None = None) -> str:
	"""1. Operators see all keys.
	2. Users see keys in teams where they can view servers.
	3. Other users see no keys.
	"""
	return _team_field_query_conditions("Team SSH Key", "server:view", user)


def team_ssh_key_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. Operators may manage every key.
	2. A key without a team gives no access.
	3. Reading needs server:view on any server of the team.
	4. Creating needs team-wide server:ssh-key.
	5. Changing or deleting needs team-wide server:ssh-key, and the user created the key or
	   holds team:manage_members.
	"""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return True
	if not doc.team:
		return False
	if ptype not in MUTATING_PERMISSION_TYPES:
		return can_on_any_server(user, doc.team, "server:view")
	if not can(user, doc.team, "server:ssh-key"):
		return False

	return ptype == "create" or doc.owner == user or can(user, doc.team, "team:manage_members")


def firewall_ruleset_query_conditions(user: str | None = None) -> str:
	"""1. Operators see all rulesets.
	2. Users see rulesets in teams where they can view servers.
	3. Other users see no rulesets.
	"""
	return _team_field_query_conditions("Firewall Ruleset", "server:view", user)


def firewall_ruleset_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. Operators may manage rulesets.
	2. A user who can view a server of the team may read its rulesets.
	3. A user with team-wide server:network may create, change, or remove rulesets. A grant
	   on one server does not count, because a ruleset changes every server that uses it.
	"""
	user = user or frappe.session.user
	if ptype in MUTATING_PERMISSION_TYPES or user_has_operator_bypass(user):
		return _team_field_has_permission(doc, (), ("server:network",), user, ptype)

	return bool(doc.team) and can_on_any_server(user, doc.team, "server:view")


def wireguard_device_query_conditions(user: str | None = None) -> str:
	"""1. Operators see all devices.
	2. Users see devices in teams where they hold server:wireguard.
	3. Other users see no devices.
	"""
	return _team_field_query_conditions("WireGuard Device", "server:wireguard", user)


def wireguard_device_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. Operators may manage devices.
	2. Members with team-wide server:wireguard may read and add devices and remove their own.
	3. Members with team:manage_members may also remove any device of the team.
	4. Only operators may change a device after it is added.
	"""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return True
	if not doc.team or not can(user, doc.team, "server:wireguard") or ptype == "write":
		return False

	return ptype != "delete" or doc.added_by == user or can(user, doc.team, "team:manage_members")


def resource_action_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every action.
	2. A Staff Viewer or a Support Operator sees every action.
	3. A user sees the actions of a team where the user holds server:view team-wide.
	4. A user sees the actions on each server that a scoped grant names. A creation has
	   no server yet, so only a team-wide grant sees it."""
	return _staff_readable_query_conditions("Resource Action", "server", user)


def resource_action_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. Operators can manage action records.
	2. A Staff Viewer or a Support Operator may read every action.
	3. Customers can read an action with server:view team-wide or on its server.
	4. Customers cannot create or change action records directly.
	"""
	return is_staff_read(user or frappe.session.user, ptype) or _server_scoped_has_permission(
		doc, "server", user, ptype
	)


def site_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every site.
	2. A Staff Viewer or a Support Operator sees every site.
	3. A user sees the sites of a team where the user holds server:view team-wide.
	4. A user sees the site on each server that a scoped grant names."""
	return _staff_readable_query_conditions("Site", "server", user)


def site_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. A Staff Viewer or a Support Operator may read every site.
	3. Read needs server:view team-wide or on the site's server.
	4. Create, write, and delete are denied. Customers change sites through the API."""
	return is_staff_read(user or frappe.session.user, ptype) or _server_scoped_has_permission(
		doc, "server", user, ptype
	)


def site_domain_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every route.
	2. A Staff Viewer or a Support Operator sees every route.
	3. A user sees the routes of each team where the user holds server:view team-wide.
	4. A user sees the routes of each server that a scoped grant names.
	5. A user without such a grant sees no route."""
	return _staff_readable_query_conditions("Site Domain", "server", user)


def site_domain_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. A Staff Viewer or a Support Operator may read every route.
	3. A route without a team is denied.
	4. Read needs server:view team-wide or on the route's server.
	5. Create, write, and delete are denied, because a route changes the regional proxy."""
	return is_staff_read(user or frappe.session.user, ptype) or _server_scoped_has_permission(
		doc, "server", user, ptype
	)


def deploy_app_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every app.
	2. A user sees the apps of each team where the user holds app:view.
	3. A user without it sees no app."""
	return _team_field_query_conditions("Deploy App", "app:view", user)


def deploy_app_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. An app without a team is denied.
	3. Read needs app:view on the app's team.
	4. Create, write, and delete are denied, because only the deploy API and its pipeline change an app."""
	return _team_field_has_permission(doc, ("app:view",), (), user, ptype)


def deploy_request_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every deploy.
	2. A user sees the deploys of each team where the user holds app:view.
	3. A user without it sees no deploy."""
	return _team_field_query_conditions("Deploy Request", "app:view", user)


def deploy_request_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. A deploy without a team is denied.
	3. Read needs app:view on the deploy's team.
	4. Create, write, and delete are denied, because only a push and the deploy pipeline change a deploy."""
	return _team_field_has_permission(doc, ("app:view",), (), user, ptype)


def vm_snapshot_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every snapshot.
	2. A Staff Viewer or a Support Operator sees every snapshot.
	3. A user sees the snapshots of each team where the user holds server:view team-wide.
	4. A user sees the snapshots of each server that a scoped grant names.
	5. A user without such a grant sees no snapshot."""
	return _staff_readable_query_conditions("VM Snapshot", "server", user)


def vm_snapshot_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. A Staff Viewer or a Support Operator may read every snapshot.
	3. A snapshot without a team is denied.
	4. Read needs server:view team-wide or on the snapshot's server.
	5. Create, write, and delete are denied. Customers change snapshots through the API,
	   which checks server:snapshot."""
	return is_staff_read(user or frappe.session.user, ptype) or _server_scoped_has_permission(
		doc, "server", user, ptype
	)


def _user_notification_setting_query_conditions(doctype: str, user: str | None = None) -> str:
	"""A user sees only their own notification settings; operators see all."""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return ""

	return f"`tab{doctype}`.`user` = {frappe.db.escape(user)}"


def _is_user_notification_setting_owned(doc, user: str | None = None) -> bool:
	"""A user can act only on their own setting in a team they belong to."""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return True

	return doc.user == user and bool(doc.team) and is_active_team_member(user, doc.team)


def user_notification_preference_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every preference.
	2. A user sees only preferences owned by that user.
	"""
	return _user_notification_setting_query_conditions("User Notification Preference", user)


def user_notification_preference_has_permission(
	doc, user: str | None = None, ptype: str | None = None, **kwargs
) -> bool:
	"""1. A System Manager has every permission.
	2. A user can act only on that user's row.
	3. The user must be an active member of the row's team.
	"""
	return _is_user_notification_setting_owned(doc, user)


def api_key_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every API key.
	2. A user sees only their own keys.
	"""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return ""

	return f"`tabAPI Key`.`user` = {frappe.db.escape(user)}"


def api_key_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. A user acts only on their own keys.
	"""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return True

	return doc.user == user


def notification_digest_setting_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every digest setting.
	2. A user sees only the digest setting owned by that user.
	"""
	return _user_notification_setting_query_conditions("Notification Digest Setting", user)


def has_notification_digest_setting_permission(
	doc, user: str | None = None, ptype: str | None = None, **kwargs
) -> bool:
	"""1. A System Manager has every permission.
	2. A user can act only on that user's digest setting.
	3. The user must be an active member of the setting's team.
	"""
	return _is_user_notification_setting_owned(doc, user)


def pilot_credential_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every credential.
	2. All other users see no credential because it contains authentication state.
	"""
	return _operator_only_query_conditions(user)


def pilot_credential_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. All other users have no direct permission because Pilot uses token authentication.
	"""
	return user_has_operator_bypass(user or frappe.session.user)


def team_notification_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every stored notification.
	2. Customers use the capability-filtered notification feed and cannot query records directly.
	"""
	return _operator_only_query_conditions(user)


def team_notification_has_permission(
	doc, user: str | None = None, ptype: str | None = None, **kwargs
) -> bool:
	"""1. A System Manager has every permission.
	2. Customers have no direct document permission because the feed applies recipient policy.
	"""
	return user_has_operator_bypass(user or frappe.session.user)


def activity_event_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every event.
	2. A Support Operator sees the events of each team where they have an open support session.
	3. Customers read the activity API, which applies each event's capability and server.
	"""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return ""

	teams = get_support_session_teams(user)
	if not teams:
		return "1 = 0"

	return f"`tabActivity Event`.`team` in ({_escape_values(teams)})"


def activity_event_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. A Support Operator may read an event of a team where they have an open support session.
	3. Customers have no direct document permission because the activity API applies capabilities.
	"""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return True
	if ptype in MUTATING_PERMISSION_TYPES or not doc.team:
		return False

	return has_support_session(user, doc.team)


def support_session_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every session.
	2. Any other user sees only the sessions where they are the operator. Only a Support Operator
	   has sessions and read permission on the DocType.
	"""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return ""

	return f"`tabSupport Session`.`operator` = {frappe.db.escape(user)}"


def support_session_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. Any other user may read a session where they are the operator.
	3. Any other user may not create or change a session. `SupportSession.start` and `end` write them.
	"""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return True

	return ptype not in MUTATING_PERMISSION_TYPES and doc.operator == user


def support_access_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager or a Support Operator sees every support access.
	2. A member sees the access of each team where they hold `server:view` team-wide.
	3. A member sees the access of each server that a scoped grant names.
	"""
	user = user or frappe.session.user
	if SUPPORT_OPERATOR_ROLE in frappe.get_roles(user):
		return ""

	return _server_scoped_query_conditions("Support Access", "server", user)


def support_access_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. A Support Operator may read every support access.
	3. A member may read the access with `server:view` team-wide or on the access's server.
	4. Nobody else may change one. `SupportAccess` writes them.
	"""
	user = user or frappe.session.user
	if ptype not in MUTATING_PERMISSION_TYPES and SUPPORT_OPERATOR_ROLE in frappe.get_roles(user):
		return True

	return _server_scoped_has_permission(doc, "server", user, ptype)


def team_service_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every service record.
	2. Customers use the service API, which redacts credentials and applies service capabilities.
	"""
	return _operator_only_query_conditions(user)


def team_service_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. Customers have no direct permission because the record contains service credentials.
	"""
	return user_has_operator_bypass(user or frappe.session.user)


def team_mail_tenant_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager or a Mail Operator sees every Mail Tenant.
	2. Customers use the mail API, which leaves the tenant secret out and applies mail capabilities.
	"""
	user = user or frappe.session.user
	return "" if is_mail_operator(user) else _operator_only_query_conditions(user)


def team_mail_tenant_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. A Mail Operator may read every Mail Tenant.
	3. Customers have no direct permission because the record holds the tenant secret.
	"""
	user = user or frappe.session.user
	return user_has_operator_bypass(user) or (ptype in ("read", "select") and is_mail_operator(user))


def billing_record_query_conditions(user: str | None = None) -> str:
	"""1. A System Manager sees every billing record.
	2. A Staff Viewer or a Support Operator sees every record of a DocType it may read.
	3. Everyone else sees none: customers reach billing data only through the billing API,
	   which checks billing:view or billing:manage on the record's team."""
	user = user or frappe.session.user
	return "" if is_staff_read(user, "read") else _operator_only_query_conditions(user)


def billing_record_has_permission(doc, user: str | None = None, ptype: str | None = None, **kwargs) -> bool:
	"""1. A System Manager has every permission.
	2. A Staff Viewer or a Support Operator may read a record of a DocType it may read.
	3. Everyone else has none on the record itself; the billing API serves them."""
	user = user or frappe.session.user
	return user_has_operator_bypass(user) or is_staff_read(user, ptype)


@frappe.whitelist(allow_guest=True, methods=["GET"], rate_limit=None)  # nosemgrep -- same surface as frappe.realtime.has_permission  # fmt: skip
def realtime_has_permission(doctype: str, name: str) -> bool:
	"""1. A doctype room of a team-scoped DocType is for operators only: it carries every team's changes.
	2. Everything else follows Frappe's own check."""
	is_team_scoped = doctype in frappe.get_hooks("has_permission")
	if not name and is_team_scoped and not user_has_operator_bypass(frappe.session.user):
		frappe.throw(_("Not permitted"), frappe.PermissionError)

	return has_realtime_permission(doctype, name)


def _operator_only_query_conditions(user: str | None = None) -> str:
	return "" if user_has_operator_bypass(user or frappe.session.user) else "1 = 0"


def _team_field_query_conditions(doctype: str, capability: str, user: str | None = None) -> str:
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return ""

	teams = get_user_team_names_with_capability(user, capability)
	if not teams:
		return "1 = 0"

	return f"`tab{doctype}`.`team` in ({_escape_values(teams)})"


def _team_field_has_permission(
	doc,
	read_capabilities: tuple[str, ...],
	write_capabilities: tuple[str, ...],
	user: str | None = None,
	ptype: str | None = None,
) -> bool:
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return True

	team = getattr(doc, "team", None)
	if not team:
		return False

	if ptype in MUTATING_PERMISSION_TYPES:
		return _can_any(user, team, write_capabilities)

	return _can_any(user, team, read_capabilities)


def _can_any(user: str, team: str, capabilities: tuple[str, ...]) -> bool:
	return any(can(user, team, capability) for capability in capabilities)


def _staff_readable_query_conditions(doctype: str, server_field: str, user: str | None = None) -> str:
	user = user or frappe.session.user
	if is_staff_read(user, "read"):
		return ""

	return _server_scoped_query_conditions(doctype, server_field, user)


def _server_scoped_query_conditions(doctype: str, server_field: str, user: str | None = None) -> str:
	"""Rows of teams where the user views every server, plus rows on each scoped server."""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return ""

	allowed = get_allowed_servers(user, "server:view")
	table = f"`tab{doctype}`"
	clauses = []
	wide_teams = [team for team, servers in allowed.items() if servers == ALL_SERVERS]
	if wide_teams:
		clauses.append(f"{table}.`team` in ({_escape_values(wide_teams)})")
	for team, servers in allowed.items():
		if servers != ALL_SERVERS:
			clauses.append(
				f"({table}.`team` = {frappe.db.escape(team)} and {table}.`{server_field}` in ({_escape_values(servers)}))"
			)

	return f"({' or '.join(clauses)})" if clauses else "1 = 0"


def _server_scoped_has_permission(doc, server_field: str, user: str | None, ptype: str | None) -> bool:
	"""Read with server:view on the record's server; every write is denied to customers."""
	user = user or frappe.session.user
	if user_has_operator_bypass(user):
		return True

	team = getattr(doc, "team", None)
	if not team or ptype in MUTATING_PERMISSION_TYPES:
		return False

	return can(user, team, "server:view", server=doc.get(server_field) or None)


def _escape_values(values) -> str:
	"""A comma-separated list of SQL-escaped values for an `in (...)` condition."""
	return ", ".join(frappe.db.escape(value) for value in sorted(values))
