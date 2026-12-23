from collections.abc import Callable

import frappe
from frappe import _
from frappe.flow.api import api as flow_api
from frappe.permissions import get_all_perms, setup_custom_perms
from frappe.rate_limiter import rate_limit

from central.assistant.agents import ASSISTANT_FLOW_AGENT
from central.iam import user_has_operator_bypass

CUSTOMER_ROLE = "Central User"


FLOW_USER_ROLE = "Flow User"


# Triggers stay staff only: they run unasked, on a schedule.
CUSTOMER_FLOW_DOCTYPES = ("Flow Session", "Flow Run", "Flow Agent", "Flow Model", "Flow Skill")


# Frappe's own assistant writes records and runs code; the investigator is for staff.
STAFF_ONLY_AGENTS = ("frappe/Flow", "central/Central Investigator")


STAFF_ROLE = "System Manager"


MESSAGES_PER_HOUR = 60


PERMISSION_FIELDS = ("read", "write", "create", "delete", "share", "print", "email", "report", "export")


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@rate_limit(limit=MESSAGES_PER_HOUR, seconds=60 * 60, ip_based=False, user_based=True)
def run(session: str, message: str, attachments: list[str] | str | None = None) -> dict:
	"""Flow's run, from hooks.py, with a cap on the messages a user sends in an hour."""
	return flow_api.run(session, message, attachments)


# A chat holds team data and Flow's user picker lists every user, so only staff share a chat.
@frappe.whitelist()
def find_users(query: str | None = None) -> list[dict]:
	require_staff_to_share()
	return flow_api.find_users(query)


@frappe.whitelist(methods=["POST"])
def share_session(session: str, user: str) -> list[dict]:
	require_staff_to_share()
	return flow_api.share_session(session, user)


@frappe.whitelist(methods=["POST"])
def set_general_access(session: str, access: str) -> str:
	require_staff_to_share()
	return flow_api.set_general_access(session, access)


def require_staff_to_share() -> None:
	if not user_has_operator_bypass():
		frappe.throw(_("Only Frappe Cloud staff can share a chat."), frappe.PermissionError)


# An Auto session lets the model approve its own changes, so an assistant chat always asks.
@frappe.whitelist(methods=["POST"], allow_website_user=True)
def create_session(
	agent: str | None = None,
	model: str | None = None,
	title: str | None = None,
	approval_mode: str | None = None,
) -> dict:
	"""Flow's create_session, from hooks.py, in Ask mode for the console assistant."""
	if is_assistant_agent(agent):
		approval_mode = "Ask"

	return flow_api.create_session(agent, model, title, approval_mode)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def set_approval_mode(session: str, mode: str) -> dict[str, str]:
	"""Flow's set_approval_mode, from hooks.py: a console assistant chat stays in Ask mode."""
	if mode != "Ask" and is_assistant_session(session):
		frappe.throw(_("Compass always asks before it makes a change."), frappe.PermissionError)

	return flow_api.set_approval_mode(session, mode)


def allow_customers(method: Callable) -> Callable:
	"""Flow's `method` with its HTTP methods, open to Website Users."""
	methods = frappe.allowed_http_methods_for_whitelisted_func[method]
	return frappe.whitelist(methods=methods, allow_website_user=True)(method)


# Frappe refuses a Website User any method without allow_website_user, and Flow sets it on none.
abort = allow_customers(flow_api.abort)
boot = allow_customers(flow_api.boot)
cancel_pending = allow_customers(flow_api.cancel_pending)
delete_session = allow_customers(flow_api.delete_session)
entries = allow_customers(flow_api.entries)
list_sessions = allow_customers(flow_api.list_sessions)
resume = allow_customers(flow_api.resume)
session = allow_customers(flow_api.session)
set_prefs = allow_customers(flow_api.set_prefs)
set_title = allow_customers(flow_api.set_title)
skills = allow_customers(flow_api.skills)
submit_feedback = allow_customers(flow_api.submit_feedback)
sync_session = allow_customers(flow_api.sync_session)


def is_assistant_agent(agent: str | None) -> bool:
	"""Whether a new chat would use the console assistant; an unnamed agent is frappe/Flow."""
	return agent == ASSISTANT_FLOW_AGENT


def is_assistant_session(session: str) -> bool:
	"""Whether an existing chat belongs to the console assistant."""
	return is_assistant_agent(frappe.db.get_value("Flow Session", session, "agent"))


def setup_customer_access() -> None:
	"""after_migrate, after Flow syncs its agents. Rules, in order:
	1. A customer gets Flow User's permissions on CUSTOMER_FLOW_DOCTYPES, without Flow User's Desk access.
	2. Only customers and staff may open the console assistant.
	3. Only staff may open STAFF_ONLY_AGENTS.
	"""
	grant_flow_permissions()
	set_agent_roles(ASSISTANT_FLOW_AGENT, [CUSTOMER_ROLE, STAFF_ROLE])
	for agent in STAFF_ONLY_AGENTS:
		set_agent_roles(agent, [STAFF_ROLE])


def grant_flow_permissions() -> None:
	for perm in get_all_perms(FLOW_USER_ROLE):
		if perm.parent not in CUSTOMER_FLOW_DOCTYPES:
			continue
		key = {
			"parent": perm.parent,
			"role": CUSTOMER_ROLE,
			"permlevel": perm.permlevel,
			"if_owner": perm.if_owner,
		}
		setup_custom_perms(perm.parent)
		if frappe.db.exists("Custom DocPerm", key):
			continue
		row = frappe.get_doc({"doctype": "Custom DocPerm", **key})
		row.update({field: perm.get(field) for field in PERMISSION_FIELDS})
		# Migrate runs as Administrator; a Custom DocPerm is only ever written by System Managers.
		row.insert(ignore_permissions=True)
		frappe.clear_cache(doctype=perm.parent)


def set_agent_roles(agent: str, roles: list[str]) -> None:
	# Flow's agent sync leaves roles alone, so they survive the next migrate.
	if not frappe.db.exists("Flow Agent", agent):
		return

	doc = frappe.get_doc("Flow Agent", agent)
	if sorted(row.role for row in doc.roles) == sorted(roles):
		return
	doc.set("roles", [{"role": role} for role in roles])
	# A code-defined agent is system-generated; only migrate sets its roles.
	doc.save(ignore_permissions=True)
