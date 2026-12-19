import frappe
from frappe import _

from central.identity.doctype.api_key.api_key import METHOD_PATH

# The Frappe methods that the console, the sign-in pages and the links in Central's emails call.
CUSTOMER_FRAPPE_METHODS = frozenset(
	{
		"login",
		"logout",
		"ping",
		"upload_file",
		"frappe.translate.get_boot_translations",
		"frappe.realtime.get_user_info",
		"frappe.realtime.has_permission",
		"frappe.www.login.send_login_link",
		"frappe.www.login.login_via_key",
		"frappe.core.doctype.user.user.reset_password",
		"frappe.core.doctype.user.user.update_password",
		"frappe.core.doctype.user.user.test_password_strength",
		"frappe.email.queue.unsubscribe",
		"frappe.website.doctype.personal_data_deletion_request.personal_data_deletion_request.confirm_deletion",
	}
)
# Setup, model, sharing and secret methods stay staff only.
COMPASS_FLOW_METHODS = frozenset(
	{
		*(
			f"frappe.flow.api.{name}"
			for name in (
				"abort",
				"boot",
				"cancel_pending",
				"create_session",
				"delete_session",
				"entries",
				"list_sessions",
				"resume",
				"run",
				"session",
				"set_approval_mode",
				"set_prefs",
				"set_title",
				"skills",
				"submit_feedback",
				"sync_session",
			)
		),
		"frappe.flow.daemon.callback.callback",
	}
)
CUSTOMER_METHOD_PREFIXES = ("central.", "frappe.integrations.oauth2.")
# Frappe's print pages render any document the user can read. The console does not use them.
PRINT_PAGES = ("/printview", "/printpreview")


def validate_request() -> None:
	"""Let customers and guests call only Central's API.

	1. A System User passes: Desk, staff and integration users.
	2. A CORS preflight passes.
	3. A Website User or Guest may not open the print pages.
	4. A request whose path is not under `/api/` passes: pages, assets and files.
	5. A Website User or Guest may call a method under `central.` through `/api/method/<name>` or `/api/v2/method/<name>`.
	6. A Website User or Guest may call a method in `CUSTOMER_FRAPPE_METHODS`, in `COMPASS_FLOW_METHODS` or under
	`frappe.integrations.oauth2.`.
	7. Every other request is logged and refused.
	8. With `api_allowlist_report_only` in the site config, such a request is logged and passes."""
	user_type = frappe.get_cached_value("User", frappe.session.user, "user_type")
	if user_type == "System User":
		return

	request = frappe.request
	if request.method == "OPTIONS" or is_customer_path(request.path):
		return

	frappe.logger("central.api_access").warning(
		f"Refused {request.method} {request.path} for {frappe.session.user} ({user_type})"
	)
	if frappe.conf.get("api_allowlist_report_only"):
		return
	frappe.throw(_("This API is not available. Use the Central API methods instead."), frappe.PermissionError)


def is_customer_path(path: str) -> bool:
	"""Whether a Website User or Guest may open `path`."""
	if path.lower().startswith(PRINT_PAGES):
		return False
	if not path.startswith("/api/"):
		return True

	match = METHOD_PATH.fullmatch(path)
	method = match.group(1) if match else ""
	return (
		method in CUSTOMER_FRAPPE_METHODS
		or method in COMPASS_FLOW_METHODS
		or method.startswith(CUSTOMER_METHOD_PREFIXES)
	)
