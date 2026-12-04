import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils.translations import _lt

from central.billing.doctype.billing_profile.billing_profile import get_team_currency
from central.iam import PARTNER_CAPABILITY, can
from central.identity.doctype.team.partner import (
	complete_registration,
	get_customer_billing,
	get_customer_hosting,
	get_registration_summary,
)
from central.partners.doctype.partner_link.partner_link import (
	LINK_FIELDS,
	PartnerLink,
	get_partner_team_by_code,
	summarize_links,
)
from central.partners.doctype.partner_link_request.partner_link_request import (
	REQUEST_FIELDS,
	PartnerLinkRequest,
)
from central.utils.guards import require_capability

MANAGE_PARTNERS_REFUSAL = _lt(
	"You can't manage partners for this team. Ask a team admin to review your access."
)
CUSTOMERS_REFUSAL = _lt("You can't see this team's customers. Ask a team admin to review your access.")


# nosemgrep: guest-whitelisted-method -- the random token from Connect is the key, and the IP rate limit applies.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=30, seconds=60, methods="GET")
def get_partner_registration(token: str) -> dict:
	"""The partner registration behind a link from Frappe Connect."""
	return get_registration_summary(token)


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=60, methods="POST")
def complete_partner_registration(token: str, team: str) -> dict:
	"""Make one of the caller's teams the partner's team."""
	return complete_registration(token, team)


@frappe.whitelist(methods=["GET"])
@rate_limit(limit=30, seconds=60, methods="GET")
@require_capability("team:manage_partners", MANAGE_PARTNERS_REFUSAL)
def get_partner_by_code(team: str, code: str) -> dict:
	"""The partner a code names, so the customer can check it before they add it."""
	partner = frappe.db.get_value(
		"Team", get_partner_team_by_code(code), ["team_name", "team_logo"], as_dict=True
	)
	return {"partner_name": partner.team_name, "partner_logo": partner.team_logo}


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=60, methods="POST")
@require_capability("team:manage_partners", MANAGE_PARTNERS_REFUSAL)
def add_partner(team: str, code: str, reference: str | None = None) -> dict:
	"""Add the partner that owns `code` to `team`. `reference` comes from a Connect link."""
	return PartnerLink.add(team, code, reference).get_summary()


@frappe.whitelist(methods=["GET"])
@require_capability("team:manage_partners", MANAGE_PARTNERS_REFUSAL)
def get_team_partner(team: str) -> dict | None:
	"""The customer team's Active partner link, or None. `partner_currency` is the currency the
	partner pays in and sets its spending limit in. `customer_currency` is the budget's. The
	customer also sees whom to contact, and how much of today's limit is in use, in which currency."""
	links = frappe.get_list("Partner Link", filters={"customer_team": team, "status": "Active"}, limit=1)
	if not links:
		return None

	link = frappe.get_doc("Partner Link", links[0].name)
	summary = link.get_summary()
	return {
		**summary,
		"partner_currency": get_team_currency(summary["partner_team"]),
		"customer_currency": get_team_currency(team),
		"partner_contact": _get_partner_contact(summary["partner_team"]),
		"spending_limit_used": link.get_spending_limit_used(),
		"spending_limit_currency": link.get_rate_currency(),
	}


def _get_partner_contact(partner_team: str) -> dict | None:
	"""The partner team's owner, whom the customer contacts. None for a team with no owner."""
	owner = frappe.db.get_value("Team", partner_team, "owner_user")
	if not owner:
		# get_fullname falls back to the session user, which would show the customer itself.
		return None
	return {"name": frappe.utils.get_fullname(owner), "email": owner}


@frappe.whitelist(methods=["GET"])
def get_team_customers(team: str) -> dict:
	"""The partner team's code, the currency it pays in, and its customer links, the newest
	first. Each Active customer has its MRR and servers, and whether the caller can open it."""
	user = frappe.session.user
	if not (can(user, team, "team:manage_partners") or can(user, team, PARTNER_CAPABILITY)):
		frappe.throw(str(CUSTOMERS_REFUSAL), frappe.PermissionError)

	links = summarize_links(
		frappe.get_list(
			"Partner Link", filters={"partner_team": team}, fields=LINK_FIELDS, order_by="linked_on desc"
		)
	)
	hosting = get_customer_hosting([link["customer_team"] for link in links if link["status"] == "Active"])
	for link in links:
		customer = hosting.get(link["customer_team"]) if link["status"] == "Active" else None
		link["currency"] = customer["currency"] if customer else None
		link["mrr"] = customer["mrr"] if customer else None
		link["server_count"] = len(customer["servers"]) if customer else None
		link["can_open"] = bool(customer) and can(user, link["customer_team"], "server:view")

	return {
		"partner_code": frappe.db.get_value("Team", team, "partner_code"),
		"currency": get_team_currency(team),
		"customers": links,
	}


