from ipaddress import ip_address, ip_network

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
CUSTOMER_METHOD_PREFIXES = ("central.", "frappe.integrations.oauth2.")
# A staff session outside `staff_networks` may still sign out. The realtime server checks sessions through the
# realtime methods from the bench itself, without the client's address.
STAFF_OFF_NETWORK_METHODS = frozenset(
	{"logout", "web_logout", "ping", "frappe.realtime.get_user_info", "frappe.realtime.has_permission"}
)
# Frappe's print pages render any document the user can read. The console does not use them.
PRINT_PAGES = ("/printview", "/printpreview")


def validate_request() -> None:
	"""Let staff in only from staff networks, and customers and guests call only Central's API.

	1. A System User passes. With `enable_corridor` in the site config, only from an address in `staff_networks`.
	   Elsewhere, the user may only sign out, and every other request is logged and refused.
	2. A CORS preflight passes.
	3. A Website User or Guest may not open the print pages.
	4. A request whose path is not under `/api/` passes: pages, assets and files.
	5. A Website User or Guest may call a method under `central.` through `/api/method/<name>` or `/api/v2/method/<name>`.
	6. A Website User or Guest may call a method in `CUSTOMER_FRAPPE_METHODS` or under `frappe.integrations.oauth2.`.
	7. Every other request is logged and refused.
	8. With `api_allowlist_report_only` in the site config, such a request is logged and passes."""
	user_type = frappe.get_cached_value("User", frappe.session.user, "user_type")
	if user_type == "System User":
		validate_staff_request()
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
	return method in CUSTOMER_FRAPPE_METHODS or method.startswith(CUSTOMER_METHOD_PREFIXES)


def validate_staff_request() -> None:
	"""Refuse a staff request from outside `staff_networks`."""
	request = frappe.request
	match = METHOD_PATH.fullmatch(request.path)
	if request.method == "OPTIONS" or (match and match.group(1) in STAFF_OFF_NETWORK_METHODS):
		return
	refuse_outside_staff_networks(f"{request.method} {request.path}", frappe.session.user)


def validate_staff_login(login_manager) -> None:
	"""Refuse a staff sign-in from outside `staff_networks`, before Frappe creates the session. The realtime
	server checks sessions from the bench, without the client's address, so a session must start inside."""
	if frappe.get_cached_value("User", login_manager.user, "user_type") == "System User":
		refuse_outside_staff_networks("sign-in", login_manager.user)


def refuse_outside_staff_networks(action: str, user: str) -> None:
	if not frappe.conf.get("enable_corridor"):
		return

	networks = frappe.conf.get("staff_networks") or []
	# Pilot's nginx sets X-Real-IP to the client address. Frappe's request_ip trusts X-Forwarded-For.
	address = frappe.get_request_header("X-Real-IP")
	if address and any(ip_address(address) in ip_network(network) for network in networks):
		return

	frappe.logger("central.api_access").warning(f"Refused staff {action} for {user} from {address}")
	frappe.throw(_("Use the VPN to reach Central."), frappe.PermissionError)
