import json
import re

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils.translations import _lt
from werkzeug.utils import secure_filename
from werkzeug.wrappers import Response

from central.api.models.sites import (
	AppInstallProgress,
	CreateTrialTeamResponse,
	InstallTrialAppResponse,
	OnboardingStatus,
	OpenTrial,
	SiteDomain,
	SiteState,
	SubdomainAvailability,
)
from central.errors import handle_resource_operation
from central.iam import can
from central.infrastructure.doctype.resource_action.resource_action import (
	PENDING_STATES,
	STATUS_FIELDS,
	action_status,
)
from central.infrastructure.doctype.site.site import Site
from central.integrations.pilot import PilotLoginPending, is_site_reachable
from central.server_models import ActionStatus
from central.signups.journey import ACTION_FIELDS, SetupJourney
from central.utils.guards import require_capability

BACKUP_CHUNK_BYTES = 1024 * 1024
SINGLE_BYTE_RANGE = re.compile(r"bytes=(\d+-\d*|-\d+)")
# A browser resumes a download only from a response with a validator, and sends it back as If-Range.
RESUME_REQUEST_HEADERS = ("Range", "If-Range")
RESUME_RESPONSE_HEADERS = ("Content-Length", "Content-Range", "Accept-Ranges", "ETag", "Last-Modified")


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability(
	"server:create", _lt("You can't create sites for this Team. Ask a team admin to review your access.")
)
def site_domain(team: str | None = None, product: str | None = None) -> SiteDomain:
	"""The zone a new site of this product is named in, so the console can show the suffix as
	they type. It is the zone of the region that the trial is then created in. It also gives a
	free name to prefill, or None."""
	from central.signups.doctype.product.product import get_signup_product
	from central.site_provisioning import get_suggested_subdomain, trial_zone

	signup_product = get_signup_product(product) if product else None
	return {
		"domain": trial_zone(team, signup_product),
		"suggested_subdomain": get_suggested_subdomain(frappe.session.user),
	}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability(
	"server:create", _lt("You can't create sites for this Team. Ask a team admin to review your access.")
)
def get_open_trial(team: str | None = None) -> OpenTrial | None:
	"""The owner's open free trial, so the signup page offers that site before it asks for a new one."""
	from central.signups.eligibility import get_open_trial_summary

	return get_open_trial_summary(team)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability(
	"server:create", _lt("You can't create sites for this Team. Ask a team admin to review your access.")
)
def install_trial_app(product: str, team: str | None = None) -> InstallTrialAppResponse:
	"""Install a product's app on the owner's open trial site, instead of a second free trial.
	Returns `site`, the bench's name for it, and `task_id` for `get_trial_app_install`."""
	from central.signups.app_install import TrialAppInstall

	return TrialAppInstall(authorized_open_trial(team), product).start()


# A POST, because a failed install leaves its reason on the Site and Frappe rolls back a GET.
@frappe.whitelist(methods=["POST"], allow_website_user=True)
@require_capability(
	"server:create", _lt("You can't create sites for this Team. Ask a team admin to review your access.")
)
def get_trial_app_install(
	site: str, task_id: str, product: str, team: str | None = None
) -> AppInstallProgress:
	"""The progress of an app install on the owner's open trial site. See `TrialAppInstall.get_progress`."""
	from central.signups.app_install import TrialAppInstall

	return TrialAppInstall(authorized_open_trial(team), product).get_progress(site, task_id)


def authorized_open_trial(team: str):
	"""The owner's open trial, once the caller may sign in to its site. It may be on another team of the owner."""
	from central.signups.eligibility import get_open_trial_of_owner
	from central.signups.trial import Trial

	trial = get_open_trial_of_owner(team)
	if not trial:
		frappe.throw(_("You have no free trial site to add an app to."))

	return Trial(authorized_site(trial.site.name, "server:console"))


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability(
	"server:create", _lt("You can't create sites for this Team. Ask a team admin to review your access.")
)
def check_subdomain(subdomain: str, team: str | None = None) -> SubdomainAvailability:
	"""Whether a name is free, while the customer is still typing it."""
	from central.site_provisioning import subdomain_availability

	return subdomain_availability(subdomain)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def create_trial_team(
	utm_source: str | None = None,
	utm_medium: str | None = None,
	utm_campaign: str | None = None,
	referrer: str | None = None,
	product: str | None = None,
	team: str | None = None,
) -> CreateTrialTeamResponse:
	"""The team the trial funnel uses, before it asks for a site name: `team` when the caller can
	create servers there, else another such team, else a new one. The browser sends how the
	signup first arrived, which a new team keeps."""
	from central.site_provisioning import create_trial_team as create

	attribution = {
		"utm_source": utm_source,
		"utm_medium": utm_medium,
		"utm_campaign": utm_campaign,
		"referrer": referrer,
		"product": product,
	}

	return {"team": create(frappe.session.user, attribution, team)}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
def create_trial_site(
	subdomain: str,
	request_key: str,
	product: str,
	team: str | None = None,
) -> ActionStatus:
	"""Start a product's trial site under a name the customer chose. Gated on `server:create`."""
	from central.site_provisioning import create_trial_site as start

	return start(team, subdomain, request_key, product)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
