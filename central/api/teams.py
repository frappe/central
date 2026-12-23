from typing import Any

import frappe
from frappe import _
from frappe.query_builder import Order
from frappe.rate_limiter import rate_limit
from frappe.utils.translations import _lt

from central.api.models.teams import (
	AcceptInvitationResponse,
	ArchiveChecks,
	ArchiveTeamResponse,
	CapabilityInfo,
	CustomRole,
	DeclineInvitationResponse,
	DeleteCustomRoleResponse,
	InvitationRow,
	LeaveTeamResponse,
	RemoveTeamMemberResponse,
	ResendInvitationResponse,
	RevokeInvitationResponse,
	SentInvitation,
	SetCompassActionsResponse,
	SetOnboardingStepResponse,
	SetTeamLogoResponse,
	SetTeamMemberRolesResponse,
	SetTeamMemberStatusResponse,
	TeamMember,
	TeamName,
	TeamRole,
	TransferTeamOwnershipResponse,
)
from central.iam import check_can_grant, expand_capabilities, get_all_capabilities
from central.identity.doctype.support_session.support_session import SupportSession
from central.identity.doctype.team.archive import get_archive_checks, get_credit_balances
from central.identity.doctype.team.team import Team
from central.identity.doctype.team_invitation.team_invitation import get_invitation_by_token
from central.utils.guards import require_capability, require_team_member


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_team_member
def list_team_members(team: str) -> list[TeamMember]:
	"""Roster of the team the caller belongs to (user, full name, email, role grants, status,
	owner flag) — one entry per user, folding their Team Member rows into a `roles` list."""
	doc = frappe.get_doc("Team", team)
	users = {
		u.name: u
		for u in frappe.get_all(
			"User",
			filters={"name": ["in", [m.user for m in doc.members]]},
			fields=["name", "full_name", "email", "user_image"],
		)
	}

	roster: dict[str, dict[str, Any]] = {}
	for m in doc.members:
		entry = roster.get(m.user)
		if entry is None:
			user = users.get(m.user)
			entry = {
				"user": m.user,
				"full_name": (user and user.full_name) or m.user,
				"email": user and user.email,
				"user_image": user and user.user_image,
				"roles": [],
				"status": m.status,
				"is_owner": m.user == doc.owner_user,
			}
			roster[m.user] = entry
		entry["roles"].append(
			{"role": m.role, "resource_type": m.resource_type, "resource_name": m.resource_name}
		)

	return list(roster.values())


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_team_member
def list_team_roles(team: str) -> list[TeamRole]:
	"""System roles plus this team's custom roles, each with its capabilities —
	one join (Team Role ⟕ Role Capability), grouped in order (system roles first)."""
	role = frappe.qb.DocType("Team Role")
	role_capability = frappe.qb.DocType("Role Capability")

	rows = (
		frappe.qb.from_(role)
		.left_join(role_capability)
		.on(
			(role_capability.parent == role.name)
			& (role_capability.parenttype == "Team Role")
			& (role_capability.parentfield == "capabilities")
		)
		.select(role.name, role.role_name, role.is_system, role.team, role_capability.capability)
		.where((role.is_system == 1) | ((role.team == team) & (role.is_system == 0)))
		.orderby(role.is_system, order=Order.desc)
		.orderby(role.role_name)
		.orderby(role_capability.idx)
	).run(as_dict=True)

	# Fold the joined rows into one entry per role (dict keeps the system-first query order).
	roles: dict[str, dict[str, Any]] = {}
	for row in rows:
		entry = roles.get(row.name)
		if entry is None:
			entry = {
				"name": row.name,
				"role_name": row.role_name,
				"is_system": bool(row.is_system),
				"team": row.team,
				"capabilities": [],
			}
			roles[row.name] = entry
		if row.capability:
			entry["capabilities"].append(row.capability)

	return list(roles.values())


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability(
	"team:manage_members",
	_lt("You can't see this team's invitations. Ask a team admin to review your access."),
)
def list_team_invitations(team: str) -> list[InvitationRow]:
	"""The team's invitations, newest first. The join token stays on the server."""
	return frappe.get_list(
		"Team Invitation",
		filters={"team": team},
		fields=[
			"name",
			"email",
			"role",
			"resource_type",
			"resource_name",
			"status",
			"invited_by",
			"expires_on",
			"accepted_by",
			"accepted_at",
			"creation",
		],
		order_by="creation desc",
		limit=1000,
	)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
