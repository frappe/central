from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import frappe
from frappe import _
from frappe.query_builder import DocType
from frappe.query_builder.functions import Min
from frappe.utils import add_days, flt, now_datetime
from pypika.queries import QueryBuilder
from pypika.terms import Criterion, Field

from central.billing.catalog.subscriptions import active_segments
from central.billing.revenue.exchange_rates import report_usd_to_inr, to_inr
from central.infrastructure.doctype.resource_action.resource_action import FAILED_STATES
from central.integrations.crm import CRMClient, CRMUnavailable

LOOKBACK_DAYS = 14
# Sites before this were never sent; the backfill starts here.
SYNC_START = "2026-12-10 00:00:00"
BATCH_SIZE = 100
FAILURES_BEFORE_STOP = 3
INTERNAL_DOMAINS = ("@frappe.io", "@frappecloud.com", "@erpnext.com")
NO_LEAD = ("Error", "Skipped")
LEAD_ERROR = "CRM Lead Creation from Central Error"
PAID_ERROR = "CRM Paid Update from Central Error"
# The Central Settings Products option that sends only ERPNext sites.
ERPNEXT_ONLY = "ERPNext Only"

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

# What a v1 signup tells CRM, and Central does not ask.
UNKNOWN_ANSWERS = ("state", "organization", "job_title", "industry", "employees")

SITE = DocType("Site")
TEAM = DocType("Team")
OWNER = DocType("User")
BILLING_PROFILE = DocType("Billing Profile")
SERVER = DocType("Virtual Machine")
SUBSCRIPTION = DocType("Subscription")
RESOURCE_ACTION = DocType("Resource Action")


def sync_crm_leads() -> None:
	"""Scheduled job: when Create CRM Leads is on, send new sites, and new servers with no site, to CRM
	as leads, then mark the CRM deal Won, or the lead Converted, for those that started to pay."""
	settings = frappe.get_cached_doc("Central Settings")
	if not settings.crm_lead_sync_enabled:
		return

	CRMLeadSync(CRMClient.from_settings(), settings.crm_lead_sync_products).run()


def retry_failed_crm_calls() -> None:
	"""Scheduled job: clear each Error, so the next sync sends that record to CRM again. A repeated lead
	is safe, because CRM knows its site. A lead older than the lookback keeps its Error."""
	if not frappe.get_cached_doc("Central Settings").crm_lead_sync_enabled:
		return

	for table in (SITE, SERVER):
		clear_error(table, table.crm_lead, table.creation > get_lookback_start())
		clear_error(table, table.crm_paid_update, has_lead(table))


class CRMLeadSync:
	"""One pass of the CRM lead sync over sites, and over servers that have no site. Each outcome is
	saved on its Site or Virtual Machine, so a record is sent once."""

	def __init__(self, client: CRMClient, products: str):
		self.client = client
		self.products = products

	def run(self) -> None:
		record_outcomes("Site", self.get_sites_without_lead(), self.create_lead, "crm_lead", LEAD_ERROR)
		record_outcomes("Site", self.get_paid_sites(), self.update_paid, "crm_paid_update", PAID_ERROR)
		if self.products != ERPNEXT_ONLY:
			servers = self.get_servers_without_lead()
			record_outcomes("Virtual Machine", servers, self.create_lead, "crm_lead", LEAD_ERROR)

		# A server sent before the switch to ERPNext Only still gets its paid update.
		servers = self.get_paid_servers()
		record_outcomes("Virtual Machine", servers, self.update_paid, "crm_paid_update", PAID_ERROR)

	def get_sites_without_lead(self) -> list[frappe._dict]:
		"""The oldest new sites with no CRM outcome, with their lead details and server creation time.
		A direct site has no product."""
		query = (
			select_new_records(SITE)
			.left_join(SERVER)
			.on(SERVER.name == SITE.server)
			.select(
				SITE.product,
				SITE.trial_state,
				SITE.trial_ends_on,
				SERVER.creation.as_("server_created_on"),
			)
		)
		if self.products == ERPNEXT_ONLY:
			query = query.where(SITE.product == "erpnext")
		return add_first_payments(query.run(as_dict=True))

	def get_servers_without_lead(self) -> list[frappe._dict]:
		"""The oldest new servers with no site and no CRM outcome, with their lead details. A server with
		a site is sent through its Site."""
		query = (
			select_new_records(SERVER)
			.select(SERVER.creation.as_("server_created_on"))
			.where(SERVER.has_site == 0)
		)
		return add_first_payments(query.run(as_dict=True))

	def create_lead(self, record: frappe._dict) -> str:
		"""Send the record's team owner to CRM as a lead. → the CRM Lead name, or Skipped.
		A site Converted without a trial belongs to a team that already pays: not a new lead."""
		if record.trial_state == "Converted" and not record.trial_ends_on:
			return "Skipped"
		if record.is_staging_trial or record.email.endswith(INTERNAL_DOMAINS):
			return "Skipped"
		# A direct site or a server is a new lead only when its team paid for nothing before this server.
		if not record.product and record.first_paid_on and record.first_paid_on < record.server_created_on:
			return "Skipped"

		return self.client.create_lead(get_signup(record))

	def get_paid_sites(self) -> list[frappe._dict]:
		"""The oldest paid sites with a CRM lead and no paid update yet, with their plan. A trial site pays
		once Converted, a direct site once its server has an enabled Subscription."""
		is_paid = (SITE.trial_state == "Converted") | (
			~is_set(SITE.product) & SITE.server.isin(select_subscribed_servers())
		)
		query = select_records_to_mark_paid(SITE).select(SITE.server, SITE.conversion_plan).where(is_paid)
		return add_monthly_amounts(add_plans(query.run(as_dict=True)))

	def get_paid_servers(self) -> list[frappe._dict]:
		"""The oldest servers with no site, a CRM lead, no paid update yet, and an enabled Subscription,
		with their plan."""
		query = (
			select_records_to_mark_paid(SERVER)
			.select(SERVER.name.as_("server"))
			.where((SERVER.has_site == 0) & SERVER.name.isin(select_subscribed_servers()))
		)
		return add_monthly_amounts(add_plans(query.run(as_dict=True)))

	def update_paid(self, record: frappe._dict) -> str:
		"""Mark the record's CRM deal Won, or its lead Converted when it has no deal. → the outcome."""
		deal = self.client.mark_paid(
			{
				"lead": record.crm_lead,
				"site": record.name,
				"team": record.team,
				"team_owner": record.email,
				"plan": record.plan or "",
				"monthly_amount": record.monthly_amount,
			}
		)
		return "Won" if deal else "Lead Converted"


