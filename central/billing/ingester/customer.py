# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Keep a team's customer, address and contact in the accounting system in step
with its Billing Profile.

A sync is a chain of background jobs, one step each. Creating a record is a step,
so its id commits at the end of that job, and a failed step resumes from the last
id instead of creating the customer again.
"""

from urllib.parse import quote

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce
from pypika.terms import Criterion, ExistsCriterion

from central.billing.doctype.billing_event import billing_event
from central.billing.ingester import connection
from central.billing.ingester.connection import enabled, get, is_automatic, post, put
from central.billing.ingester.customer_match import emails_of, find_existing, match_customer
from central.billing.ingester.locks import hold_until_transaction_ends, lock_name
from central.billing.states import record_event

CUSTOMER_SYNC = "Customer Sync"
_SYNC_STEP = "customer_sync_step"

# Changes to these are what the accounting system needs to hear about.
SYNCED_FIELDS = (
	"legal_name",
	"email",
	"phone",
	"gstin",
	"address_line1",
	"address_line2",
	"city",
	"state",
	"country",
	"pincode",
)

PENDING_BATCH = 100
# Fields of a child row that the accounting system sets itself.
ROW_META = (
	"name",
	"idx",
	"parent",
	"parentfield",
	"parenttype",
	"doctype",
	"owner",
	"creation",
	"modified",
	"modified_by",
	"docstatus",
)


def enqueue_sync(profile) -> None:
	"""Queue a sync for a complete, real profile whose synced details changed."""
	if not is_automatic() or not is_sync_allowed(profile):
		return
	if profile.profile_id and not any(profile.has_value_changed(f) for f in SYNCED_FIELDS):
		return
	_enqueue(profile.team)


def sync_customer_profile(team: str) -> None:
	"""Background job: take the team's next sync step, then queue the one after.

	The team's lock is taken before anything is read and held until this job's
	transaction ends, so the next sync to get it sees every id this one wrote.
	"""
	if not hold_until_transaction_ends(f"customer-sync::{team}"):
		return  # another step for this team is running and queues what follows
	profile = frappe.get_doc("Billing Profile", team)
	if not is_sync_allowed(profile):
		return
	frappe.db.savepoint(_SYNC_STEP)
	try:
		following = take_next_step(profile)
	except (frappe.QueryDeadlockError, frappe.QueryTimeoutError):
		raise  # the job runner retries lock contention within seconds
	except Exception as error:
		# Not re-raised: the job's own commit keeps the failure event. The daily pending sweep
		# retries a record that is still missing.
		frappe.db.rollback(save_point=_SYNC_STEP)
		frappe.log_error(
			title=f"Customer sync failed for {team}", reference_doctype="Billing Profile", reference_name=team
		)
		record_event(
			profile,
			"Customer Sync Failed",
			reason=str(error)[:500],
			category=CUSTOMER_SYNC,
			outcome=billing_event.FAILED,
		)
		return
	if following and is_automatic():
		# Each step has its own job id: this job is still running when it queues the next,
		# and a shared id would be dropped as a duplicate of itself.
		_enqueue(profile.team, job_id=f"customer-sync::{profile.team}::{following}")


def take_next_step(profile) -> str | None:
	"""Make the next missing record, or update all three. Returns the step that follows, if any."""
	team = profile.team
	if not profile.profile_id:
		if match := find_existing(profile):
			_use(profile, match)  # made before, by Press v1 or by hand
		else:
			_create(profile, "profile_id", "Customer", customer_payload)
		following = _first_missing(profile) or "update"
	elif not profile.address_id:
		_create(profile, "address_id", "Address", address_payload)
		following = "contact"
	elif not profile.contact_id:
		_create(profile, "contact_id", "Contact", contact_payload)
		# A last update pass also catches profile edits made while the records were created.
		following = "update"
	else:
		update_customer_profile(profile)
		record_event(profile, "Customer Sync Succeeded", category=CUSTOMER_SYNC)
		_release_held_drafts(team)
		return None
	return following


def update_customer_profile(profile) -> None:
	"""Bring all three records up to date. Safe to repeat.

	The address and contact keep what they had that Central does not send: their other links,
	and the contact's other emails and phones. A record made by Press v1 may carry them."""
	put(_resource("Customer", profile.profile_id), customer_payload(profile))
	put(
		_resource("Address", profile.address_id),
		_keeping(address_payload(profile), "Address", profile.address_id),
	)
	put(
		_resource("Contact", profile.contact_id),
		_keeping(contact_payload(profile), "Contact", profile.contact_id),
	)