@frappe.whitelist(methods=["POST"])
def end_partner_link(link: str, reason: str) -> dict:
	"""End a link from either side. The link's permission rules decide who may."""
	doc = frappe.get_doc("Partner Link", link)
	# An ended link returns before save, so the check cannot wait for save to run it.
	doc.check_permission("write")
	doc.end(reason)
	return doc.get_summary()


@frappe.whitelist(methods=["POST"])
def set_partner_role(link: str, role: str) -> dict:
	"""Change what the partner can do in the customer team: Viewer or Developer."""
	doc = frappe.get_doc("Partner Link", link)
	doc.set_role(role)
	return doc.get_summary()


@frappe.whitelist(methods=["POST"])
def set_partner_payer(link: str, payer: str) -> dict:
	"""Change who pays: the customer asks, the partner accepts, or either side declines or stops.
	The link's rules decide who may make each change."""
	doc = frappe.get_doc("Partner Link", link)
	doc.set_payer(payer)
	return doc.get_summary()


@frappe.whitelist(methods=["POST"])
def set_partner_spending_limit(link: str, spending_limit: float, owner: str) -> dict:
	"""Set the monthly limit of `owner`, Partner or Customer: the team that pays sets its own.
	0 removes it."""
	doc = frappe.get_doc("Partner Link", link)
	doc.set_spending_limit(spending_limit, owner)
	return doc.get_summary()


@frappe.whitelist(methods=["POST"])
@rate_limit(limit=10, seconds=60, methods="POST")
def request_partner_change(link: str, request_type: str, reason: str, amount: float = 0) -> dict:
	"""The partner asks the customer for Developer access, or for a budget while the customer pays."""
	return PartnerLinkRequest.ask(link, request_type, reason, amount).get_summary()


@frappe.whitelist(methods=["POST"])
def answer_partner_request(request: str, approve: bool, approved_amount: float | None = None) -> dict:
	"""The customer approves or declines a request. For a budget it can approve another amount."""
	doc = frappe.get_doc("Partner Link Request", request)
	doc.answer(frappe.utils.sbool(approve), approved_amount)
	return doc.get_summary()


@frappe.whitelist(methods=["GET"])
def get_partner_requests(link: str) -> list[dict]:
	"""The requests on one link, the newest first. Both teams of the link see them."""
	return frappe.get_list(
		"Partner Link Request",
		filters={"partner_link": link},
		fields=REQUEST_FIELDS,
		order_by="requested_on desc",
	)


@frappe.whitelist(methods=["GET"])
def get_customer_summary(link: str) -> dict:
	"""One customer of the caller's partner team: its servers, this month's consumption, its last
	invoices, its payment health while it pays, the spending limit, and the requests."""
	doc = frappe.get_doc("Partner Link", link)
	user = frappe.session.user
	if not (
		can(user, doc.partner_team, "team:manage_partners") or can(user, doc.partner_team, PARTNER_CAPABILITY)
	):
		frappe.throw(str(CUSTOMERS_REFUSAL), frappe.PermissionError)
	if doc.status != "Active":
		frappe.throw(_("This partner link has ended. You no longer see this customer."))

	team = doc.customer_team
	return {
		**doc.get_summary(),
		**get_customer_hosting([team])[team],
		**get_customer_billing(team, include_payment=not doc.is_partner_paying),
		# Rates and the limit are in the currency of the team that pays, which may be the partner's.
		"currency": doc.get_rate_currency(),
		"partner_currency": get_team_currency(doc.partner_team),
		"customer_currency": get_team_currency(team),
		"spending_limit_used": doc.get_spending_limit_used(),
		"can_open": can(user, team, "server:view"),
		"requests": get_partner_requests(link),
	}
