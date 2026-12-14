import frappe
from frappe.utils import get_email_address
from frappe.utils.telemetry import capture


def capture_trial_event(
	event: str, team: str, product: str | None, user: str | None = None, **properties
) -> None:
	"""Send one trial step to the Pulse signup funnel under the customer's team, once the step
	commits. A step that rolls back sends nothing. The user defaults to the team owner, and is
	named by email, like the signup events sent before the account exists."""
	user = get_email_address(user or frappe.get_cached_value("Team", team, "owner_user"))
	frappe.db.after_commit.add(
		lambda: capture(event, "central", user=user, team=team, properties={"product": product, **properties})
	)


def capture_team_event(event: str, team: str, **properties) -> None:
	"""Send a team step that has no site, such as a payment step, to the signup funnel. It
	carries the product of the team's first trial, so it joins that product's funnel."""
	capture_trial_event(event, team, get_trial_product(team), **properties)


def get_trial_product(team: str) -> str | None:
	"""The product of the team's first trial site, or None for a team that never had one."""
	sites = frappe.get_all(
		"Site",
		filters={"team": team, "product": ["is", "set"]},
		pluck="product",
		order_by="creation asc",
		limit=1,
	)
	return sites[0] if sites else None
