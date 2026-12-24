# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""GatewayAdapter — the single seam between core billing and payment gateways.

Core billing never imports a gateway SDK. Each gateway implements this
interface; adding a gateway is one subclass passing the shared contract suite.
"""

from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import ClassVar, NamedTuple

import frappe
from frappe import _

from central.billing.payments.decline import Failure


class MandateState(StrEnum):
	"""What a mandate or a recurring token allows, in Central's words. Each adapter maps its
	gateway's statuses to these, so the payments code never reads a gateway status."""

	CHARGEABLE = "chargeable"  # the bank registered it, so an off-session charge can run
	WAITING = "waiting"  # the bank has not answered yet
	PAUSED = "paused"  # the customer or the bank paused it
	REFUSED = "refused"  # the bank refused to register it
	REVOKED = "revoked"  # the customer or the bank ended it


class TokenState(NamedTuple):
	"""A recurring token or mandate as the gateway reads it. `reason` is the gateway's reason
	for a refusal. `max_amount` is the most one debit can take, in major units, when the
	gateway says it; the bank can set it below the amount Central asked for."""

	state: MandateState
	reason: str | None = None
	max_amount: float | None = None


def event_time(value) -> datetime | None:
	"""A gateway's event timestamp, Unix seconds or ISO 8601, as a naive system-time datetime."""
	if not value:
		return None
	try:
		moment = (
			datetime.fromtimestamp(int(value), tz=UTC)
			if str(value).isdigit()
			else datetime.fromisoformat(str(value).replace("Z", "+00:00"))
		)
	except ValueError:
		return None
	utc = moment.astimezone(UTC).replace(tzinfo=None)
	return frappe.utils.convert_utc_to_system_timezone(utc).replace(tzinfo=None)


def header_value(headers: dict, name: str):
	"""Case-insensitive header lookup (werkzeug preserves sent casing)."""
	if not headers:
		return None
	target = name.lower()
	for key, value in headers.items():
		if key.lower() == target:
			return value
	return None


@dataclass
class PaymentResult:
	success: bool
	status: str  # captured / authorised / processing / failed
	gateway_transaction_id: str | None = None
	failure_code: str | None = None
	decline_code: str | None = None  # granular decline reason (Stripe decline_code)
	failure_reason: str | None = None
	# When the gateway is deliberately holding the charge rather than failing it —
	# Stripe's India pre-debit window, where the bank notifies the customer and the
	# intent sits in `processing` for 26 hours. Until then there is nothing to
	# reconcile and nothing to retry (ADR 0023).
	hold_until: str | None = None
	raw: dict = field(default_factory=dict)

	@property
	def failure(self) -> Failure:
		return {
			"failure_code": self.failure_code,
			"decline_code": self.decline_code,
			"failure_reason": self.failure_reason,
			"raw": self.raw,
		}


def token_check(payment_method) -> PaymentResult:
	"""The check of a method whose proof is the token the gateway issued on approval."""
	if payment_method.gateway_method_id:
		return PaymentResult(success=True, status="Validated")
	return PaymentResult(
		success=False,
		status="Failed",
		failure_code="token_missing",
		failure_reason="The gateway issued no token for this method.",
	)


@dataclass(frozen=True)
class VerifiedPayment:
	"""A payment as the gateway reports it, from a server-side read or a signed webhook.

	`order_id` is the gateway object Central created for the payer (a Razorpay order, a
	Stripe PaymentIntent). `receipt` is Central's own reference, where only Central can set
	it (Stripe metadata). Never fill either from a field the payer can set, such as Razorpay
	payment notes."""

	payment_id: str
	captured: bool
	amount: float  # major units
	currency: str
	order_id: str | None = None
	receipt: str | None = None
	failed: bool = False  # the gateway ended the payment unpaid: declined, failed or cancelled
	refunded: bool = False  # the gateway captured the payment and then gave all of it back

	def is_enough_for(self, amount, currency: str) -> bool:
		"""Whether this payment is captured, in `currency`, for at least `amount`."""
		return (
			self.captured
			and (self.currency or "").upper() == (currency or "").upper()
			and frappe.utils.flt(self.amount, 2) + 0.005 >= frappe.utils.flt(amount, 2)
		)


@dataclass
class RefundResult:
	status: str  # Completed / Pending / Failed
	gateway_refund_id: str | None = None
	raw: dict = field(default_factory=dict)
	# The gateway accepted the refund. A Pending refund is accepted but not paid out yet.
	success: bool = field(init=False)

	def __post_init__(self) -> None:
		self.success = self.status != "Failed"


