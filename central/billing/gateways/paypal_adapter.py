# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""PayPal GatewayAdapter over PayPal's REST API, with no SDK.

Every call to PayPal (`_token`, `_create_order`, `_get_order`, ...) is a small private
method, so tests stub those. All of them go to PayPal's own API, not through Pilot."""

import hashlib
import json

import frappe
import requests

from central.billing.gateways.base import (
	GatewayAdapter,
	GatewayAuthError,
	GatewayError,
	GatewayTimeout,
	NormalisedEvent,
	PaymentNotFound,
	RefundResult,
	VerifiedPayment,
	event_time,
	header_value,
)

# Network and server failures are transient: GatewayTimeout, and a retry reuses the key.
_TRANSIENT = (requests.exceptions.RequestException,)

# The only hosts the client secret is ever sent to.
PAYPAL_API_HOSTS = ("https://api-m.paypal.com", "https://api-m.sandbox.paypal.com")

# The events the webhook spine consumes (see webhooks.py).
PAYPAL_WEBHOOK_EVENTS = [
	"PAYMENT.CAPTURE.COMPLETED",
	"PAYMENT.CAPTURE.PENDING",
	"PAYMENT.CAPTURE.DENIED",
	"PAYMENT.CAPTURE.REFUNDED",
	"CUSTOMER.DISPUTE.CREATED",
	"CUSTOMER.DISPUTE.RESOLVED",
]

# ACCEPTED means the merchant accepted the claim and PayPal refunded the buyer.
_DISPUTE_OUTCOMES = {"RESOLVED_BUYER_FAVOUR": "lost", "ACCEPTED": "lost", "RESOLVED_SELLER_FAVOUR": "won"}


