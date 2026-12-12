import json

import frappe
from frappe.model.utils.rename_field import rename_field
from frappe.utils import sha256_hash


def execute() -> None:
	"""Keep only a hash of each invitation token, so a team manager cannot read a live join link.
	Each stored token is hashed in place, so the links in emails already sent still work."""
	if frappe.db.has_column("Team Invitation", "token"):
		rename_field("Team Invitation", "token", "token_hash")
		frappe.db.sql_ddl("ALTER TABLE `tabTeam Invitation` DROP COLUMN `token`")

	for name, token in frappe.get_all(
		"Team Invitation", filters={"token_hash": ("is", "set")}, fields=["name", "token_hash"], as_list=True
	):
		# A raw token is 32 hex characters and a SHA-256 hash is 64, so a second run hashes nothing twice.
		if len(token) != 64:
			frappe.db.set_value(
				"Team Invitation", name, "token_hash", sha256_hash(token), update_modified=False
			)

	remove_tokens_from_versions()


def remove_tokens_from_versions() -> None:
	"""A resend logged the old and the new raw token in the document's version history."""
	for name, data in frappe.get_all(
		"Version",
		filters={"ref_doctype": "Team Invitation", "data": ("like", '%"token"%')},
		fields=["name", "data"],
		as_list=True,
	):
		version = json.loads(data)
		version["changed"] = [row for row in version.get("changed", []) if row[0] != "token"]
		frappe.db.set_value("Version", name, "data", frappe.as_json(version), update_modified=False)
