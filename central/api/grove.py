"""What Grove, the AI gateway's control plane, asks Central for. Grove calls as itself, not as a
user: an `X-Grove-Token` whose SHA-256 AI Settings holds (Grove Token Hash), the mirror of the
Grove key Central keeps there."""

import frappe
from frappe.rate_limiter import rate_limit

from central.service_token import issue_datum_token, service_token_auth

grove_token_auth = service_token_auth("Grove", "X-Grove-Token", "AI Settings", "grove_token_hash")


# nosemgrep: guest-whitelisted-method -- grove_token_auth verifies the caller below, and the IP rate limit applies.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=30, seconds=60, methods="GET")
@grove_token_auth
def datum_token(region: str, resource_id: str) -> dict:
	"""The JWT one Grove box presents to its region's datum, for metrics and logs alike. The same
	claims as a Pilot's; Grove names the machine `grove:<machine>`. Grove mints it inside the job that
	writes it to the box and asks again with a day of its life left."""
	return issue_datum_token("Grove", "grove:", region, resource_id)
