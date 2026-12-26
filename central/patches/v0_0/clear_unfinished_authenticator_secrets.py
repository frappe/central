import frappe
from frappe.twofactor import PARENT_FOR_DEFAULTS, clear_default


def execute() -> None:
	"""Central saved the secret of an authenticator setup before the setup finished. Clear each secret
	without a finished setup, so Frappe's sign-in page makes a new one instead of showing it again."""
	keys = set(frappe.get_all("DefaultValue", {"parent": PARENT_FOR_DEFAULTS}, pluck="defkey"))
	for key in keys:
		user = key.removesuffix("_otpsecret")
		if user != key and f"{user}_otplogin" not in keys:
			clear_default(key)