def claim_site(name: str, return_to: str | None = None) -> SiteState:
	"""Return a login for the new site and schedule its rename to the customer's hostname.
	A failed login leaves the site unclaimed, so the console can try again. `return_to` is
	the AI app a connector sign in goes back to."""
	site = authorized_site(name, "server:console")
	site.require_live()
	state = site_state(site, return_to=return_to)
	# A connector without a site user only gets the site's address back, which is no sign in.
	signs_in = not return_to or site.get_login_user(frappe.session.user)[0]
	if state["login_url"] and signs_in:
		site.mark_claimed()

	return state


# nosemgrep: guest-whitelisted-method -- the signed link is checked in PlanChange.from_signed_link.
@frappe.whitelist(allow_guest=True, methods=["GET"])
# Counted per link, not per address: one open page polls about 20 times a minute, and many
# people behind one office address can each follow their own change.
@rate_limit(key="action", limit=60, seconds=60, ip_based=False)
def plan_change_progress(action: str, site: str, signature: str) -> dict:
	"""Progress of a site's plan change, for the public waiting page."""
	from central.infrastructure.doctype.site.plan_change import PlanChange

	return PlanChange.from_signed_link(action, site, signature).get_progress()


@frappe.whitelist(methods=["GET"], allow_website_user=True)
def get_site(name: str) -> SiteState:
	"""Return one site's state without creating a remote Administrator session."""
	return site_state(authorized_site(name, "server:view"), with_login=False)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def login_site(name: str, product: str | None = None, return_to: str | None = None) -> SiteState:
	"""Create a one-time site login. It signs in as Administrator, so it needs `server:console`.
	It lands on the page of `product` when given, such as an app just installed on the site.
	`return_to` is the AI app a connector sign in goes back to."""
	site = authorized_site(name, "server:console")
	site.require_live()
	return site_state(site, with_login=True, product=product, return_to=return_to)


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability(
	"server:console", _lt("You can't sign in to this team's sites. Ask a team admin to review your access.")
)
def connector_sites(team: str | None = None) -> list[dict]:
	"""The team's live sites the caller may sign in to, for an AI app's connector to pick from."""
	user = frappe.session.user
	rows = [
		row
		for row in frappe.get_list(
			"Site",
			filters={"team": team, "server.status": ["!=", "Terminated"]},
			fields=[
				"name",
				"subdomain",
				"renamed_at",
				"server",
				"claimed_at",
				"server.title as server_title",
				"server.region as region",
			],
			order_by="creation desc",
		)
		if can(user, team, "server:console", server=row.server)
	]
	# Region is a shared catalog, not team data, so one lookup covers every row.
	region_names = dict(
		frappe.get_all(
			"Region",
			filters={"name": ["in", list({row.region for row in rows if row.region})]},
			fields=["name", "display_name"],
			as_list=True,
		)
	)
	return [connector_site(row, region_names) for row in rows]


def connector_site(row: frappe._dict, region_names: dict[str, str]) -> dict:
	"""A site as the picker shows it: its server's title, its address, its region and whether it was claimed."""
	return {
		"name": row.name,
		"title": row.server_title,
		"url": Site.get_primary_url(row.name, row.subdomain, row.renamed_at),
		"region": region_names.get(row.region) or row.region,
		"claimed": bool(row.claimed_at),
	}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
@require_capability(
	"server:view", _lt("You can't view this team's sites. Ask a team admin to review your access.")
)
def onboarding_status(team: str | None = None, product: str | None = None) -> OnboardingStatus:
	"""Resume this product's site or creation within the authorized team, with the journey the
	waiting page follows, and whether a new site of this product would be a free trial."""
	from central.signups.doctype.product.product import get_signup_product
	from central.signups.eligibility import is_free_trial_creation

	site, action = find_onboarding(team, product)
	state = site_state(site, with_login=False) if site else None
	creation = (
		action_status(action)
		if not site and action and action.status in (*PENDING_STATES, "Failed", "Timed Out")
		else None
	)
	is_free_trial = is_free_trial_creation(team, product)
	if not state and not creation:
		# A new site needs a product that still takes signups. A started one resumes regardless.
		if product:
			get_signup_product(product)
		return {"site": None, "creation": None, "journey": None, "is_free_trial": is_free_trial}

	journey = SetupJourney(action, site, state)
	return {"site": state, "creation": creation, "journey": journey.as_dict(), "is_free_trial": is_free_trial}


def find_onboarding(team: str | None, product: str | None) -> tuple[Site | None, frappe._dict | None]:
	"""The signup's site, once it exists, and the creation request that started it."""
	if product:
		if not frappe.db.exists("Product", product):
			frappe.throw(_("This product is not available for signup."))
		sites = frappe.get_list(
			"Site",
			filters={"team": team, "product": product, "server.status": ["!=", "Terminated"]},
			pluck="name",
			order_by="creation desc",
			limit=1,
		)
		if sites:
			site = authorized_site(sites[0], "server:view")
			return site, latest_creation({"team": team, "server": site.server})

	action = latest_creation(
		{"team": team, "requested_by": frappe.session.user, "product": product or ["is", "not set"]}
	)
	name = (
		frappe.db.get_value("Site", {"server": action.server}, "name") if action and action.server else None
	)
	if not name:
		return None, action

	site = authorized_site(name, "server:view")
	if site.status == "Terminated":
		return None, None
	return site, action


