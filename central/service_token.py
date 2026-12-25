"""How another Frappe service proves itself to Central, and gets a Datum token for its machines.

The service sends a secret in its own header, because Frappe claims Authorization before a guest
endpoint runs. Central keeps only the SHA-256 of that secret."""

import functools
import hashlib
import hmac
from collections.abc import Callable

import frappe
from frappe import _

from central.sso import DATUM_TTL, mint_datum_token


def service_token_auth(service: str, header: str, doctype: str, hash_field: str) -> Callable:
	"""Admit a caller whose `header` matches the hash in `hash_field` of the single `doctype`: 401 on a
	missing or wrong token, and on a blank hash, which admits nobody. Sits under
	@frappe.whitelist(allow_guest=True)."""

	def decorator(func: Callable) -> Callable:
		@functools.wraps(func)
		def wrapper(*args, **kwargs):
			expected = frappe.db.get_single_value(doctype, hash_field) or ""
			presented = hashlib.sha256((frappe.get_request_header(header) or "").encode()).hexdigest()
			if not expected or not hmac.compare_digest(presented, expected):
				frappe.throw(_("Invalid {0} token.").format(service), frappe.AuthenticationError)
			return func(*args, **kwargs)

		return wrapper

	return decorator


def issue_datum_token(service: str, resource_prefix: str, region: str, resource_id: str) -> dict:
	"""The JWT one machine of `service` presents to its region's datum. The prefix keeps the service in
	its own namespace, so it can never write as one of Central's servers."""
	if not resource_id.startswith(resource_prefix) or resource_id == resource_prefix:
		frappe.throw(
			_("A {0} resource id starts with {1}.").format(service, resource_prefix), frappe.ValidationError
		)

	region_id = frappe.get_doc("Region", region).get_atlas_region_id()

	return {"token": mint_datum_token(region_id, resource_id), "expires_in": DATUM_TTL}
