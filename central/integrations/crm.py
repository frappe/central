from __future__ import annotations

import json

import frappe
import requests
from frappe import _

# Connect, read. A slow CRM must not hold the worker.
TIMEOUT = (5, 20)


class CRMRequestFailed(frappe.ValidationError):
	"""The CRM could not be reached, refused a request, or answered with something that is not JSON."""


class CRMClient:
	"""Calls the Frappe CRM site's REST API as Central, to create a lead for a new site and to
	mark its deal Won or its lead Converted when it starts to pay."""

	def __init__(self, base_url: str, api_key: str, api_secret: str):
		self.base_url = base_url.rstrip("/")
		self.headers = {"Authorization": f"token {api_key}:{api_secret}"}

	@classmethod
	def from_settings(cls) -> CRMClient:
		settings = frappe.get_cached_doc("Central Settings")
		api_secret = settings.get_password("crm_api_secret", raise_exception=False)
		if not settings.crm_url or not settings.crm_api_key or not api_secret:
			frappe.throw(_("CRM lead sync is not configured in Central Settings."))

		return cls(settings.crm_url, settings.crm_api_key, api_secret)

	def create_lead(self, data: dict) -> str:
		"""Send a lead to CRM's `create_lead_from_fc`. → the CRM Lead name it answers with."""
		body = self.request("POST", "/api/method/create_lead_from_fc", data={"data": json.dumps(data)})
		message = body.get("message")
		# The CRM script answers "Error" instead of failing the request.
		if not isinstance(message, str) or message in ("", "Error"):
			raise CRMRequestFailed(_("CRM created no lead: {0}").format(json.dumps(body)[:500]))

		return message

	def find_deal(self, lead: str) -> str | None:
		"""The first CRM Deal of `lead`."""
		params = {"filters": json.dumps([["lead", "=", lead]]), "limit_page_length": 1}
		deals = self.request("GET", "/api/resource/CRM Deal", params=params).get("data")
		return deals[0]["name"] if deals else None

	def get_user(self) -> str:
		"""The CRM user that the API key belongs to."""
		return self.get_answer("/api/method/frappe.auth.get_logged_user", "message")

	def get_lead_owner(self, lead: str) -> str:
		"""The CRM user that created `lead`."""
		return self.get_answer(f"/api/resource/CRM Lead/{lead}", "data", "owner")

	def get_answer(self, path: str, *keys: str) -> str:
		"""The text at `keys` in the answer to a GET of `path`."""
		answer = self.request("GET", path)
		for key in keys:
			answer = answer.get(key) if isinstance(answer, dict) else None
		if not isinstance(answer, str) or not answer:
			raise CRMRequestFailed(_("CRM answered GET {0} with no {1}.").format(path, ".".join(keys)))

		return answer

	def update(self, doctype: str, name: str, values: dict) -> None:
		"""Set `values` on one CRM document."""
		self.request("PUT", f"/api/resource/{doctype}/{name}", json=values)

	def add_comment(self, doctype: str, name: str, content: str) -> None:
		"""Add a comment to one CRM document as the CRM user of the API key."""
		user = self.get_user()
		values = {
			"reference_doctype": doctype,
			"reference_name": name,
			"content": content,
			"comment_email": user,
			"comment_by": user,
		}
		self.request("POST", "/api/method/frappe.desk.form.utils.add_comment", json=values)

	def request(self, method: str, path: str, **kwargs) -> dict:
		try:
			response = requests.request(
				method, self.base_url + path, headers=self.headers, timeout=TIMEOUT, **kwargs
			)
			response.raise_for_status()
			body = response.json()
		except (requests.RequestException, ValueError) as e:
			raise CRMRequestFailed(_("CRM request {0} {1} failed: {2}").format(method, path, str(e))) from e

		return body if isinstance(body, dict) else {}