def record_outcomes(
	doctype: str,
	records: list[frappe._dict],
	action: Callable[[frappe._dict], str],
	fieldname: str,
	title: str,
) -> None:
	"""Save `action`'s outcome on each record. A failed record keeps Error, its CRM Diagnostic and an
	Error Log, and does not stop the rest. When CRM is down, a record keeps no outcome, so the next run
	sends it again, and three such failures in a row end the run."""
	failures_in_a_row = 0
	for record in records:
		try:
			values = {fieldname: action(record)}
		except CRMUnavailable:
			failures_in_a_row += 1
			if failures_in_a_row == FAILURES_BEFORE_STOP:
				raise
			frappe.log_error(title=title, reference_doctype=doctype, reference_name=record.name)
			continue
		except Exception:
			frappe.log_error(title=title, reference_doctype=doctype, reference_name=record.name)
			values = {fieldname: "Error", "crm_diagnostic": f"{title}\n\n{frappe.get_traceback()}"}

		failures_in_a_row = 0
		frappe.db.set_value(doctype, record.name, values, update_modified=False)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep each outcome if a later record fails


def select_with_owner(table: DocType) -> QueryBuilder:
	"""One batch of the oldest records, each with its team owner's email. A record whose team or owner
	is gone still comes back, with no email, so its call fails and leaves an Error Log."""
	return (
		frappe.qb.from_(table)
		.left_join(TEAM)
		.on(TEAM.name == table.team)
		.left_join(OWNER)
		.on(OWNER.name == TEAM.owner_user)
		.select(table.name, table.team, OWNER.email)
		.orderby(table.creation)
		.limit(BATCH_SIZE)
	)


def select_new_records(table: DocType) -> QueryBuilder:
	"""The oldest records created since the sync start, inside the lookback, with no CRM outcome, each with
	the lead details of its team owner, in one query."""
	return (
		select_with_owner(table)
		.left_join(BILLING_PROFILE)
		.on(BILLING_PROFILE.team == table.team)
		.select(
			TEAM.is_staging_trial,
			TEAM.agreed_to_partner_consent,
			OWNER.first_name,
			OWNER.last_name,
			OWNER.phone,
			OWNER.mobile_no,
			BILLING_PROFILE.country,
		)
		.where(~is_set(table.crm_lead) & (table.creation > get_lookback_start()))
	)


def select_records_to_mark_paid(table: DocType) -> QueryBuilder:
	"""The oldest records sent as a lead with no paid update yet. A record never sent to CRM has no
	lead to update, so an empty CRM Lead is left out."""
	return (
		select_with_owner(table)
		.select(table.crm_lead)
		.where(has_lead(table))
		.where(~is_set(table.crm_paid_update))
	)


def select_subscribed_servers() -> QueryBuilder:
	return frappe.qb.from_(SUBSCRIPTION).select(SUBSCRIPTION.server_id).where(SUBSCRIPTION.enabled == 1)


def add_first_payments(records: list[frappe._dict]) -> list[frappe._dict]:
	"""Set on each record when its team's first Subscription was created, read once for the batch."""
	first_payments = get_first_payments({record.team for record in records if not record.product})
	for record in records:
		record.first_paid_on = first_payments.get(record.team)
	return records


