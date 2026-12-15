from __future__ import annotations

from collections.abc import Callable

import frappe
from frappe import _
from frappe.query_builder import DocType
from frappe.utils import add_days, now_datetime
from pypika.terms import Criterion, Field

from central.integrations.crm import CRMClient, CRMRequestFailed

LOOKBACK_DAYS = 7
# Sites before this were never sent; the backfill starts here.
SYNC_START = "2026-12-10 00:00:00"
BATCH_SIZE = 100
INTERNAL_DOMAINS = ("@frappe.io", "@frappecloud.com", "@erpnext.com")
NO_LEAD = ("Error", "Skipped")

# The app names CRM Deal accepts. Other products go in as "Frappe Cloud".
APPS = {
	"erpnext": "ERPNext",
	"hrms": "Frappe HR",
	"lms": "Frappe Learning",
	"crm": "Frappe CRM",
	"helpdesk": "Frappe Helpdesk",
	"insights": "Frappe Insights",
	"builder": "Frappe Builder",
	"gameplan": "Gameplan",
	"lending": "Frappe Lending",
	"raven": "Raven",
}

SITE = DocType("Site")
TEAM = DocType("Team")
OWNER = DocType("User")
BILLING_PROFILE = DocType("Billing Profile")


def sync_crm_leads() -> None:
	"""Scheduled job: when Create CRM Leads is on, send new product sites to CRM as leads, then
	mark the CRM deal Won, or the lead Converted, for sites whose trial converted."""
	settings = frappe.get_cached_doc("Central Settings")
	if not settings.crm_lead_sync_enabled:
		return

	CRMLeadSync(CRMClient.from_settings(), settings.crm_lead_sync_products).run()


class CRMLeadSync:
	"""One pass of the CRM lead sync. Each site's outcome is saved on the Site, so a site is sent once."""

	def __init__(self, client: CRMClient, products: str):
		self.client = client
		self.products = products

	def run(self) -> None:
		record_outcomes(
			self.get_sites_without_lead(),
			self.create_lead,
			"crm_lead",
			"CRM Lead Creation from Central Error",
		)
		record_outcomes(
			self.get_paid_sites(), self.update_paid, "crm_paid_update", "CRM Paid Update from Central Error"
		)

	def get_sites_without_lead(self) -> list[frappe._dict]:
		"""The oldest product sites created since the sync start, in the last week, with no CRM outcome,
		each with its team, owner and billing country, in one query."""
		since = max(SYNC_START, str(add_days(now_datetime(), -LOOKBACK_DAYS)))
		product = SITE.product == "erpnext" if self.products == "ERPNext Only" else is_set(SITE.product)

		query = (
			select_sites_with_owner()
			.left_join(BILLING_PROFILE)
			.on(BILLING_PROFILE.team == SITE.team)
			.select(
				SITE.product,
				SITE.trial_state,
				SITE.trial_ends_on,
				TEAM.is_staging_trial,
				TEAM.agreed_to_partner_consent,
				OWNER.first_name,
				OWNER.last_name,
				OWNER.phone,
				OWNER.mobile_no,
				BILLING_PROFILE.country,
			)
			.where(product & ~is_set(SITE.crm_lead) & (SITE.creation > since))
		)
		return query.run(as_dict=True)

	def create_lead(self, site: frappe._dict) -> str:
		"""Send the site's owner to CRM as a lead. → the CRM Lead name, or Skipped.
		A site Converted without a trial belongs to a team that already pays: not a new lead."""
		if site.trial_state == "Converted" and not site.trial_ends_on:
			return "Skipped"
		if site.is_staging_trial or site.email.endswith(INTERNAL_DOMAINS):
			return "Skipped"

		return self.client.create_lead(get_lead_data(site))

	def get_paid_sites(self) -> list[frappe._dict]:
		"""The oldest converted sites with a CRM lead and no paid update yet, each with its owner's email
		and plan. A site never sent to CRM has no lead to update, so an empty CRM Lead is left out."""
		query = (
			select_sites_with_owner()
			.select(SITE.server, SITE.crm_lead, SITE.conversion_plan)
			.where(is_set(SITE.crm_lead) & SITE.crm_lead.notin(NO_LEAD))
			.where((SITE.trial_state == "Converted") & ~is_set(SITE.crm_paid_update))
		)
		sites = query.run(as_dict=True)

		plans = get_enabled_plans([site.server for site in sites])
		for site in sites:
			site.plan = plans.get(site.server) or site.conversion_plan
		return sites

	def update_paid(self, site: frappe._dict) -> str:
		"""Mark the site's CRM deal Won, or its lead Converted when it has no deal. → the outcome.
		A site with no owner email stops here: finding a deal by an empty email could match another customer's."""
		if not site.email:
			raise CRMRequestFailed(_("Site {0} has no team owner email.").format(site.name))

		deal = self.client.find_deal(site.crm_lead, site.email)
		if deal:
			values = {
				"status": "Won",
				"custom_plan": site.plan,
				"custom_site_url": site.name,
				"custom_account_email_id": site.email,
			}
			self.client.update("CRM Deal", deal, values)
			return "Won"

		self.client.update("CRM Lead", site.crm_lead, {"status": "Converted", "custom_plan": site.plan})
		return "Lead Converted"


