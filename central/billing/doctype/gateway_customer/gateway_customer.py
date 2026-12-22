# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""A team's customer id at one payment gateway.

Created once per (team, gateway) the moment the gateway customer is minted, and
committed immediately — so a setup that fails *after* the customer exists at the
gateway never orphans it. Every later payment-method setup and recurring charge
reuses this id, and a team can hold one row per gateway (e.g. Razorpay + Stripe
for an INR team that falls back across gateways, or Stripe abroad).

The PK is `{team}::{gateway}` (Expression autoname), so uniqueness per team+
gateway is enforced by the primary key — a second insert raises DuplicateEntry.
"""

import frappe
from frappe.model.document import Document


class GatewayCustomer(Document):
	pass


# The Billing Profile fields a Stripe customer carries. Stripe India reads an export
# charge's customer name and billing address from the customer.
DETAIL_FIELDS = ("legal_name", "address_line1", "address_line2", "city", "state", "pincode", "country")
SYNC_JOB = "central.billing.doctype.gateway_customer.gateway_customer.sync_details"
_SYNC_TITLE = "Stripe customer details sync"


def enqueue_details_sync(profile) -> None:
	"""Queue an update of the team's Stripe customers when the profile's name or address changed."""
	if not any(profile.has_value_changed(field) for field in DETAIL_FIELDS):
		return
	if not frappe.db.exists("Gateway Customer", {"team": profile.team, "adapter_key": "Stripe"}):
		return
	# Not deduplicated: a job already running may have read the profile before this change.
	frappe.enqueue(SYNC_JOB, team=profile.team, enqueue_after_commit=True)


def sync_details(team: str) -> None:
	"""Background job: send the team's Billing Profile name and address to its Stripe customers.
	A failed update goes to the Error Log, linked to the Billing Profile."""
	from central.billing.platform.jobs import each_isolated

	rows = frappe.get_all("Gateway Customer", filters={"team": team, "adapter_key": "Stripe"}, pluck="name")
	each_isolated(_SYNC_TITLE, "Billing Profile", rows, update_details, reference=team)


def sync_all_details() -> None:
	"""Background job: send every team's Billing Profile name and address to its Stripe customers."""
	from central.billing.platform.jobs import each_isolated

	rows = frappe.get_all(
		"Gateway Customer", filters={"adapter_key": "Stripe"}, pluck="name", order_by="team"
	)
	each_isolated(_SYNC_TITLE, "Gateway Customer", rows, update_details)


def update_details(name: str) -> None:
	"""Send the Billing Profile name and address to one Stripe customer."""
	from central.billing.gateways.registry import get_adapter
	from central.billing.payments.payments import gateway_customer_info

	row = frappe.db.get_value(
		"Gateway Customer", name, ["team", "gateway", "gateway_customer_id"], as_dict=True
	)
	adapter = get_adapter(frappe.get_doc("Payment Gateway", row.gateway))
	adapter.update_customer(row.gateway_customer_id, gateway_customer_info(row.team))