def list_capabilities() -> list[CapabilityInfo]:
	"""Every capability, for the role builder."""
	return frappe.get_list(
		"Capability", fields=["name", "plane", "resource", "description"], order_by="name asc"
	)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def create_team(team_name: str) -> TeamName:
	"""Create a new team owned by the caller, with the caller as its active Owner."""
	team = Team.create_for_current_user(team_name)
	return {"name": team.name, "team_name": team.team_name}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def set_onboarding_step(team: str, step: str, status: str) -> SetOnboardingStepResponse:
	"""Record that the owner finished or skipped one onboarding step. Owner only."""
	frappe.get_doc("Team", team).set_onboarding_step(step, status)
	return {"step": step, "status": status}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("team:edit", _lt("You can't rename this team. Ask a team admin to review your access."))
def rename_team(team: str, team_name: str) -> TeamName:
	"""Rename a team. Team.validate re-checks team:edit on save."""
	doc = frappe.get_doc("Team", team)
	doc.team_name = team_name
	doc.save()

	return {"name": doc.name, "team_name": doc.team_name}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability(
	"team:edit", _lt("You can't change this team's logo. Ask a team admin to review your access.")
)
def set_team_logo(team: str, file_url: str | None = None) -> SetTeamLogoResponse:
	"""Set the team logo to an uploaded image, or clear it. Team.validate re-checks team:edit."""
	doc = frappe.get_doc("Team", team)
	doc.team_logo = file_url or None
	doc.save()

	return {"team_logo": doc.team_logo}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability(
	"team:compass-actions",
	_lt("Only the team owner can turn changes by Compass on or off."),
)
def set_compass_actions(team: str, enabled: bool) -> SetCompassActionsResponse:
	"""Let Compass make approved changes for this team, or stop it. Owner only."""
	doc = frappe.get_doc("Team", team)
	doc.compass_actions = frappe.utils.cint(enabled)
	doc.save()

	return {"compass_actions": bool(doc.compass_actions)}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_team_member
def transfer_team_ownership(team: str, user: str) -> TransferTeamOwnershipResponse:
	"""Hand the Owner role to another active member. Current-owner only."""
	frappe.get_doc("Team", team).transfer_ownership(user)
	return {"team": team, "owner": user}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("team:delete", _lt("Only the team owner can archive this team."))
def get_team_archive_checks(team: str) -> ArchiveChecks:
	"""What still stops the team from being archived, and the credit that archiving forfeits."""
	return {"checks": get_archive_checks(team), "credit_balances": get_credit_balances(team)}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("team:delete", _lt("Only the team owner can archive this team."))
def archive_team(team: str) -> ArchiveTeamResponse:
	frappe.get_doc("Team", team).archive()
	return {"team": team, "archived": True}


@frappe.whitelist(methods=["POST"])
def restore_team(team: str) -> dict[str, Any]:
	"""Operator action: open an archived team again."""
	frappe.get_doc("Team", team).restore()
	return {"team": team, "restored": True}


@frappe.whitelist(methods=["POST"])
def suspend_team(team: str, reason: str) -> dict[str, Any]:
	"""Operator action: suspend the team, for example for abuse."""
	frappe.get_doc("Team", team).suspend(reason)
	return {"team": team, "status": "Suspended"}


@frappe.whitelist(methods=["POST"])
def unsuspend_team(team: str) -> dict[str, Any]:
	"""Operator action: give the team's members access again."""
	frappe.get_doc("Team", team).unsuspend()
	return {"team": team, "status": "Active"}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def impersonate_team_owner(team: str, reason: str, notify_owner: bool | int = 1) -> dict[str, str]:
	"""Operator action: the console address that opens as this team."""
	url = frappe.get_doc("Team", team).get_impersonation_url(reason, bool(frappe.utils.cint(notify_owner)))
	return {"url": url}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def end_support_session(team: str) -> dict[str, Any]:
	"""End the caller's open support session on the team. Nothing happens when there is none."""
	SupportSession.end_open_sessions(frappe.session.user, team)
	return {"team": team, "ended": True}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def invite_team_member(
	team: str,
	email: str | None = None,
	role: str | None = None,
	resource_type: str = "*",
	resource_name: str | None = None,
	invitations: list[dict] | None = None,
) -> str | list[SentInvitation]:
	"""Invite one person, or up to 10 with `invitations` (rows of email, role, resource_type,
	resource_name). Rows return one result each: the invitation name or the refusal."""
	doc = frappe.get_doc("Team", team)
	if invitations is not None:
		return doc.invite_members(invitations)
	if not email or not role:
		frappe.throw(_("Email and role are required."))

	return doc.invite_member(email, role, resource_type=resource_type or "*", resource_name=resource_name)