def use_customer(team: str, customer: str) -> None:
	"""For an operator: use this existing customer for the team, with its address and contact if they match."""
	profile = frappe.get_doc("Billing Profile", team)
	if profile.profile_id:
		# Its invoices and advances are already filed under that customer.
		frappe.throw(
			_("Team {0} already uses customer {1} in the accounting system.").format(team, profile.profile_id)
		)
	_use(profile, match_customer(profile, customer))


def _use(profile, match) -> None:
	profile.db_set(
		{"profile_id": match.customer, "address_id": match.address, "contact_id": match.contact},
		update_modified=False,
	)
	record_event(profile, "Customer Reused", reason=match.customer, category=CUSTOMER_SYNC)


def _first_missing(profile) -> str | None:
	if not profile.address_id:
		return "address"
	if not profile.contact_id:
		return "contact"
	return None


def _keeping(payload: dict, doctype: str, name: str) -> dict:
	"""`payload` with the rows the record has that the payload does not, so a save adds and never drops."""
	existing = connection.fetch(doctype, name) or {}
	for table, key in (("links", "link_name"), ("email_ids", "email_id"), ("phone_nos", "phone")):
		if table in payload:
			payload[table] = _merged_rows(existing.get(table) or [], payload[table], key)
	return payload


def _merged_rows(existing: list[dict], wanted: list[dict], key: str) -> list[dict]:
	"""The existing rows first, then each wanted row they lack. Only an existing row stays primary."""
	have = {_row_key(row, key) for row in existing}
	added = [row for row in wanted if _row_key(row, key) not in have]
	if existing:
		added = [_not_primary(row) for row in added]
	return [_without_meta(row) for row in existing] + added


def _row_key(row: dict, key: str) -> str:
	return str(row.get(key) or "").casefold()


def _not_primary(row: dict) -> dict:
	return {field: 0 if field.startswith("is_primary") else value for field, value in row.items()}


def _without_meta(row: dict) -> dict:
	return {field: value for field, value in row.items() if field not in ROW_META}


def ensure_customer(team: str) -> str | None:
	"""The team's customer id. Without one, queue the sync and return None."""
	customer = frappe.db.get_value("Billing Profile", team, "profile_id")
	if not customer:
		enqueue_for(team)
	return customer


def awaiting_records(team: str) -> bool:
	"""Whether the team's records should exist but don't yet. Queues their sync if so."""
	if not is_awaiting_records(team):
		return False
	_enqueue(team)
	return True


def is_awaiting_records(team: str) -> bool:
	"""Whether the team's records should exist but don't yet. Reads only."""
	if not is_automatic() or not frappe.db.exists("Billing Profile", team):
		return False  # in Manual mode an operator sends the records, so nothing waits on them
	profile = frappe.get_doc("Billing Profile", team)
	return is_sync_allowed(profile) and not (profile.profile_id and profile.address_id and profile.contact_id)


def enqueue_for(team: str) -> None:
	"""Queue a sync for this team if its profile is one we sync."""
	if (
		is_automatic()
		and frappe.db.exists("Billing Profile", team)
		and is_sync_allowed(frappe.get_doc("Billing Profile", team))
	):
		_enqueue(team)


def sync_pending_profiles() -> None:
	"""Daily: retry profiles whose sync never finished."""
	if not is_automatic():
		return
	for team in _pending_teams():
		_enqueue(team)


def get_gstin_details(gstin: str) -> frappe._dict | None:
	return get(
		"api/method/india_compliance.gst_india.utils.gstin_info.get_gstin_info",
		params={"gstin": gstin},
	)


def has_billable_activity(team: str) -> bool:
	"""Whether the team needs accounting records. See `billable_activity_of`."""
	table = frappe.qb.DocType("Team")
	query = frappe.qb.from_(table).select(table.name).where(table.name == team)
	return bool(query.where(billable_activity_of(table.name)).run())


def billable_activity_of(team_column) -> Criterion:
	"""An enabled subscription, a live invoice or a paid top-up of the team in `team_column`."""
	subscription = frappe.qb.DocType("Subscription")
	invoice = frappe.qb.DocType("Invoice")
	ledger = frappe.qb.DocType("Credit Ledger Entry")
	return Criterion.any(
		[
			ExistsCriterion(
				frappe.qb.from_(subscription)
				.select(subscription.name)
				.where((subscription.team == team_column) & (subscription.enabled == 1))
			),
			ExistsCriterion(
				frappe.qb.from_(invoice)
				.select(invoice.name)
				.where((invoice.team == team_column) & invoice.status.notin(("Cancelled", "Waived")))
			),
			ExistsCriterion(
				frappe.qb.from_(ledger)
				.select(ledger.name)
				.where((ledger.team == team_column) & (ledger.entry_type == "Credit") & (ledger.paid_in == 1))
			),
		]
	)


