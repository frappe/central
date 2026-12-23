import frappe
from frappe.utils.translations import N_

# The feed matches this text, so it is not translated.
COMPASS_NOTE = "Changed through Compass."


def is_compass_action(action: str) -> bool:
	"""Whether Compass queued this Resource Action, which it notes on the record."""
	return bool(
		frappe.db.exists(
			"Comment",
			{"reference_doctype": "Resource Action", "reference_name": action, "content": COMPASS_NOTE},
		)
	)


def get_compass_events(events: list[dict], action: str | None = None) -> list[dict]:
	"""The events, each with a "Via: Compass" detail when Compass made the change, in this request
	or by queuing the action."""
	if not (frappe.flags.compass_action or (action and is_compass_action(action))):
		return events

	return [mark_via_compass(event) for event in events]


def mark_via_compass(event: dict) -> dict:
	details = frappe.parse_json(event.get("details") or "[]")
	details.append({"label": N_("Via"), "from": None, "to": "Compass"})
	return {**event, "details": frappe.as_json(details)}