@dataclass
class NormalisedEvent:
	gateway_event_id: str
	event_type: str
	payload: dict = field(default_factory=dict)
	# When the gateway raised the event, so a late delivery can be measured.
	occurred_at: datetime | None = None
	# The gateway's id for this delivery, when it is not the event id. For tracing only.
	delivery_id: str | None = None


class GatewayError(Exception):
	"""Generic gateway failure that is not a clean decline."""


class GatewayTimeout(GatewayError):
	"""Network/timeout failure. Retry MUST reuse the same idempotency key."""


class GatewayAuthError(GatewayError):
	"""The gateway rejected the credentials (bad/expired API key/secret).

	Distinct from GatewayTimeout (transient) — bad keys never become good on
	retry, so setup is rejected rather than queued.
	"""


@contextmanager
def customer_safe_gateway_errors():
	"""Turn a gateway failure into a message a customer can act on, and keep the gateway's own
	message, which can name a credential, in the Error Log for the operator."""
	try:
		yield
	except GatewayError as e:
		frappe.log_error(title=f"Payment gateway failed: {type(e).__name__}", message=frappe.get_traceback())
		message = (
			_("We could not reach the payment provider. Try again in a few minutes.")
			if isinstance(e, GatewayTimeout)
			else _(
				"The payment provider could not process this request. Contact support if this keeps happening."
			)
		)
		frappe.throw(message, frappe.ValidationError)


class GatewayUnsupported(GatewayError):
	"""The gateway does not support this optional capability."""


class WebhookNotFound(GatewayError):
	"""The stored webhook endpoint does not exist in the account these keys belong to."""


class PaymentNotFound(GatewayError):
	"""The gateway has no payment with this id in the account these keys belong to."""


