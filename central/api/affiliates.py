import frappe
from frappe import _

from central.api.models.sites import AffiliatePerformance, AffiliateProgram
from central.signups.affiliate_link import get_cookie_days
from central.signups.affiliate_performance import get_performance
from central.signups.doctype.affiliate.affiliate import Affiliate


@frappe.whitelist(methods=["GET"])
def get_affiliate() -> AffiliateProgram:
	"""The signed-in user's affiliate, or None if they are not in the affiliate program. Also returns
	cookie_days, and every product with whether Make a link offers it."""
	frappe.get_cached_doc("Central Settings").require_affiliates()

	return AffiliateProgram(
		affiliate=Affiliate.get_user_affiliate(frappe.session.user),
		cookie_days=get_cookie_days(),
		# Public catalog data that Central User cannot read. Disabled products are kept, so
		# signups that used one still show its name.
		products=frappe.get_all("Product", fields=["name", "title", "enabled"], order_by="title asc"),
	)


@frappe.whitelist(methods=["POST"])
def set_affiliate_program(joined: bool) -> AffiliateProgram:
	"""Join or leave the affiliate program as the signed-in user."""
	frappe.get_cached_doc("Central Settings").require_affiliates()

	Affiliate.set_membership(frappe.session.user, joined)
	return get_affiliate()


@frappe.whitelist(methods=["GET"])
def get_affiliate_performance(period: str = "90d", product: str | None = None) -> AffiliatePerformance:
	"""Counts for the teams the signed-in user's affiliate referred. Never names a team."""
	frappe.get_cached_doc("Central Settings").require_affiliates()

	affiliate = frappe.db.get_value("Affiliate", {"user": frappe.session.user})
	if not affiliate:
		frappe.throw(_("Join the affiliate program to see how your links perform."), frappe.PermissionError)

	return AffiliatePerformance(**get_performance(affiliate, period, product))
