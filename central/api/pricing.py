import frappe
from frappe.rate_limiter import rate_limit

from central.api.models.servers import PublicPriceList
from central.billing.catalog.plans import get_public_price_list


# nosemgrep: guest-whitelisted-method -- list prices are public; the answer holds no team data.
@frappe.whitelist(allow_guest=True, methods=["GET"])
# The limit counts per IP, and Builder renders frappe.io's pricing page on every view from one
# server address, so it stays high. The cached price list is what keeps each call cheap.
@rate_limit(limit=3000, seconds=60, methods="GET")
def get_price_list() -> PublicPriceList:
	"""The list prices of the paid server plans and of a public IPv4, for the public pricing page."""
	return PublicPriceList.model_validate(get_public_price_list())