class PayPalAdapter(GatewayAdapter):
	webhook_events = tuple(PAYPAL_WEBHOOK_EVENTS)

	def _base(self) -> str:
		"""PayPal's sandbox, or the live host when site config `paypal_api_base` names it."""
		base = (frappe.conf.get("paypal_api_base") or PAYPAL_API_HOSTS[1]).rstrip("/")
		if base not in PAYPAL_API_HOSTS:
			raise GatewayError(f"paypal_api_base {base} is not a PayPal host.")
		return base

	# --- universal -----------------------------------------------------------

	def validate_credentials(self) -> dict:
		"""Cheapest authed read — fetch an OAuth token; bad client id/secret 401s.

		PayPal does not expose a settlement currency on the OAuth response, so
		`currency` is left None (no currency cross-check for PayPal)."""
		try:
			self._token()
		except requests.exceptions.HTTPError as e:
			status = getattr(e.response, "status_code", None)
			if status in (400, 401):
				raise GatewayAuthError(str(e)) from e
			raise GatewayTimeout(str(e)) from e
		except _TRANSIENT as e:
			raise GatewayTimeout(str(e)) from e
		return {"account_id": self.gateway.get_password("api_key"), "currency": None}

	def register_webhook(self, callback_url: str, events: list[str] | None = None) -> dict:
		"""Create a PayPal webhook. PayPal verifies callbacks by webhook *id* (not a
		signing secret), so the id is what `webhook_secret` stores — return it as
		both endpoint_id and secret."""
		webhook = self._create_webhook(callback_url, events or PAYPAL_WEBHOOK_EVENTS)
		webhook_id = webhook.get("id")
		return {"endpoint_id": webhook_id, "secret": webhook_id}

	def refund(
		self, payment_attempt, amount, reason: str, idempotency_key: str | None = None
	) -> RefundResult:
		try:
			refund = self._refund_capture(
				capture_id=payment_attempt.gateway_transaction_id,
				amount=frappe_flt(amount),
				currency=(payment_attempt.get("currency") or "").upper(),
				request_id=idempotency_key
				or f"refund-{payment_attempt.get('name') or payment_attempt.gateway_transaction_id}",
			)
		except _TRANSIENT as e:
			raise GatewayTimeout(str(e)) from e

		status = _REFUND_STATUS.get(refund.get("status"), "Failed")
		return RefundResult(
			status=status,
			gateway_refund_id=refund.get("id"),
			raw=dict(refund),
		)

	def verify_webhook_signature(self, payload: bytes, headers: dict) -> bool:
		"""Verify via PayPal's verify-webhook-signature API (first security gate)."""
		try:
			return self._verify_webhook(payload, headers)
		except _TRANSIENT:
			return False

	def parse_webhook_event(self, payload: dict, headers: dict | None = None) -> NormalisedEvent:
		"""PayPal carries the event id, type and time in the body."""
		occurred_at = event_time(payload.get("create_time"))
		return NormalisedEvent(payload.get("id"), payload.get("event_type"), payload, occurred_at)

	def get_transaction_status(self, gateway_txn_id: str) -> str:
		return self._get_capture(gateway_txn_id).get("status")

	def get_refund_status(self, gateway_refund_id: str) -> str:
		return _REFUND_STATUS.get(self._get_refund(gateway_refund_id).get("status"), "Failed")

	@staticmethod
	def payment_from_event(payload: dict) -> VerifiedPayment | None:
		"""The capture of a capture event."""
		resource = payload.get("resource") or {}
		event_type = payload.get("event_type") or ""
		if not event_type.startswith("PAYMENT.CAPTURE.") or event_type == "PAYMENT.CAPTURE.REFUNDED":
			return None
		if not resource.get("id"):
			return None
		return _capture_payment(resource)

	def verify_payment(self, payment_id: str) -> VerifiedPayment:
		"""A capture, read back as what PayPal says was paid."""
		try:
			return _capture_payment(self._get_capture(payment_id))
		except requests.exceptions.HTTPError as e:
			if e.response is not None and e.response.status_code == 404:
				raise PaymentNotFound(payment_id) from e
			raise GatewayError(str(e)) from e
		except _TRANSIENT as e:
			raise GatewayTimeout(str(e)) from e

	@staticmethod
	def refund_from_event(payload: dict) -> dict | None:
		if payload.get("event_type") != "PAYMENT.CAPTURE.REFUNDED":
			return None
		resource = payload.get("resource") or {}
		return {"id": resource.get("id"), "status": _REFUND_STATUS.get(resource.get("status"), "Failed")}

	@staticmethod
	def dispute_from_event(payload: dict) -> dict | None:
		if not (payload.get("event_type") or "").startswith("CUSTOMER.DISPUTE."):
			return None
		resource = payload.get("resource") or {}
		return _dispute(resource, opened=payload.get("event_type") == "CUSTOMER.DISPUTE.CREATED")

	def get_dispute(self, dispute_id: str) -> dict | None:
		try:
			resp = requests.get(
				f"{self._base()}/v1/customer/disputes/{dispute_id}", headers=self._headers(), timeout=30
			)
			if resp.status_code == 404:
				return None
			dispute = _dispute(self._checked(resp))
		except requests.exceptions.HTTPError as e:
			raise GatewayError(str(e)) from e
		except _TRANSIENT as e:
			raise GatewayTimeout(str(e)) from e
		# With no outcome yet, a dispute is RESOLVED or still waits for an answer.
		if dispute["status"] not in ("won", "lost"):
			dispute["status"] = "closed" if dispute["status"] == "RESOLVED" else "open"
		return dispute

	# --- optional ------------------------------------------------------------

	def create_customer(self, team) -> str:
		# PayPal keeps no customer for a one-time order, so the team name is the customer reference.
		return getattr(team, "name", None) or (team.get("name") if hasattr(team, "get") else None)

	# --- on-session one-time top-up -----------------------------------------

	def create_order(
		self, amount, currency: str, receipt: str, notes: dict | None = None, customer: str | None = None
	) -> dict:
		"""A one-time CAPTURE-intent PayPal Order for a wallet top-up. The SPA renders
		PayPal Buttons against `order_id` (client_id is the public client identifier);
		`confirm_topup` captures it server-side. PayPal settles us directly, so the
		capture id (set at capture) is the reference Finance reconciles against."""
		order = self._create_order(amount, (currency or "").upper(), receipt, notes or {})
		return {
			"order_id": order.get("id"),
			"approve_url": _link(order, "approve"),
			# PayPal's client id is public (it ships in the browser SDK), unlike the secret.
			"client_id": self.gateway.get_password("api_key"),
		}

	def find_order_payment(self, order_id: str) -> VerifiedPayment | None:
		"""The completed capture on an order Central created, or None. An order the payer
		only approved holds no money until Central captures it."""
		capture = _extract_capture(self._get_order(order_id))
		# Without captures, _extract_capture falls back to the order's own id and status.
		if capture.get("status") != "COMPLETED" or capture.get("id") == order_id:
			return None
		return VerifiedPayment(
			payment_id=capture["id"],
			captured=True,
			amount=frappe_flt(capture.get("amount")),
			currency=(capture.get("currency") or "").upper(),
			order_id=order_id,
		)

	def capture_order(self, order_id: str) -> dict:
		"""Capture an approved one-time order; returns {id, status, amount, currency}
		of the capture. `confirm_topup` credits the wallet from this server-confirmed
		amount and stores the capture id as the reconcilable gateway reference."""
		return _extract_capture(self._capture_order(order_id))

	# --- gateway I/O (the stubbed seam) -------------------------------------

	def _token(self) -> str:
		"""An OAuth token, cached until shortly before PayPal expires it (about 9 hours)."""
		key = self._token_key()
		if cached := frappe.cache.get_value(key):
			return cached
		resp = requests.post(
			f"{self._base()}/v1/oauth2/token",
			data={"grant_type": "client_credentials"},
			auth=(self.gateway.get_password("api_key"), self.gateway.get_password("api_secret")),
			timeout=30,
		)
		body = self._checked(resp)
		expires_in_sec = max(int(body.get("expires_in", 0)) - 300, 60)
		frappe.cache.set_value(key, body["access_token"], expires_in_sec=expires_in_sec)
		return body["access_token"]

	def _token_key(self) -> str:
		"""One cached token per gateway, host and client id. The key never holds the secret."""
		client = hashlib.sha256(self.gateway.get_password("api_key").encode()).hexdigest()[:12]
		return f"paypal_token::{self.gateway.get('name')}::{self._base()}::{client}"

	def _checked(self, resp) -> dict:
		"""The body of a PayPal answer. A 401 drops the cached token, so the next call gets a new one."""
		if resp.status_code == 401:
			frappe.cache.delete_value(self._token_key())
		resp.raise_for_status()
		return resp.json()

	def _headers(self, request_id: str | None = None) -> dict:
		headers = {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}
		if request_id:
			headers["PayPal-Request-Id"] = request_id
		return headers

	def _create_webhook(self, callback_url: str, events: list[str]) -> dict:
		resp = requests.post(
			f"{self._base()}/v1/notifications/webhooks",
			json={
				"url": callback_url,
				"event_types": [{"name": name} for name in events],
			},
			headers=self._headers(),
			timeout=30,
		)
		return self._checked(resp)

	def _create_order(self, amount, currency, receipt, notes) -> dict:
		resp = requests.post(
			f"{self._base()}/v2/checkout/orders",
			json={
				"intent": "CAPTURE",
				"purchase_units": [
					{
						"amount": {"currency_code": currency, "value": f"{amount:.2f}"},
						"custom_id": receipt,
					}
				],
			},
			headers=self._headers(receipt),
			timeout=30,
		)
		return self._checked(resp)

	def _capture_order(self, order_id) -> dict:
		resp = requests.post(
			f"{self._base()}/v2/checkout/orders/{order_id}/capture",
			headers=self._headers(),
			timeout=30,
		)
		return self._checked(resp)

	def _refund_capture(self, capture_id, amount, currency, request_id) -> dict:
		resp = requests.post(
			f"{self._base()}/v2/payments/captures/{capture_id}/refund",
			json={"amount": {"value": f"{amount:.2f}", "currency_code": currency}},
			headers=self._headers(request_id),
			timeout=30,
		)
		return self._checked(resp)

	def _get_refund(self, refund_id) -> dict:
		resp = requests.get(
			f"{self._base()}/v2/payments/refunds/{refund_id}", headers=self._headers(), timeout=30
		)
		return self._checked(resp)

	def _get_order(self, order_id) -> dict:
		resp = requests.get(
			f"{self._base()}/v2/checkout/orders/{order_id}", headers=self._headers(), timeout=30
		)
		return self._checked(resp)

	def _get_capture(self, capture_id) -> dict:
		resp = requests.get(
			f"{self._base()}/v2/payments/captures/{capture_id}", headers=self._headers(), timeout=30
		)
		return self._checked(resp)

	def _verify_webhook(self, payload: bytes, headers: dict) -> bool:
		body = payload.decode() if isinstance(payload, bytes) else payload
		resp = requests.post(
			f"{self._base()}/v1/notifications/verify-webhook-signature",
			json={
				"auth_algo": header_value(headers, "PAYPAL-AUTH-ALGO"),
				"cert_url": header_value(headers, "PAYPAL-CERT-URL"),
				"transmission_id": header_value(headers, "PAYPAL-TRANSMISSION-ID"),
				"transmission_sig": header_value(headers, "PAYPAL-TRANSMISSION-SIG"),
				"transmission_time": header_value(headers, "PAYPAL-TRANSMISSION-TIME"),
				"webhook_id": self.gateway.get_password("webhook_secret"),
				"webhook_event": json.loads(body),
			},
			headers=self._headers(),
			timeout=30,
		)
		return self._checked(resp).get("verification_status") == "SUCCESS"


