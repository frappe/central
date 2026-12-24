import ipaddress

import frappe
from frappe import _

from central.identity.doctype.api_key.api_key import METHOD_PATH
from central.users import CENTRAL_USER_ROLE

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
# Frappe's print pages render any document the user can read. The console does not use them.
PRINT_PAGES = ("/printview", "/printpreview")
# Frappe gives every Website User All and Guest.
CUSTOMER_ROLES = frozenset({CENTRAL_USER_ROLE, "All", "Guest"})
# The realtime server checks a user's rooms with these methods, and its calls skip the staff network.
REALTIME_PATH = "/api/method/frappe.realtime."


def validate_request() -> None:
	"""Let customers and guests call only Central's API.

	1. A System User passes: Desk, staff and integration users.
	2. A CORS preflight passes.
	3. A Website User or Guest may not open the print pages.
	4. A request whose path is not under `/api/` passes: pages, assets and files.
	5. A Website User or Guest may call a method under `central.` through `/api/method/<name>` or `/api/v2/method/<name>`.
	6. A Website User or Guest may call a method in `CUSTOMER_FRAPPE_METHODS` or under `frappe.integrations.oauth2.`.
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


def validate_staff_network() -> None:
	"""Refuse a staff account that calls from outside `staff_networks`. Off until the site config sets them."""
	networks = frappe.conf.get("staff_networks")
	user = frappe.session.user
	path = frappe.request.path
	if not networks or path.startswith(REALTIME_PATH) or not is_staff_account(user):
		return
	if is_on_staff_network(networks):
		return

	frappe.logger("central.api_access").warning(f"Refused {path} for {user} outside the staff network")
	frappe.throw(_("Connect to the staff VPN to use this account."), frappe.AuthenticationError)


def is_customer_path(path: str) -> bool:
	"""Whether a Website User or Guest may open `path`."""
	if path.lower().startswith(PRINT_PAGES):
		return False
	if not path.startswith("/api/"):
		return True

	match = METHOD_PATH.fullmatch(path)
	method = match.group(1) if match else ""
	return method in CUSTOMER_FRAPPE_METHODS or method.startswith(CUSTOMER_METHOD_PREFIXES)


def is_staff_account(user: str) -> bool:
	"""Any user who is not a Website User, or a Website User with a role besides the customer roles."""
	if user == "Guest":
		return False
	if frappe.get_cached_value("User", user, "user_type") != "Website User":
		return True
	return bool(set(frappe.get_roles(user)) - CUSTOMER_ROLES)


def is_on_staff_network(networks: list[str]) -> bool:
	"""Whether the address that connected to nginx is in `networks`.

	nginx appends that address to `X-Forwarded-For`, after any value the client sent. Frappe's
	`request_ip` is the first value, which the client chooses, so it cannot prove the network."""
	forwarded_for = frappe.get_request_header("X-Forwarded-For") or ""
	address = forwarded_for.rsplit(",", 1)[-1].strip() or frappe.request.remote_addr
	if not address:
		return False
	address = ipaddress.ip_address(address)
	return any(address in ipaddress.ip_network(network) for network in networks)