def latest_creation(filters: dict) -> frappe._dict | None:
	rows = frappe.get_list(
		"Resource Action",
		filters={**filters, "resource_type": "Site", "action": "create"},
		fields=list({*STATUS_FIELDS, *ACTION_FIELDS}),
		order_by="creation desc",
		limit=1,
	)
	return rows[0] if rows else None


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@handle_resource_operation
def terminate_site(name: str) -> ActionStatus:
	"""Terminate a site by terminating the machine it is. Gated on `server:terminate`."""
	from central.resource_actions import submit_command

	site = authorized_site(name, "server:terminate")

	return submit_command("terminate", site.team, site.server)


@frappe.whitelist(methods=["POST"], allow_website_user=True)
# Each backup wakes the server and copies the whole site.
@rate_limit(key="name", limit=6, seconds=60 * 60, ip_based=False)
def backup_trial_site(name: str) -> dict:
	"""Take a backup of an ended trial's site, for its team to download. Gated on
	`server:snapshot`. `get_trial_site_backup` shows it once it is taken, or that it failed."""
	from central.signups.trial import Trial

	Trial(authorized_site(name, "server:snapshot")).queue_backup()
	return {"queued": True}


@frappe.whitelist(methods=["GET"], allow_website_user=True)
def get_trial_site_backup(name: str) -> dict:
	"""The newest backup of an ended trial's site, and whether the backup last asked for failed.
	Gated on `server:snapshot`."""
	from central.signups.trial import Trial

	return Trial(authorized_site(name, "server:snapshot")).get_backup_status()


@frappe.whitelist(methods=["GET"], allow_website_user=True)
def download_trial_site_backup(name: str, timestamp: str, file_id: str) -> Response:
	"""Send one backup file of an ended trial's site to the browser. Central streams it from the
	server, because the trial has no bucket to sign a link for. For the site config file, it sends
	the config that a restore needs: only the encryption keys. Gated on `server:snapshot`."""
	from central.signups.trial import Trial, get_encryption_keys

	resume = {
		header: value for header in RESUME_REQUEST_HEADERS if (value := frappe.get_request_header(header))
	}
	# One plain byte range is all a browser sends to resume. Anything else gets the whole file.
	if not SINGLE_BYTE_RANGE.fullmatch(resume.get("Range", "")):
		resume = {}

	file, upstream = Trial(authorized_site(name, "server:snapshot")).open_backup_file(
		timestamp, file_id, resume
	)
	headers = {"Content-Disposition": f'attachment; filename="{secure_filename(file_id)}"'}
	if file["kind"] == "site_config":
		with upstream:
			keys = get_encryption_keys(upstream.json())
		return Response(json.dumps(keys, indent=1), content_type="application/json", headers=headers)

	response = Response(
		upstream.iter_content(BACKUP_CHUNK_BYTES),
		status=upstream.status_code,
		content_type="application/octet-stream",
		headers=headers,
		direct_passthrough=True,
	)
	for header in RESUME_RESPONSE_HEADERS:
		if value := upstream.headers.get(header):
			response.headers[header] = value
	# nginx keeps at most 1 GB of a buffered response, so a large file streams through unbuffered.
	response.headers["X-Accel-Buffering"] = "no"
	response.call_on_close(upstream.close)
	return response


def site_state(
	site: Site, with_login: bool = True, product: str | None = None, return_to: str | None = None
) -> dict:
	"""The site's readiness: its machine is awake and the site answers.
	A login is minted only when asked, because each one starts a real Administrator session.
	Only the POST calls that ask for a login record readiness, because Frappe rolls back a GET."""
	status = site.status
	ready = is_site_reachable(site.url)
	if ready and with_login:
		site.record_ready()
	login_url = None
	# A busy machine can miss one probe, so a login it could not try yet is retried, not failed.
	login_pending = with_login and not ready
	if ready and with_login:
		try:
			login_url = site.get_login_url(frappe.session.user, product, return_to)
		except PilotLoginPending:
			login_pending = True

	return {
		"name": site.name,
		"status": status,
		"url": site.primary_url,
		"ready": ready,
		"login_url": login_url,
		"login_pending": login_pending,
		"claimed": bool(site.claimed_at),
	}


def authorized_site(name: str, capability: str) -> Site:
	"""The Site document, once the caller holds `capability` on the server the site runs on."""
	row = frappe.db.get_value("Site", name, ["team", "server"], as_dict=True)
	# One answer for a missing site and a foreign one, so a name cannot be probed.
	if not row or not row.team or not can(frappe.session.user, row.team, capability, server=row.server):
		frappe.throw(
			_("You can't manage this site. Ask a team admin to review your access."), frappe.PermissionError
		)

	site = frappe.get_doc("Site", name)
	site.check_permission("read")

	return site
