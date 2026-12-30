import frappe
from frappe import twofactor
from frappe.model.document import Document

from central.identity.api_access import has_become_staff, is_staff_account


def revoke_staff_credentials(user: str) -> None:
	"""Stop the OAuth tokens, Central API keys and Frappe API key of a staff user. A customer
	keeps theirs."""
	if not is_staff_account(user):
		return

	# Frappe finds a user by this key, so the saved secret is of no use without it.
	frappe.db.set_value("User", user, "api_key", None, update_modified=False)

	for doctype, filters, values in (
		("OAuth Bearer Token", {"status": "Active"}, {"status": "Revoked"}),
		# An unused code could still become a new token.
		("OAuth Authorization Code", {"validity": "Valid"}, {"validity": "Invalid"}),
		("API Key", {"enabled": 1}, {"enabled": 0}),
	):
		frappe.db.set_value(doctype, {**filters, "user": user}, values)


def revoke_on_new_password(user: Document, method: str | None = None) -> None:
	"""User.before_validate: a password set on the User form. Frappe clears the field in validate."""
	if user.new_password and not user.is_new() and is_staff_account(user.name):
		revoke_staff_credentials(user.name)
		# This save writes the document's own value.
		user.api_key = None


def revoke_on_staff_access(user: Document, method: str | None = None) -> None:
	"""User.on_update: credentials from before a user became staff never needed an authenticator."""
	if has_become_staff(user):
		revoke_staff_credentials(user.name)
		user.api_key = None


def revoke_on_password_reset(user: Document, method: str | None = None) -> None:
	"""User.validate_reset_password: Frappe calls it after the user changes their own password."""
	revoke_staff_credentials(user.name)


@frappe.whitelist(methods=["POST"])
def reset_otp_secret(user: str) -> None:
	"""Reset the authenticator as Frappe does, which has no hook, then stop the staff credentials."""
	twofactor.reset_otp_secret(user)
	revoke_staff_credentials(user)