def add_plans(records: list[frappe._dict]) -> list[frappe._dict]:
	"""Set on each record the title of its server's enabled Subscription plan, or of its trial's
	Conversion Plan. A plan's name can be a random ID, so CRM gets the title."""
	plans = get_enabled_plans([record.server for record in records])
	titles = dict(frappe.get_all("Plan", fields=["name", "title"], as_list=True))
	for record in records:
		plan = plans.get(record.server) or record.conversion_plan
		record.plan = titles.get(plan) or plan
	return records


def add_monthly_amounts(records: list[frappe._dict]) -> list[frappe._dict]:
	"""Set on each record what its team's enabled subscriptions cost a month in USD, as v1 sends it."""
	amounts = get_monthly_amounts({record.team for record in records})
	for record in records:
		record.monthly_amount = amounts.get(record.team, 0.0)
	return records


def get_monthly_amounts(teams: set[str]) -> dict[str, float]:
	"""The price per month of each team's enabled subscriptions, in USD at the rate of the reports."""
	if not teams:
		return {}

	amounts: dict[str, float] = {}
	for segment in active_segments({"team": ["in", list(teams)], "enabled": 1}):
		amounts[segment.team] = amounts.get(segment.team, 0.0) + get_usd(
			segment.locked_rate, segment.currency
		)
	return {team: flt(amount, 2) for team, amount in amounts.items()}


def get_usd(amount: float, currency: str) -> float:
	if currency == "USD" or not amount:
		return flt(amount)

	in_inr, usd_to_inr = to_inr(amount, currency), report_usd_to_inr()
	if in_inr is None or not usd_to_inr:
		frappe.throw(_("There is no rate to convert {0} to USD.").format(currency))
	return in_inr / usd_to_inr


def get_enabled_plans(servers: list[str]) -> dict[str, str]:
	"""The plan of each server's enabled Subscription, read once for the whole batch."""
	if not servers:
		return {}

	rows = frappe.get_all(
		"Subscription", filters={"server_id": ["in", servers], "enabled": 1}, fields=["server_id", "plan"]
	)
	return {row.server_id: row.plan for row in rows}


def get_first_payments(teams: set[str]) -> dict[str, datetime]:
	"""When each team's first Subscription was created, read once for the whole batch. A server whose
	creation failed also has a Subscription, but its team paid for nothing."""
	if not teams:
		return {}

	rows = (
		frappe.qb.from_(SUBSCRIPTION)
		.left_join(RESOURCE_ACTION)
		.on(
			(RESOURCE_ACTION.server == SUBSCRIPTION.server_id)
			& (RESOURCE_ACTION.action == "create")
			& RESOURCE_ACTION.status.isin(FAILED_STATES)
		)
		.select(SUBSCRIPTION.team, Min(SUBSCRIPTION.creation).as_("first_paid_on"))
		.where(SUBSCRIPTION.team.isin(teams) & RESOURCE_ACTION.name.isnull())
		.groupby(SUBSCRIPTION.team)
	).run(as_dict=True)
	return {row.team: row.first_paid_on for row in rows}


def get_signup(record: frappe._dict) -> dict:
	"""The values that Bridge's `leads.create_from_cloud` takes. It refuses a missing or an extra one."""
	first_name = (record.first_name or "").strip() or record.email.split("@")[0]
	last_name = (record.last_name or "").strip()
	# Central stores the full name in first_name.
	if not last_name and " " in first_name:
		first_name, last_name = first_name.split(" ", 1)

	is_app = record.product in APPS
	return {
		# CRM finds a repeated signup by this value, so it must be unique. A server title is not.
		"site": record.name,
		"source": "SaaS" if is_app else "FC",
		"app": APPS[record.product] if is_app else "Frappe Cloud",
		"first_name": first_name,
		"last_name": last_name,
		"email": record.email,
		"phone": record.phone or record.mobile_no or "",
		"country": record.country or "",
		# ISO, because a formatted date follows this site's day-first format and CRM reads it month-first.
		"trial_end_date": str(record.trial_ends_on) if record.trial_ends_on else "",
		"agreed_to_partner_consent": bool(record.agreed_to_partner_consent),
		"is_setup_complete": False,
		**dict.fromkeys(UNKNOWN_ANSWERS, ""),
	}


def clear_error(table: DocType, field: Field, condition: Criterion) -> None:
	"""Empty `field` and the CRM Diagnostic on the records that keep Error in `field`."""
	(
		frappe.qb.update(table)
		.set(field, None)
		.set(table.crm_diagnostic, None)
		.where((field == "Error") & condition)
	).run()


def get_lookback_start() -> str:
	return max(SYNC_START, str(add_days(now_datetime(), -LOOKBACK_DAYS)))


def has_lead(table: DocType) -> Criterion:
	return is_set(table.crm_lead) & table.crm_lead.notin(NO_LEAD)


def is_set(field: Field) -> Criterion:
	return field.isnotnull() & (field != "")