# nosemgrep: guest-whitelisted-method -- the random emailed token is the key, and the IP rate limit applies.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=30, seconds=60, methods="GET")
def get_invitation(token: str) -> dict[str, Any]:
	"""The invitation behind an emailed join link."""
	return get_invitation_by_token(token).get_summary()


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def resend_invitation(invitation: str) -> ResendInvitationResponse:
	return frappe.get_doc("Team Invitation", invitation).resend()


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def revoke_invitation(invitation: str) -> RevokeInvitationResponse:
	revoked = frappe.get_doc("Team Invitation", invitation).revoke()
	return {"invitation": invitation, "revoked": revoked}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def accept_invitation(invitation: str) -> AcceptInvitationResponse:
	return frappe.get_doc("Team Invitation", invitation).accept()


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def decline_invitation(invitation: str) -> DeclineInvitationResponse:
	declined = frappe.get_doc("Team Invitation", invitation).decline()
	return {"invitation": invitation, "declined": declined}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def set_team_member_roles(team: str, user: str, roles: list[dict] | str) -> SetTeamMemberRolesResponse:
	roles = frappe.parse_json(roles)
	frappe.get_doc("Team", team).set_member_roles(user, roles)

	return {"team": team, "user": user, "roles": roles}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def set_team_member_status(team: str, user: str, status: str) -> SetTeamMemberStatusResponse:
	frappe.get_doc("Team", team).set_member_status(user, status)
	return {"team": team, "user": user, "status": status}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def remove_team_member(team: str, user: str) -> RemoveTeamMemberResponse:
	frappe.get_doc("Team", team).remove_member(user)
	return {"team": team, "user": user, "removed": True}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_team_member
def leave_team(team: str) -> LeaveTeamResponse:
	frappe.get_doc("Team", team).leave()
	return {"team": team, "left": True}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability(
	"team:manage_members",
	_lt("You can't manage roles for this team. Ask a team admin to review your access."),
)
def create_custom_role(team: str, role_name: str, capabilities: list | str) -> CustomRole:
	"""Create a team-scoped custom Team Role granting exactly `capabilities`."""
	capabilities = frappe.parse_json(capabilities)  # the console posts a JSON-encoded array
	valid = set(get_all_capabilities())
	picked = [c for c in dict.fromkeys(capabilities) if c in valid]
	if not picked:
		frappe.throw(_("Pick at least one capability."), frappe.ValidationError)

	# Persist the implied dependencies too (e.g. server:create pulls in server:view +
	# cluster:view), so the saved role is usable and matches what enforcement grants.
	granted = [c for c in expand_capabilities(picked) if c in valid]
	# A role cannot carry more than its creator holds, or it would hand out what they lack.
	check_can_grant(frappe.session.user, team, granted)

	rows = [{"capability": c} for c in granted]
	# Authorized by the decorator; Team Role grants create only to System Manager, so bypass doc perms.
	role = frappe.get_doc(
		{
			"doctype": "Team Role",
			"role_name": role_name,
			"is_system": 0,
			"team": team,
			"capabilities": rows,
		}
	).insert(ignore_permissions=True)

	return {"role": role.name, "role_name": role.role_name}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def delete_custom_role(role: str) -> DeleteCustomRoleResponse:
	"""Delete a team-scoped custom role through its controller rules."""
	doc = frappe.get_doc("Team Role", role)
	# TeamRole.on_trash enforces customer authorization because DocType RBAC is operator-only.
	doc.delete(ignore_permissions=True)

	return {"role": role, "deleted": True}
