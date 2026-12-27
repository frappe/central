# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Credit transfers between teams, as the customer requests, watches and objects to them."""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from central.billing import authz
from central.billing.api.dashboard._shared import _resolve_team
from central.billing.catalog.entitlements import team_currency
from central.billing.doctype.credit_transfer.credit_transfer import (
	APPROVAL_LIMITS,
	OBJECTION_HOURS,
	refuse_receiving_team,
)
from central.billing.revenue import credits

FIELDS = (
	"name",
	"team",
	"to_team",
	"amount",
	"currency",
	"to_currency",
	"exchange_rate",
	"status",
	"reason",
	"objection",
	"creation",
)


@frappe.whitelist(allow_website_user=True)
def list_credit_transfers(team: str | None = None) -> dict:
	"""The transfers this team sent or received, newest first, and the paid credit it can still send."""
	team = _resolve_team(team)
	transfers = frappe.get_all(
		"Credit Transfer",
		or_filters={"team": team, "to_team": team},
		fields=FIELDS,
		order_by="creation desc",
		limit=50,
	)
	# Name only the sending team: the sender picked the receiver by ID and must not learn its name.
	titles = dict(
		frappe.get_all(
			"Team",
			filters={"name": ["in", list({row.team for row in transfers})]},
			fields=["name", "team_name"],
			as_list=True,
		)
	)
	taxes = dict(
		frappe.get_all(
			"Credit Ledger Entry",
			filters={
				"reference_type": "Credit Transfer",
				"reference_name": ["in", [row.name for row in transfers]],
				"entry_type": "Debit",
			},
			fields=["reference_name", "tax_amount"],
			as_list=True,
		)
	)
	gst_rate = credits.top_up_gst_rate(team)
	for row in transfers:
		row["is_outgoing"] = row.team == team
		row["objection_deadline"] = frappe.utils.add_to_date(row.creation, hours=OBJECTION_HOURS)
		row["team_title"] = titles.get(row.team)
		# The receiver sees what it gets in its own currency; the sender never sees that currency.
		if not row.is_outgoing:
			row["reason"] = None
			row["amount"] = credits.convert_transfer(
				row.amount, taxes.get(row.name), row.exchange_rate, gst_rate
			)[0]
			row["currency"] = row.to_currency
		del row["to_currency"], row["exchange_rate"]
	currency = team_currency(team)
	transferable = credits.transferable_credit(team, currency)
	return {
		"transfers": transfers,
		"transferable": transferable,
		"needed_by_servers": frappe.utils.flt(credits.paid_credit(team, currency) - transferable, 2),
		"currency": currency,
		"approval_limit": APPROVAL_LIMITS.get(currency, 0),
	}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
@rate_limit(limit=10, seconds=60 * 60, user_based=True)
def request_credit_transfer(team: str, to_team: str, amount: float, reason: str) -> dict:
	"""Ask to move paid credit to another team. Both teams can object before it runs."""
	team = _resolve_team(team, require=authz.MANAGE)
	if not (reason or "").strip():
		frappe.throw(_("Enter a reason for the transfer."))
	if not frappe.db.exists("Team", to_team):
		refuse_receiving_team(to_team)
	transfer = frappe.get_doc(
		{
			"doctype": "Credit Transfer",
			"team": team,
			"to_team": to_team,
			"amount": amount,
			"reason": reason.strip(),
		}
	)
	# Customers have no DocType rights on money records; billing:manage above gates this.
	transfer.insert(ignore_permissions=True)
	return {"name": transfer.name, "objection_deadline": transfer.objection_deadline}


@frappe.whitelist(methods=["POST"], allow_website_user=True)
def object_to_credit_transfer(name: str, reason: str) -> None:
	"""Hold a pending transfer. A manager of either team can object."""
	team, to_team = frappe.db.get_value("Credit Transfer", name, ["team", "to_team"]) or (None, None)
	if not team:
		frappe.throw(_("Credit transfer {0} does not exist.").format(name), frappe.DoesNotExistError)
	if not authz.iam.can(frappe.session.user, to_team, authz.MANAGE):
		authz.require_billing_manage(team)
	if not (reason or "").strip():
		frappe.throw(_("Enter why you object to this transfer."))
	frappe.get_doc("Credit Transfer", name).object(reason.strip())
