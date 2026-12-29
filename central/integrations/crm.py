from __future__ import annotations

import json
from typing import Any

import frappe
import requests
from frappe import _

from central.sso import mint_bridge_token

# The name of the CRM site in the registry of the Bridge app.
RECEIVER = "crm"
ENDPOINT = "/api/method/bridge.api.receive"
# Connect, read. A slow CRM must not hold the worker.
TIMEOUT = (5, 20)
# CRM did not do the work: a save conflict, the rate limit, or a server or proxy that is down.
RETRY_STATUSES = (409, 429, 502, 503, 504)


class CRMRequestFailed(frappe.ValidationError):
	"""CRM refused a call, could not do the work, or gave an answer that is not from Bridge."""


class CRMUnavailable(CRMRequestFailed):
	"""CRM did not answer, or cannot do the work now. The same call can work a few minutes later."""


class CRMClient:
	"""Sends signed calls to the Bridge app on the Frappe CRM site. Bridge accepts only the calls that
	its registry lists for Central, and CRM cannot call Central."""

	def __init__(self, base_url: str):
		self.url = base_url.rstrip("/") + ENDPOINT

	@classmethod
	def from_settings(cls) -> CRMClient:
		base_url = frappe.get_cached_doc("Central Settings").crm_url
		if not base_url:
			frappe.throw(_("Set the CRM URL in Central Settings to send leads."))

		return cls(base_url)

	def create_lead(self, signup: dict[str, Any]) -> str:
		"""Send a signup. → the CRM Lead name. The same site or server again gives the same lead."""
		lead = self.call("leads.create_from_cloud", {"signup": signup})
		if not isinstance(lead, str) or not lead:
			raise CRMRequestFailed(_("CRM answered with no lead."))

		return lead

	def mark_paid(self, payment: dict[str, Any]) -> str | None:
		"""Mark the deal of a lead Won, or the lead Converted. → the CRM Deal name, if there is one."""
		return self.call("deals.mark_paid", payment)

	def call(self, action: str, arguments: dict[str, Any]) -> Any:
		body = json.dumps({"action": action, "arguments": arguments}).encode()
		headers = {
			"Accept": "application/json",
			"Content-Type": "application/json",
			"X-Bridge-Token": mint_bridge_token(RECEIVER, body),
		}
		try:
			response = requests.post(
				self.url, data=body, headers=headers, timeout=TIMEOUT, allow_redirects=False
			)
		except requests.RequestException as error:
			raise CRMUnavailable(
				_("CRM did not answer {0}: {1}").format(action, type(error).__name__)
			) from error

		return read_answer(action, response)


def read_answer(action: str, response: requests.Response) -> Any:
	if response.status_code != 200:
		failure = CRMUnavailable if response.status_code in RETRY_STATUSES else CRMRequestFailed
		raise failure(_("CRM answered {0} with status {1}.").format(action, response.status_code))

	try:
		return response.json().get("message")
	except (ValueError, AttributeError) as error:
		raise CRMRequestFailed(_("CRM did not answer {0} with a Bridge reply.").format(action)) from error
