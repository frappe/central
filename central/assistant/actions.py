import importlib
import inspect
import json
from collections.abc import Callable
from typing import NamedTuple

import frappe
from frappe import _
from frappe.flow import ToolContext, tool
from frappe.utils import now_datetime
from frappe.utils.translations import N_

from central.api.openapi import API_GROUPS, _arguments, _public_functions, _type_hints
from central.assistant.tools import (
	MAX_ARGUMENT_CHARACTERS,
	MAX_RESULT_CHARACTERS,
	READ_ERRORS,
	clean_arguments,
	is_plain_function,
	is_read_only,
)
from central.central.doctype.activity_event.compass import COMPASS_NOTE, is_compass_action

ACTION_SAVEPOINT = "assistant_action"


class Action(NamedTuple):
	label: str
	effect: str
	doctype: str = "Virtual Machine"
	detail: Callable[[dict, dict], str] | None = None
	# Endpoint parameters Compass never passes: they change what the card cannot show.
	blocked: tuple[str, ...] = ()
	# The most times one resource gets this change in an hour, or 0 for only the user's limit.
	per_resource_per_hour: int = 0


def describe_name(target: dict, arguments: dict) -> str:
	"""The name the user chose, for a rename or a new snapshot."""
	name = arguments.get("title")
	return _("Name: {0}").format(str(name)[:MAX_ARGUMENT_CHARACTERS]) if name else ""


def describe_automatic_snapshots(target: dict, arguments: dict) -> str:
	# The endpoint's cint reads the text "true" as off, so only a real boolean or 1 or 0 passes.
	enabled = arguments.get("enabled", True)
	if isinstance(enabled, str) or enabled not in (True, False):
		frappe.throw(_("Say whether to turn daily snapshots on or off."))

	return _("Daily snapshots: On.") if enabled else _("Daily snapshots: Off.")


def get_resize_plan(target: dict, plan: str) -> dict:
	"""The plan's priced row in the server's resize menu; refused on a trial or an unlisted plan."""
	from central.billing.catalog.server_plans import get_server_plans

	subscription = frappe.db.get_value(
		"Subscription", {"team": target["team"], "server_id": target["name"]}, "name"
	)
	if not subscription:
		frappe.throw(_("Resize a server on a trial in the console."))

	region = frappe.db.get_value("Virtual Machine", target["name"], "region")
	menu = get_server_plans(target["team"], cluster=region, exclude_subscription=subscription, for_resize=1)
	row = next((row for rows in menu["plans"].values() for row in rows if row["plan"] == plan), None)
	if row is None:
		frappe.throw(
			_("Plan {0} is not offered for this server.").format(str(plan)[:MAX_ARGUMENT_CHARACTERS])
		)

	return row


def describe_resize(target: dict, arguments: dict) -> str:
	"""The current size and the new plan's size and price."""
	from central.billing.catalog.subscriptions import get_plan_shape

	plan = arguments.get("plan")
	if not plan:
		frappe.throw(_("Name the plan to resize to."))

	row = get_resize_plan(target, plan)
	now = frappe.db.get_value(
		"Virtual Machine", target["name"], ["vcpus", "memory_megabytes", "disk_gigabytes"], as_dict=True
	)
	new = get_plan_shape(plan)
	# A preset plan brings its own disk, and a disk that grows cannot shrink again.
	if new.get("disk_gigabytes") != now.disk_gigabytes:
		frappe.throw(_("Plan {0} changes the disk size. Resize in the console.").format(row["title"]))

	return _(
		"From {0} vCPU and {1} GiB memory to plan {2}: {3} vCPU and {4} GiB memory, {5} {6} ({7})."
	).format(
		f"{frappe.utils.flt(now.vcpus):g}",
		(now.memory_megabytes or 0) // 1024,
		row["title"],
		f"{frappe.utils.flt(new.get('vcpus')):g}",
		(new.get("memory_megabytes") or 0) // 1024,
		row["currency"],
		frappe.utils.fmt_money(row["rate"]),
		_(row["billing_cycle"] or "Monthly"),
	)


ACTION_TARGETS = {"Virtual Machine": ("resource_id", N_("server")), "VM Snapshot": ("name", N_("snapshot"))}


