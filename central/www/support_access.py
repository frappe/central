from urllib.parse import urlencode

import frappe
from frappe.sessions import get_csrf_token

from central.identity.doctype.support_access.support_access import SupportAccess

no_cache = 1


def get_context(context):
	"""The customer's page for one support access, opened from the signed email link. It
	shows the request and lets the person the link was sent to allow, decline or revoke it."""
	context.access = None
	access, email, signature = (frappe.form_dict.get(key) for key in ("access", "email", "_signature"))
	if not (access and email and signature):
		return

	try:
		doc = SupportAccess.from_signed_link(access, email, signature)
	except frappe.PermissionError:
		return

	context.access = doc
	context.server_title = doc.get_server_title()
	context.email = email
	context.signature = signature
	context.is_answerable = doc.status == "Pending" and not doc.is_expired
	context.is_active = doc.is_active
	context.can_allow = doc.is_link_user_signed_in(email)
	context.signed_in_as = frappe.session.user if frappe.session.user != "Guest" else None
	context.csrf_token = get_csrf_token() if context.signed_in_as else ""
	page = "/support-access?" + urlencode({"access": access, "email": email, "_signature": signature})
	context.login_url = "/dashboard/login?" + urlencode({"redirect-to": page})
