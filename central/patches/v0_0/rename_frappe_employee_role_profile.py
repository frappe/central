import frappe

OLD_NAME = "Frappe Employee"
NEW_NAME = "Frappe Employee - Desk"


def execute() -> None:
	"""Rename the profile, so its users keep it. Its roles stay as an operator set them."""
	if not frappe.db.exists("Role Profile", OLD_NAME) or frappe.db.exists("Role Profile", NEW_NAME):
		return

	frappe.rename_doc("Role Profile", OLD_NAME, NEW_NAME, force=True)
	frappe.db.set_value("Role Profile", NEW_NAME, "role_profile", NEW_NAME)
