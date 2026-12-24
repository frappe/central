from __future__ import annotations

import secrets

import frappe
import pyotp
from frappe import _
from frappe.auth import get_login_attempt_tracker
from frappe.twofactor import claim_totp_code, clear_default, get_default, get_otpsecret_for_, set_default


class TwoFactorError(frappe.ValidationError):
	"""The authenticator code is wrong, or the sign-in took too long."""


class TwoFactorChallenge:
	"""The authenticator step between a verified email code and a session.

	It shares the secret with Frappe's own sign-in page, so one setup covers both."""

	def __init__(self, token: str) -> None:
		self.token = token
		self.cache_key = f"auth:two-factor:{token}"

	@classmethod
	def start(cls, user: str) -> dict:
		"""The token of a new challenge, with a `setup_uri` for a user who has no authenticator yet."""
		challenge = cls(secrets.token_urlsafe(32))
		frappe.cache.set_value(challenge.cache_key, user, expires_in_sec=10 * 60)
		return {
			"token": challenge.token,
			"setup_uri": None if get_default(f"{user}_otplogin") else get_setup_uri(user),
		}

	def verify(self, code: str) -> str:
		"""The user of a correct code. The first correct code finishes the setup."""
		user = frappe.cache.get_value(self.cache_key, use_local_cache=False)
		if not user:
			frappe.throw(_("This sign-in has expired. Start again."), TwoFactorError)

		tracker = get_login_attempt_tracker(user)
		if not pyotp.TOTP(get_otpsecret_for_(user)).verify(code) or not claim_totp_code(user, code):
			tracker.add_failure_attempt()
			frappe.throw(
				_("That code is incorrect. Enter the newest code from your authenticator app."),
				TwoFactorError,
			)

		tracker.add_success_attempt()
		set_default(f"{user}_otplogin", 1)
		frappe.cache.delete_value(self.cache_key)
		return user


def get_setup_uri(user: str) -> str:
	"""The address an authenticator app reads from the QR code."""
	# A setup that someone else opened and left must not keep a working secret.
	clear_default(f"{user}_otpsecret")
	email = frappe.db.get_value("User", user, "email")
	issuer = frappe.get_system_settings("otp_issuer_name")
	return pyotp.TOTP(get_otpsecret_for_(user)).provisioning_uri(email, issuer_name=issuer)
