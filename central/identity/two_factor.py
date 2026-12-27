from __future__ import annotations

import secrets

import frappe
import pyotp
from frappe import _
from frappe.auth import get_login_attempt_tracker
from frappe.core.doctype.activity_log.activity_log import add_authentication_log
from frappe.twofactor import (
	PARENT_FOR_DEFAULTS,
	claim_totp_code,
	get_default,
	get_otpsecret_for_,
	set_default,
	two_factor_is_enabled,
)
from frappe.utils import escape_html, get_system_timezone, now_datetime
from frappe.utils.password import encrypt

from central.identity.email_code import EmailCode

# Frappe's mark on a user who finished the authenticator setup.
SETUP_DONE_SUFFIX = "_otplogin"
EXPIRY_SECONDS = 10 * 60


class TwoFactorError(frappe.ValidationError):
	"""The authenticator code is wrong, or the sign-in took too long."""


def needs_two_factor(user: str) -> bool:
	"""Whether a sign-in of `user` needs an authenticator code.

	1. Nobody needs one while System Settings has two-factor off.
	2. A staff account needs one, whatever its roles are marked.
	3. Any other user needs one when a role of theirs is marked for two-factor."""
	# api_access imports central.users, which imports this module.
	from central.identity.api_access import is_staff_account

	return bool(two_factor_is_enabled() and (is_staff_account(user) or two_factor_is_enabled(user)))


class TwoFactorChallenge:
	"""The authenticator step between a verified email code and a session.

	It shares the finished secret with Frappe's own sign-in page, so one setup covers both."""

	def __init__(self, token: str) -> None:
		self.token = token
		self.cache_key = f"auth:two-factor-challenge:{token}"

	@classmethod
	def start(cls, user: str) -> dict:
		"""The token of a new challenge, with a `setup_uri` for a user who has no authenticator yet."""
		challenge = cls(secrets.token_urlsafe(32))
		challenge._store({"user": user, "wrong_codes": 0})
		return {
			"token": challenge.token,
			"setup_uri": None if has_authenticator(user) else start_setup(user),
		}

	def verify(self, code: str) -> str:
		"""The user of a correct code. The first correct code finishes the setup."""
		with frappe.cache.lock(frappe.cache.make_key(f"{self.cache_key}:lock"), timeout=10):
			challenge = frappe.cache.get_value(self.cache_key, use_local_cache=False)
			secret = get_secret(challenge["user"]) if challenge else None
			if not secret:
				frappe.throw(_("This sign-in has expired. Start again."), TwoFactorError)

			user = challenge["user"]
			tracker = get_login_attempt_tracker(user)
			if not pyotp.TOTP(secret).verify(code) or not claim_totp_code(user, code):
				tracker.add_failure_attempt()
				self._refuse(challenge)

			tracker.add_success_attempt()
			if not has_authenticator(user):
				finish_setup(user, secret)
			frappe.cache.delete_value(self.cache_key)

		return user

	def _refuse(self, challenge: dict) -> None:
		"""Log and count a wrong code. The last one allowed ends the challenge."""
		add_authentication_log("Incorrect authenticator code", challenge["user"], status="Failed")
		challenge["wrong_codes"] += 1
		if challenge["wrong_codes"] >= EmailCode.get_max_attempts():
			frappe.cache.delete_value(self.cache_key)
			frappe.throw(_("Too many incorrect codes. Start again."), TwoFactorError)

		self._store(challenge)
		frappe.throw(
			_("That code is incorrect. Enter the newest code from your authenticator app."),
			TwoFactorError,
		)

	def _store(self, challenge: dict) -> None:
		frappe.cache.set_value(self.cache_key, challenge, expires_in_sec=EXPIRY_SECONDS)


def has_authenticator(user: str) -> bool:
	return bool(get_default(f"{user}{SETUP_DONE_SUFFIX}"))


def get_secret(user: str) -> str | None:
	"""The secret that checks a code: the saved one, or the one of a setup in progress."""
	if has_authenticator(user):
		return get_otpsecret_for_(user)
	return frappe.cache.get_value(_setup_key(user), use_local_cache=False)


def start_setup(user: str) -> str:
	"""The address an authenticator app reads from the QR code of a new secret.

	Only a finished setup saves its secret, so one that was opened and left never works later."""
	secret = pyotp.random_base32()
	frappe.cache.set_value(_setup_key(user), secret, expires_in_sec=EXPIRY_SECONDS)
	email = frappe.db.get_value("User", user, "email")
	issuer = frappe.get_system_settings("otp_issuer_name")
	return pyotp.TOTP(secret).provisioning_uri(email, issuer_name=issuer)


def finish_setup(user: str, secret: str) -> None:
	set_default(f"{user}_otpsecret", encrypt(secret))
	set_default(f"{user}{SETUP_DONE_SUFFIX}", 1)
	frappe.cache.delete_value(_setup_key(user))


def notify_authenticator_setup(doc, method: str | None = None) -> None:
	"""Email the person whose authenticator was just set up, on Central's or Frappe's sign-in page."""
	if doc.parent != PARENT_FOR_DEFAULTS or not doc.defkey.endswith(SETUP_DONE_SUFFIX):
		return

	time = frappe.format(now_datetime(), {"fieldtype": "Datetime"})
	frappe.sendmail(
		recipients=[frappe.db.get_value("User", doc.defkey.removesuffix(SETUP_DONE_SUFFIX), "email")],
		subject=_("An authenticator app was set up on your Frappe Cloud account"),
		template="notification",
		args={
			"title": _("An authenticator app was set up"),
			"paragraphs": [
				_("It was set up on {0} ({1}) from the IP address {2}.").format(
					time,
					get_system_timezone(),
					escape_html(getattr(frappe.local, "request_ip", None) or _("unknown")),
				),
				_("If this was not you, tell a Frappe Cloud admin at once."),
			],
			"footer_note": _(
				"You are receiving this because an authenticator app was set up on your Frappe Cloud account."
			),
		},
	)


def _setup_key(user: str) -> str:
	return f"auth:two-factor-setup:{user}"
