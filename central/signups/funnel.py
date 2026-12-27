import frappe
from frappe.utils import get_email_address
from frappe.utils.telemetry import capture


def capture_trial_event(
	event: str,
	team: str,
	product: str | None,
	user: str | None = None,
	site: str | None = None,
	**properties,
) -> None:
	"""Send one trial step to the Pulse signup funnel under the customer's team, once the step
	commits. A step that rolls back sends nothing. The user defaults to the team owner, and is
	named by email, like the signup events sent before the account exists. The event carries the
	site's hostname, so it joins the events the site sends itself."""
	user = get_email_address(user or frappe.get_cached_value("Team", team, "owner_user"))
	hostname = get_site_hostname(site or get_trial_site(team))
	frappe.db.after_commit.add(
		lambda: capture(
			event,
			"central",
			user=user,
			team=team,
			site=hostname,
			properties={"product": product, **properties},
		)
	)


def capture_team_event(event: str, team: str, **properties) -> None:
	"""Send a team step that has no site, such as a payment step, to the signup funnel. It
	carries the product and the site of the team's first trial, so it joins that funnel."""
	site = get_trial_site(team)
	product = frappe.db.get_value("Site", site, "product") if site else None
	capture_trial_event(event, team, product, site=site, **properties)


def get_trial_site(team: str) -> str | None:
	"""The team's first trial site, or None for a team that never had one."""
	sites = frappe.get_all(
		"Site",
		filters={"team": team, "product": ["is", "set"]},
		pluck="name",
		order_by="creation asc",
		limit=1,
	)
	return sites[0] if sites else None


def get_site_hostname(site: str | None) -> str | None:
	"""The name the site itself reports to Pulse: the customer's hostname once the rename has
	landed, and Central's name for it until then. None leaves Pulse to name the sender."""
	if not site:
		return None
	from central.infrastructure.doctype.site.site import Site

	subdomain, renamed_at = frappe.db.get_value("Site", site, ["subdomain", "renamed_at"]) or (None, None)
	return Site.get_primary_url(site, subdomain, renamed_at).removeprefix("https://")