# A pending refund can still fail, so it is not Completed.
_REFUND_STATUS = {"COMPLETED": "Completed", "PENDING": "Pending", "FAILED": "Failed", "CANCELLED": "Failed"}


def _dispute(resource: dict, opened: bool = False) -> dict:
	transactions = resource.get("disputed_transactions") or [{}]
	outcome = _dig(resource, "dispute_outcome", "outcome_code")
	return {
		"id": resource.get("dispute_id"),
		"payment_id": transactions[0].get("seller_transaction_id"),
		"amount": frappe_flt(_dig(resource, "dispute_amount", "value")),
		"reason": resource.get("reason") or "unknown",
		"status": "open" if opened else _DISPUTE_OUTCOMES.get(outcome, resource.get("status")),
	}


def _capture_payment(capture: dict) -> VerifiedPayment:
	"""A PayPal capture as a payment. Only the order id binds it: the browser can create a
	PayPal order and set its custom_id, so that is never read as our receipt."""
	return VerifiedPayment(
		payment_id=capture["id"],
		captured=capture.get("status") == "COMPLETED",
		amount=frappe_flt(_dig(capture, "amount", "value")),
		currency=str(_dig(capture, "amount", "currency_code") or "").upper(),
		order_id=_dig(capture, "supplementary_data", "related_ids", "order_id"),
		failed=capture.get("status") in ("DECLINED", "FAILED"),
		refunded=capture.get("status") == "REFUNDED",
	)


def _dig(data: dict, *keys):
	"""A nested value of a PayPal body, or None where any level is missing."""
	for key in keys:
		data = data.get(key) if isinstance(data, dict) else None
	return data


def frappe_flt(value) -> float:
	try:
		return float(value or 0)
	except (TypeError, ValueError):
		return 0.0


def _link(doc: dict, rel: str):
	for link in doc.get("links", []) or []:
		if link.get("rel") == rel:
			return link.get("href")
	return None


def _extract_capture(order: dict) -> dict:
	"""Pull the capture {id, status, amount, currency} out of a captured order."""
	units = order.get("purchase_units") or []
	captures = ((units[0].get("payments") or {}).get("captures") or []) if units else []
	if captures:
		cap = captures[0]
		amt = cap.get("amount") or {}
		return {
			"id": cap.get("id"),
			"status": cap.get("status"),
			"amount": amt.get("value"),
			"currency": amt.get("currency_code"),
		}
	# Fall back to the order's own status when the shape is flatter.
	return {"id": order.get("id"), "status": order.get("status")}