def is_sync_allowed(profile) -> bool:
	"""Only complete profiles of real customers with billable activity; staging trials carry placeholders and internal teams are never sold to."""
	from central.billing.doctype.billing_profile.billing_profile import get_missing_fields_of
	from central.billing.revenue.tax import is_internal_team

	if not enabled() or get_missing_fields_of(profile) or is_internal_team(profile.team):
		return False
	if frappe.db.get_value("Team", profile.team, "is_staging_trial"):
		return False
	return has_billable_activity(profile.team)


def _enqueue(team: str, job_id: str | None = None) -> None:
	frappe.enqueue(
		"central.billing.ingester.customer.sync_customer_profile",
		queue="short",
		job_id=job_id or f"customer-sync::{team}",
		deduplicate=True,
		enqueue_after_commit=True,
		team=team,
	)


def _release_held_drafts(team: str) -> None:
	from central.billing.revenue.invoicing.run import release_held_drafts

	release_held_drafts(team)


def _lock_name(team: str) -> str:
	return lock_name(f"customer-sync::{team}")


def _pending_teams() -> list[str]:
	"""Complete profiles of real teams that are missing a record id."""
	from central.billing.doctype.billing_profile.billing_profile import REQUIRED_FIELDS

	profile = frappe.qb.DocType("Billing Profile")
	team = frappe.qb.DocType("Team")
	query = (
		frappe.qb.from_(profile)
		.join(team)
		.on(team.name == profile.team)
		.select(profile.name)
		.where(team.is_staging_trial == 0)
		.where(Coalesce(profile.is_internal, 0) == 0)
		.where(_blank(profile.profile_id) | _blank(profile.address_id) | _blank(profile.contact_id))
		.where(billable_activity_of(profile.team))
	)
	for field in REQUIRED_FIELDS:
		query = query.where(~_blank(profile[field]))
	return query.orderby(profile.modified).limit(PENDING_BATCH).run(pluck=True)


def _blank(column):
	return column.isnull() | (column == "")


def _create(profile, field: str, doctype: str, payload) -> None:
	record = post(f"api/resource/{doctype}", payload(profile))
	profile.db_set(field, record.name, update_modified=False)


def _resource(doctype: str, name: str) -> str:
	return f"api/resource/{quote(doctype)}/{quote(name, safe='')}"


def _gstin(profile) -> str:
	"""The GSTIN our own invoices carry: blank while the GST portal calls it lapsed."""
	from central.billing.revenue import gst_status

	return gst_status.standing(profile.team).gstin or ""


def customer_payload(profile) -> dict:
	return {
		"customer_name": profile.legal_name,
		"customer_type": "Company",
		"default_currency": profile.currency,
		"gstin": _gstin(profile),
		"gst_category": _gst_category(profile),
		"accounts": [_party_accounts(profile.currency)],
		"disabled": 0,  # a customer reused from Press v1 may be disabled
	}


def _party_accounts(currency: str) -> dict:
	"""The customer's receivable and advance account in its currency.

	The accounting system books an advance to the advance account it finds on the customer
	(else the company's one), whatever account the Payment Entry names."""
	from central.billing.ingester.settings import accounting_settings, advance_account, receivable_account

	return {
		"company": accounting_settings().company,
		"account": receivable_account(currency),
		"advance_account": advance_account(currency),
	}


def _gst_category(profile) -> str:
	from central.billing.ingester import gst

	return gst.treatment(profile.team).gst_category


def address_payload(profile) -> dict:
	return {
		"address_title": profile.legal_name,
		"address_type": "Billing",
		"address_line1": profile.address_line1,
		"address_line2": profile.address_line2,
		"city": profile.city,
		"state": profile.state,
		"pincode": profile.pincode,
		"country": profile.country,
		"gstin": _gstin(profile),
		"gst_category": _gst_category(profile),
		"is_primary_address": 1,
		"is_shipping_address": 1,
		"links": [{"link_doctype": "Customer", "link_name": profile.profile_id}],
	}


def contact_payload(profile) -> dict:
	names = _owner_names(profile)
	emails = emails_of(profile)
	return {
		"first_name": names.first_name or profile.legal_name,
		"last_name": names.last_name,
		"is_primary_contact": 1,
		"email_ids": [{"email_id": e, "is_primary": int(i == 0)} for i, e in enumerate(emails)],
		"phone_nos": [{"phone": profile.phone, "is_primary_phone": 1}] if profile.phone else [],
		"links": [{"link_doctype": "Customer", "link_name": profile.profile_id}],
	}


def _owner_names(profile) -> frappe._dict:
	"""The team owner's first and last name, which the contact carries."""
	owner = profile.team_owner or frappe.db.get_value("Team", profile.team, "owner_user")
	names = frappe.db.get_value("User", owner, ["first_name", "last_name"], as_dict=True) if owner else None
	return names or frappe._dict()
