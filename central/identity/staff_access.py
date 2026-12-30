from __future__ import annotations

from typing import TYPE_CHECKING

import frappe
from frappe.core.doctype.user.user import User

from central.iam import (
	CENTRAL_USER_ROLE,
	MAIL_OPERATOR_ROLE,
	PRODUCT_OPERATOR_ROLE,
	STAFF_VIEWER_ROLE,
	SUPPORT_OPERATOR_ROLE,
	is_staff_team_member,
)

if TYPE_CHECKING:
	from central.identity.doctype.team.team import Team

FRAPPE_STAFF_ROLE = "Frappe Staff"
INSIGHTS_ROLE = "Insights User"

# A role profile replaces every other role of its users, so each one holds Central User. Each one
# also holds a role with two-factor on.
STAFF_ROLE_PROFILES = {
	"Frappe Employee - Console": (CENTRAL_USER_ROLE, FRAPPE_STAFF_ROLE),
	"Frappe Employee - Desk": (CENTRAL_USER_ROLE, STAFF_VIEWER_ROLE, INSIGHTS_ROLE),
	"Frappe Support": (CENTRAL_USER_ROLE, SUPPORT_OPERATOR_ROLE),
	"Frappe Operator": (
		CENTRAL_USER_ROLE,
		STAFF_VIEWER_ROLE,
		INSIGHTS_ROLE,
		PRODUCT_OPERATOR_ROLE,
		MAIL_OPERATOR_ROLE,
	),
}


def ensure_staff_role_profiles() -> None:
	"""Create each missing staff role profile. An operator may change it in Desk later."""
	for name, roles in STAFF_ROLE_PROFILES.items():
		if frappe.db.exists("Role Profile", name):
			continue

		# Insights is an optional app, and its role comes with it.
		existing = [role for role in roles if frappe.db.exists("Role", role)]
		frappe.get_doc(
			{
				"doctype": "Role Profile",
				"role_profile": name,
				"roles": [{"role": role} for role in existing],
			}
		).insert()


def require_two_factor(user: User, method: str | None = None) -> None:
	"""User.validate: a member of a staff team always keeps a role that needs two-factor."""
	has_two_factor_role = not {row.role for row in user.roles}.isdisjoint(get_two_factor_roles())
	if not has_two_factor_role and is_staff_team_member(user.name):
		user.append_roles(FRAPPE_STAFF_ROLE)


def require_two_factor_of_members(team: Team) -> None:
	"""Save each active member of a staff team without a two-factor role, so the User gets one."""
	members = {member.user for member in team.members if member.status == "Active"}
	covered = frappe.get_all(
		"Has Role",
		filters={
			"parenttype": "User",
			"parent": ["in", members],
			"role": ["in", get_two_factor_roles()],
		},
		pluck="parent",
	)
	for user in sorted(members.difference(covered)):
		# A team admin may change the members, but may not edit the User of another person.
		frappe.get_doc("User", user).save(ignore_permissions=True)


def get_two_factor_roles() -> list[str]:
	return frappe.get_all("Role", filters={"two_factor_auth": 1}, pluck="name")
