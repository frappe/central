from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

import frappe
from frappe.query_builder import DocType
from frappe.query_builder.functions import IfNull, Min
from frappe.utils import add_days, escape_html, now_datetime
from pypika.queries import QueryBuilder
from pypika.terms import Criterion, Field

from central.infrastructure.doctype.resource_action.resource_action import FAILED_STATES
from central.integrations.crm import CRMClient

LOOKBACK_DAYS = 14
# Sites before this were never sent; the backfill starts here.
SYNC_START = "2026-12-10 00:00:00"
BATCH_SIZE = 100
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

SITE = DocType("Site")
TEAM = DocType("Team")
OWNER = DocType("User")
BILLING_PROFILE = DocType("Billing Profile")
SERVER = DocType("Virtual Machine")
SUBSCRIPTION = DocType("Subscription")
RESOURCE_ACTION = DocType("Resource Action")
# A discovered server can have no title; its name keeps the CRM account set.
SERVER_ACCOUNT = IfNull(SERVER.title, SERVER.name).as_("fc_account")


def sync_crm_leads() -> None:
	"""Scheduled job: when Create CRM Leads is on, send new sites, and new servers with no site, to CRM
	as leads, then mark the CRM deal Won, or the lead Converted, for those that started to pay."""
	settings = frappe.get_cached_doc("Central Settings")
	if not settings.crm_lead_sync_enabled:
		return

	CRMLeadSync(CRMClient.from_settings(), settings.crm_lead_sync_products).run()


def retry_failed_crm_calls() -> None:
	"""Scheduled job: clear each Error, so the next sync sends that record to CRM again. A repeated lead
	is safe, because CRM matches it by email. A lead older than the lookback keeps its Error."""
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
				SITE.name.as_("fc_account"),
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
			.select(SERVER_ACCOUNT, SERVER.creation.as_("server_created_on"))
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

		return self.client.create_lead(get_lead_data(record))

	def get_paid_sites(self) -> list[frappe._dict]:
		"""The oldest paid sites with a CRM lead and no paid update yet, with their plan. A trial site pays
		once Converted, a direct site once its server has an enabled Subscription."""
		is_paid = (SITE.trial_state == "Converted") | (
			~is_set(SITE.product) & SITE.server.isin(select_subscribed_servers())
		)
		query = (
			select_records_to_mark_paid(SITE)
			.select(SITE.server, SITE.conversion_plan, SITE.name.as_("fc_account"))
			.where(is_paid)
		)
		return add_plans(query.run(as_dict=True))

	def get_paid_servers(self) -> list[frappe._dict]:
		"""The oldest servers with no site, a CRM lead, no paid update yet, and an enabled Subscription,
		with their plan."""
		query = (
			select_records_to_mark_paid(SERVER)
			.select(SERVER.name.as_("server"), SERVER_ACCOUNT)
			.where((SERVER.has_site == 0) & SERVER.name.isin(select_subscribed_servers()))
		)
		return add_plans(query.run(as_dict=True))

	def update_paid(self, record: frappe._dict) -> str:
		"""Mark the record's CRM deal Won, or its lead Converted when it has no deal. A lead that Central
		did not create only gets a comment. → the outcome."""
		deal = self.client.find_deal(record.crm_lead)
		# CRM answers a new lead with an existing lead of the same email, such as a Frappe Cloud v1 lead.
		if self.client.get_lead_owner(record.crm_lead) != self.client.get_user():
			target = ("CRM Deal", deal) if deal else ("CRM Lead", record.crm_lead)
			self.client.add_comment(*target, get_paid_comment(record))
			return "Comment Added"

		if deal:
			values = {
				"status": "Won",
				"custom_plan": record.plan,
				"custom_site_url": record.fc_account,
				"custom_account_email_id": record.email,
			}
			self.client.update("CRM Deal", deal, values)
			return "Won"

		self.client.update("CRM Lead", record.crm_lead, {"status": "Converted", "custom_plan": record.plan})
		return "Lead Converted"


def record_outcomes(
	doctype: str,
	records: list[frappe._dict],
	action: Callable[[frappe._dict], str],
	fieldname: str,
	title: str,
) -> None:
	"""Save `action`'s outcome on each record. A failed record keeps Error, its CRM Diagnostic and an
	Error Log, and does not stop the rest."""
	for record in records:
		try:
			values = {fieldname: action(record)}
		except Exception:
			frappe.log_error(title=title, reference_doctype=doctype, reference_name=record.name)
			values = {fieldname: "Error", "crm_diagnostic": f"{title}\n\n{frappe.get_traceback()}"}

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


def get_lead_data(record: frappe._dict) -> dict:
	"""The lead fields CRM's `create_lead_from_fc` reads."""
	first_name = (record.first_name or "").strip() or record.email.split("@")[0]
	last_name = (record.last_name or "").strip()
	# Central stores the full name in first_name.
	if not last_name and " " in first_name:
		first_name, last_name = first_name.split(" ", 1)

	is_app = record.product in APPS
	return {
		"first_name": first_name,
		"last_name": last_name,
		"email": record.email,
		"country": record.country,
		"phone_number": record.phone or record.mobile_no,
		"source": "SaaS" if is_app else "FC",
		"app": APPS[record.product] if is_app else "Frappe Cloud",
		"fc_account": record.fc_account,
		"setup_wizard_complete": 0,
		"agreed_to_partner_consent": record.agreed_to_partner_consent,
		# ISO, because a formatted date follows this site's day-first format and CRM reads it month-first.
		"trial_end_date": str(record.trial_ends_on) if record.trial_ends_on else None,
	}


def get_paid_comment(record: frappe._dict) -> str:
	"""The comment CRM shows when a customer with an older lead starts to pay."""
	account, plan = escape_html(record.fc_account), escape_html(record.plan or "not known")
	return f"Started to pay on Frappe Cloud v2.<br>Account: {account}<br>Plan: {plan}"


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
