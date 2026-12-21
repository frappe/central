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
_SYNC_JOB = "central.billing.doctype.gateway_customer.gateway_customer.sync_details"


def enqueue_details_sync(profile) -> None:
	"""Queue an update of the team's Stripe customers when the profile's name or address changed."""
	if not any(profile.has_value_changed(field) for field in DETAIL_FIELDS):
		return
	if not frappe.db.exists("Gateway Customer", {"team": profile.team, "adapter_key": "Stripe"}):
		return
	frappe.enqueue(
		_SYNC_JOB,
		team=profile.team,
		job_id=f"gateway-customer-details::{profile.team}",
		deduplicate=True,
		enqueue_after_commit=True,
	)


def sync_details(team: str) -> None:
	"""Background job: send the team's Billing Profile name and address to its Stripe customers."""
	from central.billing.gateways.registry import get_adapter
	from central.billing.payments.payments import gateway_customer_info

	info = gateway_customer_info(team)
	for row in frappe.get_all(
		"Gateway Customer",
		filters={"team": team, "adapter_key": "Stripe"},
		fields=["gateway", "gateway_customer_id"],
	):
		get_adapter(frappe.get_doc("Payment Gateway", row.gateway)).update_customer(
			row.gateway_customer_id, info
		)


def sync_all_details() -> None:
	"""Background job: send every team's Billing Profile name and address to its Stripe customers."""
	from central.billing.platform.jobs import each_isolated

	teams = frappe.get_all(
		"Gateway Customer", filters={"adapter_key": "Stripe"}, pluck="team", distinct=True, order_by="team"
	)
	each_isolated("Stripe customer details sync", "Billing Profile", teams, sync_details)
