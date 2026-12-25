import frappe
from frappe.utils.password import set_encrypted_password

SETTINGS = "AI Settings"
FIELD = "grove_token_hash"


def execute() -> None:
	"""Grove Token Hash is a Password now: move the stored hash into the password store and
	leave the mask a saved Password field leaves. A second run finds the mask and does nothing."""
	value = frappe.db.get_single_value(SETTINGS, FIELD)
	if not value or not value.strip("*"):
		return

	set_encrypted_password(SETTINGS, SETTINGS, value, FIELD)
	frappe.db.set_single_value(SETTINGS, FIELD, "*" * len(value), update_modified=False)