def record_outcomes(
	sites: list[frappe._dict], action: Callable[[frappe._dict], str], fieldname: str, title: str
) -> None:
	"""Save `action`'s outcome on each site. One failed site is logged as Error and does not stop the rest."""
	for site in sites:
		try:
			outcome = action(site)
		except Exception:
			outcome = "Error"
			frappe.log_error(title=title, reference_doctype="Site", reference_name=site.name)

		frappe.db.set_value("Site", site.name, fieldname, outcome, update_modified=False)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep each site's outcome if a later site fails


def select_sites_with_owner():
	"""One batch of the oldest sites, each with its team owner's email. A site whose team or owner is
	gone still comes back, with no email, so its call fails and leaves an Error Log."""
	return (
		frappe.qb.from_(SITE)
		.left_join(TEAM)
		.on(TEAM.name == SITE.team)
		.left_join(OWNER)
		.on(OWNER.name == TEAM.owner_user)
		.select(SITE.name, SITE.team, OWNER.email)
		.orderby(SITE.creation)
		.limit(BATCH_SIZE)
	)


def get_enabled_plans(servers: list[str]) -> dict[str, str]:
	"""The plan of each server's enabled Subscription, read once for the whole batch."""
	if not servers:
		return {}

	rows = frappe.get_all(
		"Subscription", filters={"server_id": ["in", servers], "enabled": 1}, fields=["server_id", "plan"]
	)
	return {row.server_id: row.plan for row in rows}


def is_set(field: Field) -> Criterion:
	return field.isnotnull() & (field != "")


def get_lead_data(site: frappe._dict) -> dict:
	"""The lead fields CRM's `create_lead_from_fc` reads."""
	first_name = (site.first_name or "").strip() or site.email.split("@")[0]
	last_name = (site.last_name or "").strip()
	# Central stores the full name in first_name.
	if not last_name and " " in first_name:
		first_name, last_name = first_name.split(" ", 1)

	is_app = site.product in APPS
	return {
		"first_name": first_name,
		"last_name": last_name,
		"email": site.email,
		"country": site.country,
		"phone_number": site.phone or site.mobile_no,
		"source": "SaaS" if is_app else "FC",
		"app": APPS[site.product] if is_app else "Frappe Cloud",
		"fc_account": site.name,
		"setup_wizard_complete": 0,
		"agreed_to_partner_consent": site.agreed_to_partner_consent,
		# ISO, because a formatted date follows this site's day-first format and CRM reads it month-first.
		"trial_end_date": str(site.trial_ends_on) if site.trial_ends_on else None,
	}