# Only changes that can be undone. A test pins this list, so adding one is a reviewed change.
ACTIONS = {
	"servers.start_server": Action(N_("Start server"), N_("The server starts and bills while it runs.")),
	"servers.stop_server": Action(
		N_("Stop server"), N_("The server stops, and its sites are offline until it starts again.")
	),
	"servers.restart_server": Action(
		N_("Restart server"), N_("The server restarts and is unreachable for about a minute.")
	),
	"servers.rename_server": Action(
		N_("Rename server"),
		N_("The server gets the new name everywhere in the console."),
		detail=describe_name,
	),
	"servers.resize_server": Action(
		N_("Resize server"),
		N_("A running server stops and starts again on the new plan, and the bill changes."),
		detail=describe_resize,
		blocked=("includes", "sub_category", "disk_gigabytes"),
		per_resource_per_hour=1,
	),
	"snapshots.take_snapshot": Action(
		N_("Take snapshot"),
		N_("A paid snapshot of the server is taken. It bills per GB-month."),
		detail=describe_name,
	),
	"snapshots.keep_snapshot": Action(
		N_("Keep snapshot"), N_("The daily snapshot is kept past its usual deletion time."), "VM Snapshot"
	),
	"snapshots.set_automatic_snapshots": Action(
		N_("Set automatic snapshots"),
		N_("The server's free daily snapshot is turned on or off."),
		detail=describe_automatic_snapshots,
	),
}


MAX_ACTIONS_PER_HOUR = 20


def build_actions() -> dict[str, Callable]:
	"""operation id -> function, for the `@public_api` write functions in ACTIONS."""
	actions = {}
	for module_name in API_GROUPS:
		module = importlib.import_module(f"central.api.{module_name}")
		for function, _hints in _public_functions(module):
			operation = f"{module_name}.{function.__name__}"
			if operation in ACTIONS and not is_read_only(function) and is_plain_function(function):
				actions[operation] = function

	if missing := set(ACTIONS) - set(actions):
		raise TypeError(f"Unknown action(s): {', '.join(sorted(missing))}")

	return actions


ACTION_FUNCTIONS = build_actions()


ACTION_NAMES = {action.label: operation for operation, action in ACTIONS.items()}


def get_action_target(operation: str, arguments: object) -> dict | None:
	"""The record an action names, read as the user, so one the user cannot see is not found."""
	action = ACTIONS.get(operation)
	if action is None or not isinstance(arguments, dict):
		return None

	doctype, label = action.doctype, action.label
	field, noun = ACTION_TARGETS[doctype]
	identifier = arguments.get(field)
	if not isinstance(identifier, str) or not identifier:
		return None

	fields = ["name", "team", "title"]
	if rows := frappe.get_list(doctype, filters={field: identifier}, fields=fields, limit=1):
		return {**rows[0], "noun": noun, "label": label}

	return None


def is_actions_on(team: str) -> bool:
	"""The team's Compass actions switch, read now as the signed-in user."""
	if not frappe.has_permission("Team", "read", team):
		return False

	return bool(frappe.db.get_value("Team", team, "compass_actions"))


def count_this_hour(subject: str) -> int:
	"""Count one more change for `subject` in this clock hour, before it runs."""
	key = frappe.cache.make_key(f"central.assistant.actions:{subject}:{now_datetime():%Y-%m-%d-%H}")
	count = frappe.cache.incr(key)
	if count == 1:
		frappe.cache.expire(key, 60 * 60)

	return count


def is_under_action_limit(user: str) -> bool:
	return count_this_hour(user) <= MAX_ACTIONS_PER_HOUR


def get_refusal(team: str, user: str) -> str | None:
	"""Why Compass must not make a change for this team now, or None."""
	if not is_actions_on(team):
		return _(
			"The team owner has not turned on changes by Compass. They can turn it on in Settings > Team."
		)
	if not is_under_action_limit(user):
		return _("Compass has made the most changes it allows in an hour. Try again later.")

	return None


def is_under_resource_limit(operation: str, name: str) -> bool:
	"""Count this change against the resource's hour, for an action that limits it."""
	limit = ACTIONS[operation].per_resource_per_hour
	return not limit or count_this_hour(f"{operation}:{name}") <= limit


def get_action_detail(operation: str, target: dict, arguments: dict) -> str:
	"""The card's detail for this change. Raises when Compass must not make it."""
	action = ACTIONS[operation]
	if set(arguments) & set(action.blocked):
		frappe.throw(
			_("Compass changes only the plan. Change the disk size and other options in the console.")
		)

	return action.detail(target, arguments) if action.detail else ""


