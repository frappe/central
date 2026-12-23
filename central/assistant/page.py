import frappe
from frappe import _
from frappe.flow import ToolContext, tool

from central.iam import get_user_team_names

PAGE_SECONDS = 30 * 60


MAX_PATH_CHARACTERS = 200


def get_page_key(user: str) -> str:
	return f"central.assistant.page:{user}"


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def set_page(path: str, team: str | None = None) -> None:
	"""Remember the console page and team the signed-in user is on."""
	if not path.startswith("/") or len(path) > MAX_PATH_CHARACTERS:
		frappe.throw(_("The page path is not valid."))

	page = {"path": path, "team": team}
	frappe.cache.set_value(get_page_key(frappe.session.user), page, expires_in_sec=PAGE_SECONDS)


@tool
def current_page(*, ctx: ToolContext) -> dict:
	"""The user's console page, team and server. Call it when the user says "this" or "here"."""
	page = frappe.cache.get_value(get_page_key(ctx.user)) or {}
	path = page.get("path")
	if not path:
		return {"error": _("Compass does not know which page you are on. Name the server or team.")}

	team = page.get("team") if page.get("team") in get_user_team_names(ctx.user) else None
	return {"page": path, "team": get_team(team), "server": get_page_server(path)}


def get_team(team: str | None) -> dict | None:
	if not team:
		return None
	return {"id": team, "title": frappe.db.get_value("Team", team, "team_name") or team}


def get_page_server(path: str) -> dict | None:
	"""The server in a /servers/<id> path, read as the user: one they cannot see is not found."""
	parts = path.strip("/").split("/")
	if len(parts) < 2 or parts[0] != "servers":
		return None

	rows = frappe.get_list(
		"Virtual Machine",
		filters={"resource_id": parts[1]},
		fields=["resource_id", "title", "team", "status"],
		limit=1,
	)
	return rows[0] if rows else None
