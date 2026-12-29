import frappe
from frappe import _
from frappe.utils import flt
from frappe.utils.translations import _lt

from central.billing.payments.settlement import is_behind_on_payment, require_good_standing
from central.errors import throw_action_error
from central.integrations.grove import GroveClient, GroveUnavailable
from central.services import ai
from central.services.doctype.ai_trial_key.ai_trial_key import AITrialKey
from central.signups.access import require_service_access
from central.utils.guards import require_capability

VIEW_DENIED = _lt("You can't view this team's AI. Ask a team admin to review your access.")
MANAGE_DENIED = _lt("You can't manage this team's AI. Ask a team admin to review your access.")
KEY_FIELDS = (
	"name",
	"title",
	"status",
	"creation",
	"masked",
	"geography",
	"gateway_url",
	"cap",
	"month_spent",
	"expires_at",
	"last_used",
)

# Grove owns the keys. Central keeps none: a secret is shown once, in the answer that mints it.


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("service:view", VIEW_DENIED)
def get_ai(team: str | None = None) -> dict:
	"""Whether AI is on for the team and, when it is, its spend and limits, this month's usage
	and the geographies a key may be minted in. `key_handover_pending` while a converted trial's
	key is on its way to the team: no key is created until it lands. `unavailable` while Grove is
	down or in maintenance: the page says so, and the keys keep working at the gateways."""
	service = ai.get_ai_service(team)
	if not service:
		return {"enabled": False}

	alert = {"key_cap_alert_percent": frappe.db.get_value("Team Service", service, "key_cap_alert_percent")}
	try:
		pending = AITrialKey.is_handover_pending(team)
		return {"enabled": True, "key_handover_pending": pending, **alert, **ai.get_overview(team)}
	except GroveUnavailable:
		return {"enabled": True, "unavailable": True, **alert}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("service:manage", MANAGE_DENIED)
def enable_ai(team: str | None = None) -> dict:
	"""Turn AI on for the team. Safe to repeat. Not on a free trial, nor while the team is
	behind on payment."""
	require_service_access(team)
	require_good_standing(team)
	return {"name": ai.enable(team)}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("service:view", VIEW_DENIED)
def list_api_keys(team: str | None = None) -> list[dict]:
	"""The team's keys, newest first, masked, each with its geography and the gateway it
	calls, its monthly cap, its spend this month, when it expires and the last UTC day it was used.
	Rate limits are the team's: the overview's `spend.limits`."""
	require_ai(team)
	keys = GroveClient.from_settings().get_figures(team)["keys"]
	return [{field: row.get(field) for field in KEY_FIELDS} for row in keys]


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("service:manage", MANAGE_DENIED)
def create_api_key(
	label: str, geography: str, cap: int, team: str | None = None, expiry: str | None = None
) -> dict:
	"""Mint a key for the team in `geography` with `cap` whole USD to spend a month, and return
	its secret. This is the only time it is shown. `models` is what it may call, for the quickstart.
	`expiry` is one of Grove's rules (1 Day, 7 Days, 14 Days, 30 Days), counted from the mint: Grove
	revokes the key then, and refuses any other rule. None or Never: the key does not expire.
	Refused while a converted trial's key is on its way to the team, and while the team is behind
	on payment."""
	require_ai(team)
	require_good_standing(team)
	if AITrialKey.is_handover_pending(team):
		frappe.throw(_("Your trial's API key is being moved to this team. Try again in a few minutes."))
	label = label.strip()
	if not label:
		frappe.throw(_("Enter a name for the API key so you can identify it later."))
	if not geography:
		frappe.throw(_("Pick a geography for the API key."))
	key = ai.create_key(team, label, geography, whole_dollars(cap), expiry)
	return {
		"name": key["name"],
		"label": label,
		"geography": key["geography"],
		"gateway_url": key["gateway_url"],
		"api_key": key["api_key"],
		"models": _get_models(team, key["geography"]),
	}


def _get_models(team: str, geography: str) -> list[dict]:
	"""The models for the quickstart, or none: the secret is shown once, and a failed read of what
	the key may call must not cost it. The Grove client has logged the failure already."""
	try:
		return ai.get_models(team, geography)
	except frappe.ValidationError:
		frappe.clear_last_message()
		return []


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("service:manage", MANAGE_DENIED)
def set_api_key_caps(team: str | None = None, caps: dict[str, int] | None = None) -> list[dict]:
	"""Set the monthly caps of several of the team's keys in one go, {key: whole USD}. Grove
	saves all or none: it refuses caps that add up past the tier's spend limit, and another
	team's key. While the team is behind on payment, a cap may only go down."""
	require_ai(team)
	caps = {key: whole_dollars(cap) for key, cap in (caps or {}).items()}
	_require_standing_to_raise(team, caps)
	rows = ai.set_key_caps(team, caps)
	return [{field: row.get(field) for field in KEY_FIELDS} for row in rows]


