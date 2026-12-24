import functools
import hmac
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode

import frappe
import requests
from frappe import _
from frappe.twofactor import two_factor_is_enabled
from frappe.utils import get_url
from frappe.utils.password import get_decrypted_password
from frappe.utils.telemetry import capture

from central.identity.doctype.consent_log.consent_log import ConsentSource
from central.signups.doctype.product.product import get_signup_product
from central.site_provisioning import create_trial_team
from central.users import create_user

TOKEN_HEADER = "X-Press-Token"
LOGIN_KEY_PREFIX = "central:press-signup-login:"
LOGIN_KEY_EXPIRY_SECONDS = 120
SIGNUP_SOURCE = "frappe-cloud-v1"


def press_token_auth(func: Callable) -> Callable:
	"""Refuse the call unless X-Press-Token matches Central Settings, Press Signup Token.
	An empty setting refuses every call. Not the Authorization header: Frappe claims it."""

	@functools.wraps(func)
	def wrapper(*args, **kwargs):
		if not _is_press_token(frappe.get_request_header(TOKEN_HEADER) or ""):
			frappe.throw(_("Invalid press signup token."), frappe.AuthenticationError)

		return func(*args, **kwargs)

	return wrapper


def _is_press_token(token: str) -> bool:
	expected = get_decrypted_password(
		"Central Settings", "Central Settings", "press_signup_token", raise_exception=False
	)
	# Bytes, not str: compare_digest raises TypeError on a non-ASCII string.
	return bool(expected and token) and hmac.compare_digest(expected.encode(), token.encode())


@dataclass
class PressSignup:
	"""A signup that Frappe Cloud v1 verified by email code and hands to Central."""

	email: str
	first_name: str
	last_name: str | None
	country: str
	product: str
	phone: str | None = None
	aid: str | None = None
	agreed_to_partner_consent: bool = False

	def complete(self) -> dict:
		"""Make the user and return a one-time link that signs the user in. The link makes the
		trial team, because team creation runs as the signed-in owner."""
		self.validate()
		user = self.get_or_create_user()
		login = {
			"user": user,
			"product": self.product,
			"country": self.country,
			"aid": self.aid,
			"agreed_to_partner_consent": self.agreed_to_partner_consent,
		}

		return {"user": user, "login_url": get_login_url(login)}

	def validate(self) -> None:
		self.email = self.email.strip().lower()
		frappe.utils.validate_email_address(self.email, throw=True)
		if not self.first_name.strip():
			frappe.throw(_("Enter your first name."), frappe.ValidationError)
		if not frappe.db.exists("Country", self.country):
			frappe.throw(_("Choose a valid country."), frappe.ValidationError)
		get_signup_product(self.product)

	def get_or_create_user(self) -> str:
		"""v1 verified the mailbox, so an existing enabled user signs in and a new one is created."""
		user = frappe.db.get_value("User", {"email": self.email}, ["name", "enabled"], as_dict=True)
		if user and not user.enabled:
			frappe.throw(_("This account is disabled. Contact support to restore access."))
		if user:
			return user.name

		name = create_user(self.email, self.full_name, self.phone, source=ConsentSource.FRAPPE_CLOUD_V1).name
		capture(
			"signup_verified",
			"central",
			user=self.email,
			properties={"product": self.product, "source": SIGNUP_SOURCE},
		)
		return name

	@property
	def full_name(self) -> str:
		return " ".join(part.strip() for part in (self.first_name, self.last_name) if part and part.strip())


def open_signup(key: str) -> str:
	"""Sign in with a login key, make the trial team, and return the page to open. A used or
	expired key, or a user with a two-factor role, returns the sign-in page."""
	login = redeem_login_key(key)
	if not login or two_factor_is_enabled(login["user"]):
		return "/dashboard/login"

	frappe.local.login_manager.login_as(login["user"])
	attribution = {
		"product": login["product"],
		"utm_source": SIGNUP_SOURCE,
		"agreed_to_partner_consent": login.get("agreed_to_partner_consent", False),
	}
	team = create_trial_team(login["user"], attribution, country=login["country"])
	alias_pulse_visitor(login["aid"], team)
	# A GET does not commit by default, and the new team must persist.
	frappe.local.flags.commit = True

	return f"/dashboard/onboarding/site?{urlencode({'product': login['product']})}"


def alias_pulse_visitor(aid: str | None, team: str) -> None:
	"""Join the product website's anonymous browsing (`aid`) to the Central team in Pulse."""
	if aid:
		frappe.enqueue(
			"central.signups.press_signup.send_pulse_alias",
			queue="short",
			enqueue_after_commit=True,
			previous_id=aid,
			team=team,
		)


def send_pulse_alias(previous_id: str, team: str) -> None:
	"""Best effort: a lost alias leaves the funnel unstitched and nothing else."""
	host, api_key = frappe.conf.get("pulse_host"), frappe.conf.get("pulse_api_key")
	if not host or not api_key:
		return

	try:
		requests.post(
			f"{host.rstrip('/')}/api/method/pulse.api.alias",
			headers={"X-Pulse-API-Key": api_key},
			json={"previous_id": previous_id, "team": team},
			timeout=10,
		).raise_for_status()
	except requests.RequestException:
		frappe.log_error(title="Pulse alias for press signup failed")


def get_login_url(login: dict) -> str:
	"""A link that signs `login["user"]` in once, within LOGIN_KEY_EXPIRY_SECONDS."""
	key = frappe.generate_hash()
	# nosemgrep: frappe-cache-breaks-multitenancy -- make_key adds the site prefix; the redeem needs a raw get and delete.
	frappe.cache.set(_cache_key(key), frappe.as_json(login), ex=LOGIN_KEY_EXPIRY_SECONDS)
	query = urlencode({"key": key})

	return get_url(f"/api/method/central.api.signups.login_press_signup?{query}")


def redeem_login_key(key: str) -> dict | None:
	"""The signup that a login key holds. A key works once, so a second use and an expired or
	unknown key return None."""
	# One transaction, so two requests with the same key cannot both read it.
	pipeline = frappe.cache.pipeline()
	pipeline.get(_cache_key(key))
	pipeline.delete(_cache_key(key))
	value, _deleted = pipeline.execute()

	return frappe.parse_json(value.decode()) if value else None


def _cache_key(key: str) -> str:
	return frappe.cache.make_key(f"{LOGIN_KEY_PREFIX}{key}")
