# Copyright (c) 2026, Frappe and contributors
# For license information, please see license.txt
"""Customer names, and reading and undoing a Razorpay setup, part of the Razorpay adapter."""

import unicodedata
from contextlib import contextmanager

import frappe
import razorpay
import requests

from central.billing.gateways.base import (
	GatewayError,
	GatewayTimeout,
	MandateState,
	TokenState,
)

# Razorpay raises these for transient/server failures; a refused request is BadRequestError.
TRANSIENT = (razorpay.errors.GatewayError, razorpay.errors.ServerError, requests.exceptions.RequestException)
# The most of a Razorpay error answer kept for an operator to send to support.
ANSWER_LIMIT = 2000
# The fields of a failed payment an operator needs to ask Razorpay or the bank about it.
FAILURE_DETAIL_KEYS = ("id", "error_code", "error_description", "error_reason", "error_source", "error_step")
# Razorpay's rule for a customer name: these symbols besides letters and digits, a letter
# or digit first, and a letter, digit, period or ")" last. It counts an accented or non-Latin
# letter as more than one character and its error names 50 as the most, so the length is in
# UTF-8 bytes.
NAME_SYMBOLS = " .'/@&_-–()"
NAME_LAST = ".)"
NAME_LEAST_BYTES = 3
NAME_MOST_BYTES = 50
# Razorpay charges a recurring token only when it is `confirmed`. A status not named here,
# such as `initiated`, still waits for the bank.
TOKEN_STATUSES = {
	"confirmed": MandateState.CHARGEABLE,
	"paused": MandateState.PAUSED,
	"rejected": MandateState.REFUSED,
	"cancelled": MandateState.REVOKED,
}


class RazorpaySetup:
	"""Setup reads, token status and token removal for the Razorpay adapter."""

	def _client(self):
		client = razorpay.Client(auth=(self.get_credential("api_key"), self.get_credential("api_secret")))
		# The SDK raises with the error's description only. Keep Razorpay's whole answer for support.
		client.session.hooks["response"].append(
			lambda response, *args, **kwargs: _keep_answer(client, response)
		)
		return client

	@contextmanager
	def _client_with_gateway_errors(self):
		"""A client whose refused or failed call raises as Central's gateway error, with Razorpay's
		whole answer. A caller can still read Razorpay's text, such as "already exists"."""
		client = self._client()
		try:
			yield client
		except TRANSIENT as error:
			raise GatewayTimeout(with_answer(client, error)) from error
		except razorpay.errors.BadRequestError as error:
			raise GatewayError(with_answer(client, error)) from error

	def read_finished_setup(self, setup_reference: str) -> dict:
		"""The payment that authorised a token on the setup order, or `{}`. Read only.
		An order Razorpay does not have saved nothing. An order with no such payment gives
		the id of a payment Razorpay has not finished as `unfinished_payment`, else the
		latest failed try as `failure`, when it has one."""
		try:
			payments = order_payments(self._client(), setup_reference)
		except TRANSIENT as e:
			raise GatewayTimeout(str(e)) from e
		except razorpay.errors.BadRequestError as e:
			if is_missing_id(e):
				return {}
			raise GatewayError(str(e)) from e
		payment = next((p for p in payments if is_token_authorisation(p)), None)
		if not payment:
			return _unfinished_or_failed(payments)
		return {
			"payment_method": payment["token_id"],
			"customer": payment.get("customer_id"),
			"payment": payment,
		}

	def remove_saved_method(self, method_id: str, customer_reference: str | None = None) -> None:
		"""Cancel the recurring token. A token already cancelled or gone counts as removed."""
		try:
			self.cancel_mandate(method_id, customer_reference=customer_reference)
		except razorpay.errors.BadRequestError as e:
			if not (is_missing_id(e) or is_already_cancelled(e)):
				raise

	@staticmethod
	def mandate_from_event(payload: dict) -> tuple[str | None, TokenState]:
		"""A `token.*` event. Razorpay sends the token as `payload.token.entity`."""
		token = ((payload.get("payload") or {}).get("token") or {}).get("entity") or {}
		return token.get("id"), token_state(token)

	def read_instrument_fingerprint(self, payment: dict) -> str | None:
		"""What identifies the UPI ID or card a mandate payment authorised, across customers.
		Razorpay gives a card no fingerprint, so a card is keyed on what its token shows of it."""
		if payment.get("vpa"):
			return f"upi:{payment['vpa'].lower()}"

		card = self._read_token(payment).get("card") or {}
		if not card.get("last4"):
			return None
		parts = (card.get(key) for key in ("network", "issuer", "last4", "expiry_month", "expiry_year"))
		return "card:" + ":".join(str(part or "") for part in parts)

	def _read_token(self, payment: dict) -> dict:
		"""The mandate token, or `{}` when Razorpay cannot give it. The mandate is already
		registered, so a failed read must not undo it."""
		try:
			return self._client().token.fetch(payment.get("customer_id"), payment["token_id"])
		except (*TRANSIENT, razorpay.errors.BadRequestError):
			frappe.log_error(title=f"Razorpay token {payment['token_id']} not read for its fingerprint")
			return {}

	def get_mandate_state(self, method) -> TokenState:
		"""Razorpay has no mandate id of its own: the recurring token is the mandate."""
		return self.get_token_state(method.gateway_customer_id, method.gateway_method_id)

	def get_token_state(self, customer_reference: str, token_reference: str) -> TokenState:
		"""Razorpay refuses a charge on a token that is not `confirmed` as `request_refused`."""
		try:
			token = self._client().token.fetch(customer_reference, token_reference)
		except TRANSIENT as error:
			raise GatewayTimeout(str(error)) from error
		except razorpay.errors.BadRequestError as error:
			raise GatewayError(str(error)) from error
		return token_state(token)


