from typing import Any

import frappe
from frappe import _
from frappe.query_builder import Order
from frappe.query_builder.functions import Count
from frappe.rate_limiter import rate_limit
from frappe.utils import escape_html, get_email_address

from central.api.models.teams import (
	CreateAPIKeyResponse,
	ListAPIKeysResponse,
	Profile,
	ReceivedInvitation,
	SetProfilePhotoResponse,
	TeamSummary,
	UpdateProfileResponse,
)
from central.iam import (
	get_all_capabilities,
	get_request_api_key,
	get_support_access_servers,
	has_support_session,
	resolve_user_grants,
	user_has_operator_bypass,
)
from central.identity.account_deletion import OPEN_STATUSES, get_open_request, get_owned_teams
from central.identity.doctype.api_key.api_key import EXPIRY_DAYS, get_expiry
from central.identity.doctype.api_key.api_key import SCOPES as API_KEY_SCOPES
from central.utils.guards import public_api


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@public_api
def my_capabilities(team: str | None = None) -> list[str]:
	"""The capabilities the session user holds on a team, or on any team when none is given.
	A server capability is listed when the user holds it on any server; each server row
	carries its own list."""
	user = frappe.session.user
	# Operators bypass team membership everywhere in Central IAM, so the console
	# must reflect that — else its gates hide screens the API would happily serve.
	if user_has_operator_bypass(user):
		return get_all_capabilities()
	grants = resolve_user_grants(user)
	team_grants = grants.get(team, []) if team else [g for gs in grants.values() for g in gs]

	return sorted({cap for grant in team_grants for cap in grant.get("caps", [])})


def _key_team_rows(rows: list, user: str) -> list:
	"""A key acts on one team, so it must not reveal the user's other teams."""
	key = get_request_api_key(user)
	return [row for row in rows if row.name == key.team] if key else rows


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@public_api
def my_teams(view_as: str | None = None) -> list[TeamSummary]:
	"""Teams the signed-in user can switch between in the console — the teams they
	are an active member of, each with a display label, the owner email, the
	caller's own role, how many people are in it, when it was created, and the
	onboarding steps the caller still has to answer as its owner. A suspended team is listed with
	its `status`, so the console can say why it cannot open it.

	An operator who impersonates a team owner passes `view_as`, and that team is added
	with `is_impersonated` set. A Support Operator gets it only during a support session,
	with `is_read_only` set."""
	user = frappe.session.user

	team = frappe.qb.DocType("Team")
	member = frappe.qb.DocType("Team Member")
	owner = frappe.qb.DocType("User")

	rows = (
		frappe.qb.from_(member)
		.join(team)
		.on(team.name == member.parent)
		.left_join(owner)
		.on(owner.name == team.owner_user)
		.select(
			team.name,
			team.team_name,
			team.team_logo,
			team.allow_in_app_billing,
			team.owner_user,
			owner.email.as_("owner_email"),
			team.creation,
			team.status,
			member.role,
		)
		.where(
			(member.parenttype == "Team")
			& (member.parentfield == "members")
			& (member.user == user)
			& (member.status == "Active")
			& team.status.isin(("Active", "Suspended"))
		)
		.orderby(team.team_name)
	).run(as_dict=True)

	rows = _key_team_rows(rows, user)

	# One row per role grant, so a member holding two roles in a team lands here
	# twice. Fold to one entry per team, keeping the strongest role.
	teams: dict[str, dict[str, Any]] = {}
	for r in rows:
		entry = teams.setdefault(
			r.name,
			{
				"name": r.name,
				"label": r.team_name or r.owner_user or r.name,
				"logo": r.team_logo,
				"allow_in_app_billing": bool(r.allow_in_app_billing),
				"owner": r.owner_user,
				"owner_email": r.owner_email,
				"role": r.role,
				"members": 0,
				"created": r.creation,
				"status": r.status,
			},
		)
		if _role_rank(r.role) < _role_rank(entry["role"]):
			entry["role"] = r.role

	if view_as and user_has_operator_bypass(user):
		teams[view_as] = _get_impersonated_team(view_as, is_read_only=False)
	elif view_as and has_support_session(user, view_as):
		teams[view_as] = _get_impersonated_team(view_as, is_read_only=True)
		teams[view_as]["support_servers"] = _get_support_servers(user, view_as)

	if not teams:
		return []

	counts = (
		frappe.qb.from_(member)
		.select(member.parent, Count(member.user).distinct().as_("members"))
		.where(
			(member.parenttype == "Team")
			& (member.parentfield == "members")
			& (member.status == "Active")
			& member.parent.isin(list(teams))
		)
		.groupby(member.parent)
	).run(as_dict=True)
	for row in counts:
		teams[row.parent]["members"] = row.members

	for entry in teams.values():
		entry["onboarding"] = []
	owned_teams = [name for name, entry in teams.items() if entry["owner"] == user]
	for row in _pending_onboarding_steps(owned_teams):
		teams[row.parent]["onboarding"].append(row.step)

	return list(teams.values())


