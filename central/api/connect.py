import frappe
from frappe import _
from frappe.utils import get_datetime

from central.identity.doctype.team.partner import (
	get_customer_hosting,
	get_partner_team,
	get_registration_status,
	request_registration,
	store_partner_discount,
)
from central.partners.doctype.partner_link.partner_link import LINK_FIELDS, summarize_links

CONNECT_INTEGRATION_ROLE = "Connect Integration"


@frappe.whitelist(methods=["POST"])
def register_partner(
	connect_partner_id: str, partner_name: str, owner_email: str, return_url: str | None = None
) -> dict:
	"""Ask the owner of a Connect partner to choose the team that represents the partner."""
	frappe.only_for(CONNECT_INTEGRATION_ROLE)
	return request_registration(connect_partner_id, partner_name, owner_email, return_url)


@frappe.whitelist(methods=["POST"])
def get_partner_registration(connect_partner_id: str) -> dict:
	"""Whether a team represents the partner, with the team and its partner code once it does."""
	frappe.only_for(CONNECT_INTEGRATION_ROLE)
	return get_registration_status(connect_partner_id)


@frappe.whitelist(methods=["POST"])
def set_partner_discount(connect_partner_id: str, discount_percent: float) -> dict:
	"""Set the discount of a partner's tier. Connect calls it when the tier changes. The next
	invoice of the partner team uses it; an invoice that exists keeps its discount."""
	frappe.only_for(CONNECT_INTEGRATION_ROLE)
	return store_partner_discount(connect_partner_id, discount_percent)


@frappe.whitelist(methods=["POST"])
def get_partner_customers(connect_partner_id: str, modified_after: str | None = None) -> list[dict]:
	"""The links of one registered partner, the newest first. `modified_after` limits the list to
	links that changed after that datetime."""
	frappe.only_for(CONNECT_INTEGRATION_ROLE)
	team = get_partner_team(connect_partner_id)
	if not team:
		frappe.throw(_("Partner {0} is not registered on Frappe Cloud.").format(connect_partner_id))

	filters = {"partner_team": team.name}
	if modified_after:
		filters["modified"] = (">", get_datetime(modified_after))
	# The integration user is in no team; only_for above is its only gate.
	links = frappe.get_all("Partner Link", filters=filters, fields=LINK_FIELDS, order_by="linked_on desc")
	hosting = get_customer_hosting([link.customer_team for link in links if link.status == "Active"])

	return [
		_to_connect_row(link, hosting.get(link["customer_team"]) if link["status"] == "Active" else None)
		for link in summarize_links(links)
	]


@frappe.whitelist(methods=["POST"])
def end_partner_link(link: str, reason: str) -> dict:
	"""End a link for Connect. Ending a link that has ended changes nothing."""
	frappe.only_for(CONNECT_INTEGRATION_ROLE)
	doc = frappe.get_doc("Partner Link", link)
	# The integration user is in neither team; only_for above is its gate.
	doc.flags.ignore_permissions = True
	doc.end(reason)
	return {"status": doc.status}


def _to_connect_row(link: dict, hosting: dict | None) -> dict:
	"""An ended link has no hosting: the partner no longer sees the customer's servers."""
	hosting = hosting or {"currency": None, "mrr": 0.0, "servers": []}
	return {
		"link": link["name"],
		"reference": link["reference"],
		"status": link["status"],
		"role": link["role"],
		"payer": link["payer"],
		"customer_team": link["customer_team"],
		"customer_team_name": link["customer_name"],
		"customer_email": link["customer_email"],
		"linked_on": link["linked_on"],
		"ended_on": link["ended_on"],
		**hosting,
	}


@frappe.whitelist(methods=["POST"])
def get_partner_invoices(connect_partner_id: str, paid_after: str | None = None) -> list[dict]:
	"""The paid invoices that count toward one registered partner's tier, the newest first: its
	own invoices, which include the customers it pays for, and the invoices of customers who pay
	themselves. `amount` is after discount and before tax."""
	frappe.only_for(CONNECT_INTEGRATION_ROLE)
	team = get_partner_team(connect_partner_id)
	if not team:
		frappe.throw(_("Partner {0} is not registered on Frappe Cloud.").format(connect_partner_id))

	invoice = frappe.qb.DocType("Invoice")
	customer = frappe.qb.DocType("Team")
	query = (
		frappe.qb.from_(invoice)
		.join(customer)
		.on(customer.name == invoice.team)
		.select(
			invoice.name.as_("invoice"),
			invoice.team.as_("customer_team"),
			customer.team_name.as_("customer_team_name"),
			invoice.period_start,
			invoice.period_end,
			invoice.paid_at,
			invoice.currency,
			(
				invoice.subtotal
				- invoice.commitment_discount
				- invoice.partner_discount
				+ invoice.commitment_clawback
			).as_("amount"),
		)
		.where(
			(invoice.status == "Paid")
			& (invoice.invoice_type == "Billable")
			& ((invoice.team == team.name) | (invoice.partner_team == team.name))
		)
		.orderby(invoice.paid_at, order=frappe.qb.desc)
	)
	if paid_after:
		query = query.where(invoice.paid_at > get_datetime(paid_after))

	rows = query.run(as_dict=True)
	for row in rows:
		row["paid_by_partner"] = row.customer_team == team.name
	return rows
