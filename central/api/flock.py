"""What Flock, the media platform behind Meet, asks Central for. Flock Control calls as itself, not as
a user: an `X-Flock-Token` whose SHA-256 Central Settings holds (Flock Token Hash)."""

import frappe
from frappe.rate_limiter import rate_limit

from central.service_token import issue_datum_token, service_token_auth

flock_token_auth = service_token_auth("Flock", "X-Flock-Token", "Central Settings", "flock_token_hash")


# nosemgrep: guest-whitelisted-method -- flock_token_auth verifies the caller below, and the IP rate limit applies.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=30, seconds=60, methods="GET")
@flock_token_auth
def datum_token(region: str, resource_id: str) -> dict:
	"""The JWT one Flock machine presents to its region's datum, for metrics and logs alike. Flock names
	the machine `flock:<node>`, and Flock Control asks again before the token expires."""
	return issue_datum_token("Flock", "flock:", region, resource_id)