def _get_impersonated_team(name: str, is_read_only: bool) -> dict[str, Any]:
	team = frappe.get_doc("Team", name)
	return {
		"name": team.name,
		"label": team.team_name or team.owner_user,
		"logo": team.team_logo,
		"allow_in_app_billing": bool(team.allow_in_app_billing),
		"owner": team.owner_user,
		"owner_email": get_email_address(team.owner_user),
		"role": None if is_read_only else "Owner",
		"members": 0,
		"created": team.creation,
		"status": team.status,
		"is_impersonated": True,
		"is_read_only": is_read_only,
	}


def _get_support_servers(user: str, team: str) -> list[dict[str, str]]:
	"""The servers a Support Operator may open in a read-only session, from the team's open Support Access."""
	tickets = {row.server: row.ticket for row in get_support_access_servers(user) if row.team == team}
	if not tickets:
		return []

	servers = frappe.get_list(
		"Virtual Machine",
		filters={"name": ["in", list(tickets)]},
		fields=["name", "title"],
		order_by="title asc",
	)
	for server in servers:
		server.ticket = tickets[server.name]

	return servers


def _pending_onboarding_steps(teams: list[str]) -> list[dict[str, Any]]:
	if not teams:
		return []

	step = frappe.qb.DocType("Team Onboarding Step")

	return (
		frappe.qb.from_(step)
		.select(step.parent, step.step)
		.where(
			(step.parenttype == "Team")
			& (step.parentfield == "onboarding_steps")
			& (step.status == "Pending")
			& step.parent.isin(teams)
		)
		.orderby(step.idx)
	).run(as_dict=True)


# Owner outranks Admin, and any named role outranks none.
_ROLE_ORDER = ["Owner", "Admin"]


def _role_rank(role: str | None) -> int:
	if role in _ROLE_ORDER:
		return _ROLE_ORDER.index(role)
	return len(_ROLE_ORDER)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
def my_invitations() -> list[ReceivedInvitation]:
	"""Pending, unexpired invitations addressed to the signed-in user — the invitee's
	inbox. Each carries the inviting team's, the role's and the inviter's labels, because the
	invitee is not in that team yet and the console cannot resolve them."""
	user = frappe.session.user

	invitation = frappe.qb.DocType("Team Invitation")
	team = frappe.qb.DocType("Team")
	role = frappe.qb.DocType("Team Role")
	inviter = frappe.qb.DocType("User")

	rows = (
		frappe.qb.from_(invitation)
		.left_join(team)
		.on(team.name == invitation.team)
		.left_join(role)
		.on(role.name == invitation.role)
		.left_join(inviter)
		.on(inviter.name == invitation.invited_by)
		.select(
			invitation.name,
			invitation.team,
			invitation.role,
			inviter.email.as_("invited_by"),
			invitation.expires_on,
			invitation.creation,
			team.team_name,
			role.role_name,
			inviter.full_name.as_("invited_by_name"),
		)
		.where(
			(invitation.email == get_email_address(user))
			& (invitation.status == "Pending")
			& (invitation.expires_on >= frappe.utils.today())
		)
		.orderby(invitation.creation, order=Order.desc)
	).run(as_dict=True)

	for row in rows:
		row["team_name"] = row.team_name or row.team
		row["role_name"] = row.role_name or row.role
		row["invited_by_name"] = row.invited_by_name or row.invited_by

	return rows


