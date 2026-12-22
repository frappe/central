from urllib.parse import urlencode

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cint

from central.iam import can, is_active_team_member


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def get_bench_link(
	server: str, team: str | None = None, reason: str | None = None, notify_team: bool | int = 1
) -> dict:
	"""A one-click link into the bench of `server` (a VM resource_id), as ``{gateway}/?sid=<jwt>``.
	Support must give a `reason`. Only a System Manager can clear `notify_team`."""
	doc = frappe.get_doc("Virtual Machine", server)
	if team and team != doc.team:
		frappe.throw(_("That server isn't in this team."), frappe.PermissionError)

	return {"url": doc.open_bench(reason, bool(cint(notify_team)))}


# nosemgrep: guest-whitelisted-method -- a guest only gets the dashboard link, which signs them in first.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=30, seconds=60, user_based=True)
def open_bench(pilot: str) -> None:
	"""Send the browser straight into the bench whose Pilot audience is `pilot`.

	A guest, or a refusal, goes to the dashboard's own link for the bench, which signs in or says why.
	Support goes there too, as the team, because the dashboard asks for the reason."""
	link = {"pilot": pilot, "action": "open-bench"}
	frappe.local.response.type = "redirect"
	frappe.local.response.location = f"/dashboard/servers?{urlencode(link)}"
	if frappe.session.user == "Guest":
		return

	server = frappe.db.get_value("Pilot Credential", {"audience_id": pilot, "status": "Active"}, "server")
	if not server:
		return

	machine = frappe.get_doc("Virtual Machine", server)
	user = frappe.session.user
	if not is_active_team_member(user, machine.team):
		if can(user, machine.team, "server:console", server=machine.name):
			link["view_as"] = machine.team
			frappe.local.response.location = f"/dashboard/servers?{urlencode(link)}"
		return

	try:
		url = machine.get_bench_login_url(user)
	except (frappe.PermissionError, frappe.ValidationError):
		frappe.clear_messages()
		return

	frappe.local.response.location = url