def describe_action(call: dict) -> str:
	"""The Approve card text, built from the database and never from model text."""
	call = call if isinstance(call, dict) else {}
	operation, arguments = ACTION_NAMES.get(call.get("operation"), ""), call.get("arguments")
	target = get_action_target(operation, arguments)
	if target is None:
		return _("Unknown change. Deny this request.")

	title = target["title"] or target["name"]
	team_title = frappe.db.get_value("Team", target["team"], "team_name") or target["team"]
	card = _("{0} on {1} {2} in team {3}. {4}").format(
		_(target["label"]), _(target["noun"]), title, team_title, _(ACTIONS[operation].effect)
	)
	try:
		detail = get_action_detail(operation, target, arguments)
	except READ_ERRORS as error:
		frappe.clear_messages()
		return _("Compass cannot make this change: {0} Deny this request.").format(str(error)[:300])

	return f"{card} {detail}" if detail else card


@tool
def list_actions(team: str | None = None, *, ctx: ToolContext) -> list[dict] | dict:
	"""The changes `act` can make. With a team's ID from the My teams read, checks the team allows them."""
	if team and not (frappe.db.exists("Team", team) and frappe.has_permission("Team", "read", team)):
		return {"error": _("Unknown team. Run the My teams read and pass the team's ID, not its name.")}

	if team and not is_actions_on(team):
		return {
			"error": _(
				"The team owner has not turned on changes by Compass. They can turn it on in Settings > Team."
			)
		}

	actions = []
	for operation, function in ACTION_FUNCTIONS.items():
		properties, required = _arguments(function, _type_hints(function), {})
		blocked = ACTIONS[operation].blocked
		actions.append(
			{
				"operation": ACTIONS[operation].label,
				"description": (inspect.getdoc(function) or ACTIONS[operation].label)[:500],
				"arguments": {name: value for name, value in properties.items() if name not in blocked},
				"required": [name for name in required if name not in blocked],
				"effect": _(ACTIONS[operation].effect),
			}
		)

	return actions


@tool(requires_confirmation=True, confirm_prompt=describe_action)
def act(operation: str, arguments: dict | None = None, *, ctx: ToolContext) -> str:
	"""Make one change from list_actions as the signed-in user, after the user approves it."""
	operation = ACTION_NAMES.get(operation, "")
	function = ACTION_FUNCTIONS.get(operation)
	if function is None:
		return _(
			"Unknown change. Pass one of these names: {0}. Call list_actions for their arguments."
		).format(", ".join(ACTION_NAMES))

	if frappe.db.get_value("Flow Session", ctx.session_id, "approval_mode") != "Ask":
		return _("Compass only makes a change after you approve it in the chat.")

	target = get_action_target(operation, arguments)
	if target is None:
		return _("Compass could not find that resource in your teams.")

	if refusal := get_refusal(target["team"], ctx.user):
		return refusal

	# Flow commits a tool's writes: a change that fails part way must not leave its first writes.
	frappe.db.savepoint(ACTION_SAVEPOINT)
	try:
		# The card's checks run again: the record can change between the card and the approval.
		get_action_detail(operation, target, arguments)
		if not is_under_resource_limit(operation, target["name"]):
			return _("Compass already made this change to this {0} this hour. Try again later.").format(
				_(target["noun"])
			)

		cleaned = clean_arguments(function, arguments)
		if "team" in inspect.signature(function).parameters:
			cleaned["team"] = target["team"]
		result = run_action(function, cleaned)
	except READ_ERRORS as error:
		frappe.db.rollback(save_point=ACTION_SAVEPOINT)
		frappe.clear_messages()
		return _("The change failed: {0}").format(str(error)[:300])

	mark_queued_action(result)

	return json.dumps(result, default=str)[:MAX_RESULT_CHARACTERS]


def run_action(function: Callable, arguments: dict) -> dict:
	"""Run one endpoint as the user, and mark the events it writes now as made through Compass."""
	frappe.flags.compass_action = True
	try:
		return function(**arguments)
	finally:
		frappe.flags.compass_action = False


def mark_queued_action(result) -> None:
	"""Note on a queued action that the assistant made it, for the event its job writes later."""
	action = result.get("action") if isinstance(result, dict) else None
	if not action or is_compass_action(action) or not frappe.db.exists("Resource Action", action):
		return

	frappe.get_doc("Resource Action", action).add_comment("Info", COMPASS_NOTE)