def _require_standing_to_raise(team: str, caps: dict[str, int]) -> None:
	"""Refuse a higher cap while the team is behind on payment. Grove is asked for the current
	caps only then, so a team that is paid up makes no extra call."""
	if not is_behind_on_payment(team):
		return
	current = {
		row["name"]: flt(row.get("cap")) for row in GroveClient.from_settings().get_figures(team)["keys"]
	}
	if any(cap > current.get(key, 0) for key, cap in caps.items()):
		throw_action_error("PAYMENT_OVERDUE")


def whole_dollars(cap: int | float | str | None) -> int:
	"""A monthly cap is whole US dollars, at least 1: a key at 0 is refused by its gateway. The
	console's inputs step by one; a fraction that still arrives is refused, not rounded."""
	value = flt(cap)
	if value != int(value):
		frappe.throw(_("A cap is whole US dollars."))
	if value < 1:
		frappe.throw(_("Set a monthly cap of at least $1: a key without one is refused."))
	return int(value)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("service:manage", MANAGE_DENIED)
def set_prompt_logging(enabled: bool, team: str | None = None) -> dict:
	"""Whether the gateways store the prompts and outputs of the team's keys, for a short time,
	so support can look into a request. Grove holds the setting; Central keeps no copy."""
	require_ai(team)
	return {"log_payloads": ai.set_prompt_logging(team, enabled)}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("service:manage", MANAGE_DENIED)
def set_secret_redaction(enabled: bool, team: str | None = None) -> dict:
	"""Whether the gateways replace an API key, token or private key in the team's prompts with a
	placeholder before the request reaches a model. Grove holds the setting; Central keeps no copy."""
	require_ai(team)
	return {"redact_secrets": ai.set_secret_redaction(team, enabled)}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("service:manage", MANAGE_DENIED)
def set_allowed_ips(allowed_ips: list[dict], team: str | None = None) -> dict:
	"""Replace the addresses the team's keys may be used from, none for anywhere. Grove holds
	the list; Central keeps no copy."""
	require_ai(team)
	return {"allowed_ips": ai.set_allowed_ips(team, allowed_ips)}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("service:manage", MANAGE_DENIED)
def set_key_cap_alert(percent: int, team: str | None = None) -> dict:
	"""Set the share of a key's monthly cap at which the team is told, 0 to turn it off."""
	require_ai(team)
	ai.set_key_cap_alert(team, percent)
	return {"key_cap_alert_percent": percent}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("service:view", VIEW_DENIED)
def pull_usage(team: str | None = None) -> dict:
	"""Ask Grove to pull the team's usage from its gateways now (the console's **Refresh usage**),
	so the spend, keys and usage reads that follow are of this moment. Grove allows 2 an hour per
	team."""
	require_ai(team)
	return GroveClient.from_settings().pull_usage(team)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("service:view", VIEW_DENIED)
def get_models(team: str | None = None, geography: str | None = None) -> list[dict]:
	"""The models the team's keys may call in `geography` (Grove's default when none)."""
	require_ai(team)
	return ai.get_models(team, geography or None)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability("service:manage", MANAGE_DENIED)
def revoke_api_key(team: str | None = None, key: str | None = None) -> dict:
	"""Revoke one of the team's keys. Grove refuses another team's key."""
	require_ai(team)
	ai.revoke_key(team, key)

	return {"name": key}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability("service:view", VIEW_DENIED)
def get_usage(team: str | None = None, period: str = "Last 7 Days", key: str | None = None) -> dict:
	"""What the team used over a period, or through one of its keys: requests and cost, in
	total, per model, and per day."""
	require_ai(team)
	return ai.get_usage_report(team, period, get_key_hash(team, key) if key else None)


def require_ai(team: str) -> None:
	if not ai.get_ai_service(team):
		frappe.throw(_("AI is not enabled for this team. Ask a team admin to enable it on the LLM page."))


def get_key_hash(team: str, key: str) -> str:
	"""The hash Grove narrows usage by, for one of the team's own keys."""
	for row in GroveClient.from_settings().get_figures(team)["keys"]:
		if row["name"] == key:
			return row["key_hash"]
	frappe.throw(
		_(
			"This API key is not available on this team. Refresh the API keys list and select a key from this team."
		),
		frappe.DoesNotExistError,
	)