@frappe.whitelist(methods=["GET"], allow_website_user=True)
def my_profile() -> Profile:
	"""The signed-in user's own profile — email, display name, photo."""
	user = frappe.session.user
	row = frappe.db.get_value("User", user, ["email", "full_name", "user_image"], as_dict=True)

	return {
		"user": user,
		"full_name": row.full_name,
		"user_image": row.user_image,
		"email": row.email or None,
	}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def update_profile(full_name: str) -> UpdateProfileResponse:
	"""Update the signed-in user's display name. Only ever operates on the
	session user — there is no user parameter to abuse. The whole string goes
	into first_name (frappe recomputes full_name from the parts)."""
	user = frappe.session.user
	doc = frappe.get_doc("User", user)
	# Escaped at write time, matching the signup path (central.users.create_user):
	# full_name reaches HTML contexts outside this SPA (frappe emails, desk).
	doc.first_name = escape_html(full_name.strip())
	doc.middle_name = None
	doc.last_name = None
	# The only target is the session user, so this writes nothing but the caller's own name.
	doc.save(ignore_permissions=True)

	return {"full_name": doc.full_name}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def set_profile_photo(file_url: str | None = None) -> SetProfilePhotoResponse:
	"""Set the signed-in user's photo to an uploaded image, or clear it."""
	user = frappe.session.user
	doc = frappe.get_doc("User", user)
	doc.user_image = file_url or None
	doc.save()

	return {"user_image": doc.user_image}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
def get_account_deletion() -> dict[str, Any]:
	"""The teams that still stop the signed-in user from deleting their account, and their open request."""
	return {"teams": get_owned_teams(frappe.session.user), "request": get_open_request(get_email_address())}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def delete_account(email: str) -> dict[str, Any]:
	"""Start deleting the signed-in user's own account; Frappe emails a link to confirm it.
	The request is keyed by the user's email, which can differ from the user ID."""
	user_email = get_email_address()
	if email.strip().lower() != user_email.lower():
		frappe.throw(_("Type your email address to confirm."))

	# Only a System Manager may create the request. Its email is always the caller's own.
	frappe.get_doc({"doctype": "Personal Data Deletion Request", "email": user_email}).insert(
		ignore_permissions=True
	)
	return {"request": get_open_request(user_email)}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def cancel_account_deletion() -> dict[str, Any]:
	"""Hold every open deletion request of the signed-in user, since two requests sent at once can both pass."""
	user_email = get_email_address()
	if not get_open_request(user_email):
		frappe.throw(_("Your account is not set to be deleted."))

	frappe.db.set_value(
		"Personal Data Deletion Request",
		{"email": user_email.lower(), "status": ("in", OPEN_STATUSES)},
		"status",
		"On Hold",
	)
	return {"request": None}


@frappe.whitelist(allow_website_user=True)
def list_api_keys() -> ListAPIKeysResponse:
	"""The signed-in user's API keys, newest first, and the scope levels a new key can take.
	Only the first characters of a key come back, and its secret never does."""
	keys = frappe.get_list(
		"API Key",
		filters={"user": frappe.session.user},
		fields=["name", "title", "team", "api_key", "enabled", "expires_at", "last_used_at", "creation"],
		order_by="creation desc",
	)
	scopes = frappe.get_list(
		"API Key Scope",
		parent_doctype="API Key",
		filters={"parenttype": "API Key", "parent": ("in", [key.name for key in keys] or [""])},
		fields=["parent", "category", "access"],
		order_by="idx asc",
	)
	for key in keys:
		key.key_prefix = key.pop("api_key")[:8]
		key.enabled = bool(key.enabled)
		key.scopes = {row.category: row.access for row in scopes if row.parent == key.name}

	return {
		"keys": keys,
		"scopes": {category: list(levels) for category, levels in API_KEY_SCOPES.items()},
		"expiry_days": list(EXPIRY_DAYS),
	}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@rate_limit(limit=10, seconds=300, methods="POST", user_based=True)
def create_api_key(
	team: str, title: str, expires_in_days: int, scopes: dict[str, str]
) -> CreateAPIKeyResponse:
	"""Create an API key that acts as the signed-in user on one team, inside its scopes.
	The reply holds the only copy of the token: `<api key>:<api secret>`."""
	secret = frappe.generate_hash(length=32)
	key = frappe.get_doc(
		{
			"doctype": "API Key",
			"title": title.strip(),
			"user": frappe.session.user,
			"team": team,
			"expires_at": get_expiry(expires_in_days),
			"scopes": [{"category": category, "access": access} for category, access in scopes.items()],
			"api_secret": secret,
		}
	).insert()

	return {"name": key.name, "token": f"{key.api_key}:{secret}"}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def revoke_api_key(name: str) -> None:
	"""Delete one of the signed-in user's API keys. Calls that use it fail from now on."""
	frappe.delete_doc("API Key", name)