class GatewayAdapter(ABC):
	"""One instance per Payment Gateway config row."""

	# Subclasses map their credential field → the common_site_config.json key
	# that overrides it. Lets ops keep live secrets in site config instead of
	# the Payment Gateway doc (DB). Empty = always read from the doc.
	conf_keys: ClassVar[dict[str, str]] = {}

	# The webhook events Central subscribes to on this gateway.
	webhook_events: ClassVar[tuple[str, ...]] = ()

	# Whether this provider can charge a saved method off-session at all. How MUCH
	# it may pull that way is not a property of the provider — Stripe is ceilingless
	# in USD and capped at ₹15,000 in INR — so the ceiling lives on the gateway's
	# currency row (ADR 0022) and is read through `gateways.capabilities`. The base
	# default is "can't charge off-session", so a new adapter opts in explicitly.
	supports_off_session_charge: bool = False

	def can_charge_silently(self, amount: float, currency: str) -> bool:
		"""True if this gateway may pull `amount` (major units) in `currency`
		off-session, without sending the customer back to authenticate."""
		if not self.supports_off_session_charge:
			return False
		from central.billing.gateways import capabilities

		return capabilities.is_within_silent_ceiling(self.gateway.name, currency, amount)

	def __init__(self, gateway):
		self.gateway = gateway

	def get_credential(self, field: str) -> str | None:
		"""Resolve a gateway credential, preferring common_site_config.json over
		the Payment Gateway doc. If `conf_keys[field]` is set in site config we use
		that; otherwise fall back to the encrypted password on the gateway doc."""
		conf_key = self.conf_keys.get(field)
		if conf_key:
			value = frappe.conf.get(conf_key)
			if value:
				return value
		# A credential that is neither in site config nor stored on the doc returns
		# None rather than raising: a non-secret field (e.g. Stripe's publishable
		# key) may simply be unconfigured, and a checkout flow must not die on a
		# ValidationError deep in the gateway.
		return self.gateway.get_password(field, raise_exception=False)

	def get_site_config_keys(self) -> dict[str, str]:
		"""The credential fields that site config sets, each with its site config key. Site
		config is `site_config.json` and `common_site_config.json` together."""
		return {field: key for field, key in self.conf_keys.items() if frappe.conf.get(key)}

	def default_currency(self) -> str | None:
		"""The gateway's default settlement currency (ISO code), or None.

		Resolved from the Payment Gateway Currency child table (issue #46 replaced
		the old scalar `currency` field): the row flagged is_default, else the first
		configured currency."""
		rows = self.gateway.get("currencies") or []
		default = next((r for r in rows if r.get("is_default")), None) or (rows[0] if rows else None)
		return (default.currency if default else None) or None

	# --- gateway setup (universal) ------------------------------------------

	@abstractmethod
	def validate_credentials(self) -> dict:
		"""Prove the configured keys work via the cheapest authenticated read.

		Returns the gateway account identity (at least `account_id`, and
		`currency` where the gateway exposes it) so setup can confirm the keys
		match the expected account. Raises GatewayAuthError on rejected
		credentials; GatewayTimeout on a transient failure. Never moves money.
		"""
		...

	# --- payment method lifecycle (universal) -------------------------------

	# A gateway that saves a payment method sets supports_off_session_charge and
	# implements the three methods below; for any other they raise GatewayUnsupported.

	def setup_payment_method(self, team, setup_data: dict) -> dict:
		"""Begin adding a payment method (Stripe SetupIntent / Razorpay mandate order).

		Returns the client-side handles (client_secret / order_id + key) the UI
		needs to complete authorisation. No money is moved here.
		"""
		raise GatewayUnsupported(f"{type(self).__name__} does not support setup_payment_method")

	def validate_payment_method(self, payment_method) -> PaymentResult:
		"""Prove the method is live (Stripe micro-charge + auto-refund). A failed check
		carries the gateway's failure_code, decline_code and failure_reason."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support validate_payment_method")

	def charge(self, invoice, payment_method, idempotency_key: str) -> PaymentResult:
		"""Charge a saved payment method without the customer."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support charge")

	# --- refund / webhooks (universal) ---------------------------------------

	@abstractmethod
	def refund(
		self, payment_attempt, amount, reason: str, idempotency_key: str | None = None
	) -> RefundResult:
		"""Refund a captured charge. The same key must never refund twice."""

	@abstractmethod
	def verify_webhook_signature(self, payload: bytes, headers: dict) -> bool: ...

	@abstractmethod
	def parse_webhook_event(self, payload: dict, headers: dict | None = None) -> NormalisedEvent: ...

	@abstractmethod
	def get_transaction_status(self, gateway_txn_id: str) -> str: ...

	# --- optional, gateway-specific capabilities ----------------------------
	# Default: unsupported. Implemented only where the gateway has the concept.

	def register_webhook(self, callback_url: str, events: list[str] | None = None) -> dict:
		"""Create the webhook endpoint at the gateway pointed at `callback_url`
		and return `{"endpoint_id", "secret"}` so setup can auto-fill the signing
		secret (no copy-paste from the gateway dashboard). `events` defaults to the
		adapter's required set. Gateways that can't self-register leave this
		unsupported and the admin enters the secret manually."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support register_webhook")

	def get_webhook(self, endpoint_id: str) -> dict:
		"""Read a webhook endpoint as `{"url", "is_active", "events"}`.

		Raises WebhookNotFound when the endpoint is not in the keys' account."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support get_webhook")

	def update_webhook_events(self, endpoint_id: str, callback_url: str, events: list[str]) -> None:
		"""Replace the events a webhook endpoint sends. The signing secret does not change."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support update_webhook_events")

	def create_order(
		self, amount, currency: str, receipt: str, notes: dict | None = None, customer: str | None = None
	) -> dict:
		"""Create a one-time checkout order/intent the client UI completes (top-up).
		`customer` is the gateway customer id the payment attaches to, so the method
		is reusable for later off-session charges. Returns the client-side handles
		(order_id + key / client_secret)."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support create_order")

	def create_checkout_session(
		self,
		amount,
		currency: str,
		receipt: str,
		success_url: str,
		cancel_url: str,
		notes: dict | None = None,
		customer: str | None = None,
	) -> dict:
		"""Create a gateway-hosted checkout the client redirects to (Stripe Checkout).
		Returns `{checkout_url, session_id}`. The wallet is credited only on return,
		after the session is confirmed paid (see get_checkout_session)."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support create_checkout_session")

	def cancel_setup(self, setup_reference: str) -> str:
		"""Close an unfinished payment method setup, so no card can be tried on it. Returns the
		status after the call: "canceled" or "expired" when closed, else the status the
		gateway kept because the setup finished or is processing."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support cancel_setup")

	def cancel_order(self, order_id: str) -> str:
		"""Close an unpaid top-up order, as `cancel_setup` closes a setup."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support cancel_order")

	def get_checkout_session(self, session_id: str) -> dict:
		"""Retrieve a hosted-checkout session to confirm it was paid (server-side)."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support get_checkout_session")

	def prepare_charge(self, invoice, receipt: str) -> str | None:
		"""Create, before any money moves, the gateway object an off-session charge runs
		against, and return its id for the caller to store. None where the charge needs
		none (Stripe dedupes the charge itself by its idempotency key)."""
		return None

	def get_refund_status(self, gateway_refund_id: str) -> str:
		"""Completed, Pending or Failed, as the gateway reports the refund now."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support get_refund_status")

	@staticmethod
	def webhook_references(payload: dict) -> set[str] | None:
		"""The ids a signed event names, to tell whether it concerns Central.

		None means the account is not shared with another product, so every event is kept."""
		return None

	@staticmethod
	def dispute_from_event(payload: dict) -> dict | None:
		"""`{id, payment_id, amount, reason, status}` of the dispute a verified webhook body
		carries, or None. `status` is open, won, lost or the gateway's own closing reason.
		A webhook trusts only `id` and `payment_id`, and reads the rest with `get_dispute`."""
		return None

	@staticmethod
	def refund_from_event(payload: dict) -> dict | None:
		"""`{id, status}` of the refund a verified webhook body carries, or None. A webhook
		trusts only `id`, and reads the status with `get_refund_status`."""
		return None

	def read_saved_card(self, setup_reference: str) -> dict:
		"""The card a setup saved, read from the gateway, or `{}` while it is not finished.
		Keys: payment_method, customer, mandate, brand, last4, exp_month, exp_year, and
		fingerprint, the gateway's id for the card or account across customers. A setup
		the bank refused gives only `setup_error`, with its failure_code and decline_code."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support read_saved_card")

	def read_finished_setup(self, setup_reference: str) -> dict:
		"""What a finished setup saved, read without changing anything, or `{}` while it is
		not finished. Keys: payment_method (None when the gateway makes it only on
		confirm), customer, and `payment` when the setup took an authorisation payment. An
		unfinished setup can give `unfinished_payment`, a payment the gateway has not finished,
		or `failure`, its latest failed try."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support read_finished_setup")

	def remove_saved_method(self, method_id: str, customer_reference: str | None = None) -> None:
		"""Remove a saved card or token at the gateway, so it can never be charged."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support remove_saved_method")

	def verify_payment(self, payment_id: str) -> VerifiedPayment:
		"""Read one payment back from the gateway (server-side). Raises PaymentNotFound when the
		gateway has no such payment, and GatewayTimeout when the gateway cannot be reached."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support verify_payment")

	def find_order_payment(self, order_id: str) -> VerifiedPayment | None:
		"""The captured payment on a gateway order Central created, or None while it has none.
		A hosted checkout id is accepted too, so reconciliation needs no second lookup."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support find_order_payment")

	def checkout_payment(self, session_id: str) -> VerifiedPayment | None:
		"""The payment on a hosted checkout, or None while it is unpaid. `order_id` is the session."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support checkout_payment")

	@staticmethod
	def payment_from_event(payload: dict) -> VerifiedPayment | None:
		"""The payment a verified webhook body names, or None if it names none. Only its
		`payment_id` is trusted: anyone who holds the webhook secret can sign a body, so
		what was paid is read with `verify_payment`."""
		return None

	def create_customer(self, team) -> str:
		raise GatewayUnsupported(f"{type(self).__name__} does not support create_customer")

	def update_customer(self, customer_id: str, info: dict) -> None:
		raise GatewayUnsupported(f"{type(self).__name__} does not support update_customer")

	def verify_payment_signature(self, data: dict) -> bool:
		"""Verify a client-side checkout callback signature (distinct from the
		webhook signature). Razorpay only; Stripe confirms via intent status."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support verify_payment_signature")

	def cancel_mandate(self, mandate_reference: str, customer_reference: str | None = None) -> bool:
		raise GatewayUnsupported(f"{type(self).__name__} does not support cancel_mandate")

	def get_mandate_status(self, mandate_reference: str) -> str:
		raise GatewayUnsupported(f"{type(self).__name__} does not support get_mandate_status")

	def get_token_state(self, customer_reference: str, token_reference: str) -> TokenState:
		"""A saved recurring token, read at the gateway."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support get_token_state")

	def get_dispute(self, dispute_id: str) -> dict | None:
		"""A dispute as the gateway reports it now, shaped as `dispute_from_event` gives it with
		`status` as open, won, lost or closed, or None when the gateway has no such dispute."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support get_dispute")

	def get_mandate_state(self, method) -> TokenState:
		"""The mandate or token a Payment Method holds, read at the gateway."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support get_mandate_state")

	@staticmethod
	def mandate_from_event(payload: dict) -> tuple[str | None, TokenState]:
		"""The mandate or token id a verified webhook body names, and its TokenState. A webhook
		trusts only the id, and reads the state with `get_mandate_state`."""
		raise GatewayUnsupported("This gateway sends no mandate events")

	def read_instrument_fingerprint(self, payment: dict) -> str | None:
		"""The gateway's id for the UPI ID or card a mandate payment authorised, across customers, or None."""
		raise GatewayUnsupported(f"{type(self).__name__} does not support read_instrument_fingerprint")
