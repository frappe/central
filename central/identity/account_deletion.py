from typing import Any

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_to_date, get_user_by_email

from central.iam import get_user_team_names
from central.identity.doctype.team.archive import get_archive_checks, get_credit_balances

OPEN_STATUSES = ("Pending Verification", "Pending Approval")


def get_owned_teams(user: str) -> list[dict[str, Any]]:
	"""Unarchived teams `user` owns with their checks; read as the system, since the Team query hides a suspended team."""
	teams = []
	for name in frappe.get_all("Team", {"owner_user": user, "status": ("!=", "Archived")}, pluck="name"):
		team = frappe.get_doc("Team", name)
		teams.append(
			{
				"team": name,
				"team_name": team.team_name,
				"checks": get_deletion_checks(team, user),
				"credit_balances": get_credit_balances(name),
			}
		)
	return teams


def get_deletion_checks(team: Document, user: str) -> list[dict[str, Any]]:
	"""The team's archive checks, plus no other active member and the team not suspended."""
	others = len(
		{member.user for member in team.members if member.user != user and member.status == "Active"}
	)
	return [
		*get_archive_checks(team.name),
		{"key": "members", "passed": others == 0, "count": others},
		{"key": "suspended", "passed": team.status != "Suspended", "count": int(team.status == "Suspended")},
	]


def has_deletion_blockers(user: str) -> bool:
	"""Whether any unarchived team `user` owns fails a check; read as the system, like `get_owned_teams`."""
	return any(
		not check["passed"]
		for name in frappe.get_all("Team", {"owner_user": user, "status": ("!=", "Archived")}, pluck="name")
		for check in get_deletion_checks(frappe.get_doc("Team", name), user)
	)


def get_open_request(email: str) -> dict[str, Any] | None:
	"""The waiting deletion request for this email, and when Frappe deletes the account. Frappe
	stores the request's email in lower case."""
	request = frappe.db.get_value(
		"Personal Data Deletion Request",
		{"email": email.lower(), "status": ("in", OPEN_STATUSES)},
		["name", "status", "creation"],
		order_by="creation desc",
		as_dict=True,
	)
	if not request:
		return None

	hours = frappe.db.get_single_value("Website Settings", "auto_account_deletion")
	return {
		"name": request.name,
		"status": request.status,
		"delete_after": add_to_date(request.creation, hours=hours) if hours else None,
	}


def close_memberships(user: str) -> None:
	"""Archive the teams `user` owns and leave the rest, as `user`, so the usual checks apply."""
	previous_user = frappe.session.user
	frappe.set_user(user)  # nosemgrep: frappe-setuser -- acts as the user; restored in a finally.
	try:
		for name in get_user_team_names(user):
			team = frappe.get_doc("Team", name)
			if team.owner_user == user:
				team.archive()
			else:
				team.leave()
	finally:
		frappe.set_user(previous_user)  # nosemgrep: frappe-setuser -- restores the session user in a finally.


class AccountDeletionRequest:
	"""Central's steps on Frappe's Personal Data Deletion Request. The request names the user by
	email, so each step looks the user ID up with `get_user_by_email`."""

	def before_insert(self) -> None:
		if get_open_request(self.email):
			frappe.throw(_("Your account is already set to be deleted."))
		user = get_user_by_email(self.email)
		if user and has_deletion_blockers(user):
			frappe.throw(_("Close or hand over the teams you own before you delete your account."))

	@frappe.whitelist()
	def trigger_data_deletion(self) -> None:
		"""Check again and close the user's teams before Frappe redacts. A request that cannot go on is
		held with the reason on it and never raises, so Frappe's hourly job goes on to the next one."""
		self.validate_data_anonymization()
		user = get_user_by_email(self.email)
		if not user:
			return self.hold(_("On hold: no user has this email any more."))
		if has_deletion_blockers(user):
			return self.hold(_("On hold: a team the user owns has open items again."))

		frappe.db.savepoint("account_deletion")
		try:
			close_memberships(user)
			super().trigger_data_deletion()
		except Exception:
			frappe.db.rollback(save_point="account_deletion")
			frappe.log_error(
				title="Account deletion failed", reference_doctype=self.doctype, reference_name=self.name
			)
			self.hold(_("On hold: closing the user's teams failed. See the Error Log."))

	def hold(self, reason: str) -> None:
		self.put_on_hold()
		self.add_comment("Info", reason)