def customer_name(name: str | None, team: str | None) -> str | None:
	"""The name Razorpay accepts for a customer: the legal name cleaned to its rule, else the
	team ID. On Razorpay the name is only a label, so the legal name on invoices stays as typed."""
	return _cleaned_name(unicodedata.normalize("NFC", name or "")) or team


def _cleaned_name(name: str) -> str:
	# Razorpay refuses vowel signs and other combining marks, as in Devanagari or Tamil.
	if _has_combining_mark(name):
		return ""
	name = _trimmed(_cut_to_length(" ".join("".join(c for c in name if _is_name_character(c)).split())))
	return name if len(name.encode()) >= NAME_LEAST_BYTES else ""


def _has_combining_mark(name: str) -> bool:
	return any(unicodedata.category(character).startswith("M") for character in name)


def _cut_to_length(name: str) -> str:
	while len(name.encode()) > NAME_MOST_BYTES:
		name = name[:-1]
	return name


def _trimmed(name: str) -> str:
	while name and not _is_name_character(name[0], symbols=""):
		name = name[1:]
	while name and not _is_name_character(name[-1], symbols=NAME_LAST):
		name = name[:-1]
	return name


def _is_name_character(character: str, symbols: str = NAME_SYMBOLS) -> bool:
	return character.isalpha() or character in "0123456789" or character in symbols


def token_state(token: dict) -> TokenState:
	"""A Razorpay token entity in Central's words. Its `max_amount` is in paise."""
	paise = token.get("max_amount")
	return TokenState(
		token_status(token),
		(token.get("recurring_details") or {}).get("failure_reason"),
		paise / 100 if paise else None,
	)


def token_status(token: dict) -> MandateState:
	"""The MandateState of a Razorpay token entity."""
	status = ((token.get("recurring_details") or {}).get("status") or "").lower()
	return TOKEN_STATUSES.get(status, MandateState.WAITING)


def failure_from_payment(payment: dict) -> dict | None:
	"""The decline on a Razorpay payment entity, shaped like `decline.Failure`. None when it
	has none. Razorpay's `error_reason` is the granular bucket, the decline code analogue."""
	if not payment.get("error_code") and not payment.get("error_reason"):
		return None
	return {
		"failure_code": payment.get("error_code"),
		"decline_code": payment.get("error_reason"),
		"failure_reason": payment.get("error_description"),
		"raw": {key: payment.get(key) for key in FAILURE_DETAIL_KEYS},
	}


def _unfinished_or_failed(payments: list[dict]) -> dict:
	# A `created` payment can still be approved, so the setup cannot end yet.
	unfinished = next((payment for payment in payments if payment.get("status") == "created"), None)
	if unfinished:
		return {"unfinished_payment": unfinished.get("id")}
	return _latest_failure(payments)


def _latest_failure(payments: list[dict]) -> dict:
	failed = [payment for payment in payments if payment.get("status") == "failed"]
	if not failed:
		return {}
	failure = failure_from_payment(max(failed, key=lambda payment: payment.get("created_at") or 0))
	return {"failure": failure} if failure else {}


def is_token_authorisation(payment: dict) -> bool:
	# A refunded setup payment still left its token, which a retried release must remove.
	return payment.get("status") in ("authorized", "captured", "refunded") and bool(payment.get("token_id"))


def is_missing_id(error: razorpay.errors.BadRequestError) -> bool:
	"""True when Razorpay has no object with the id asked for. The SDK keeps only the
	error description, which reads "The id provided does not exist"."""
	return "does not exist" in str(error).lower()


def is_already_cancelled(error: razorpay.errors.BadRequestError) -> bool:
	"""True when Razorpay refuses to cancel a token because it is no longer live. The SDK
	keeps only the error description."""
	message = str(error).lower()
	return "already" in message and ("cancel" in message or "deleted" in message)


def order_payments(client, order_id: str) -> list[dict]:
	return (client.order.payments(order_id) or {}).get("items") or []


def _keep_answer(client, response) -> None:
	if not response.ok:
		client.last_error_answer = response.text[:ANSWER_LIMIT]


def with_answer(client, error: Exception) -> str:
	"""The error with the answer Razorpay sent for it, as support asks for it."""
	answer = getattr(client, "last_error_answer", None)
	return f"{error} | Razorpay answer: {answer}" if answer else str(error)
