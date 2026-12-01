import functools
import hmac
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlencode

import frappe
import requests
from frappe import _
from frappe.utils import get_url
from frappe.utils.password import get_decrypted_password
from frappe.utils.telemetry import capture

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

	def complete(self) -> dict:
		"""Make the user and the trial team, and return a one-time link that signs the user in."""
		self.validate()
		user = self.get_or_create_user()

		attribution = {"product": self.product, "utm_source": SIGNUP_SOURCE}
		# Team creation reads the owner from the session, so it runs as the new owner.
		frappe.set_user(user)
		try:
			team = create_trial_team(user, attribution, country=self.country)
		finally:
			frappe.set_user("Guest")
		self.alias_pulse_visitor(team)

		return {"user": user, "team": team, "login_url": get_login_url(user, self.product)}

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

		name = create_user(self.email, self.full_name, self.phone).name
		capture(
			"signup_verified",
			"central",
			user=name,
			properties={"product": self.product, "source": SIGNUP_SOURCE},
		)
		return name

	@property
	def full_name(self) -> str:
		return " ".join(part.strip() for part in (self.first_name, self.last_name) if part and part.strip())

	def alias_pulse_visitor(self, team: str) -> None:
		"""Join the product website's anonymous browsing (`aid`) to the Central team in Pulse."""
		if self.aid:
			frappe.enqueue(
				"central.signups.press_signup.send_pulse_alias",
				queue="short",
				enqueue_after_commit=True,
				previous_id=self.aid,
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


def get_login_url(user: str, product: str) -> str:
	"""A link that signs `user` in once, within LOGIN_KEY_EXPIRY_SECONDS."""
	key = frappe.generate_hash()
	frappe.cache.set(_cache_key(key), f"{user}\n{product}", ex=LOGIN_KEY_EXPIRY_SECONDS)
	query = urlencode({"key": key})

	return get_url(f"/api/method/central.api.signups.login_press_signup?{query}")


def redeem_login_key(key: str) -> tuple[str, str] | None:
	"""The user and product of a login key, which can be used only once. None when it is
	unknown, used or expired."""
	pipeline = frappe.cache.pipeline()
	pipeline.get(_cache_key(key))
	pipeline.delete(_cache_key(key))
	value, _deleted = pipeline.execute()
	if not value:
		return None

	user, product = value.decode().split("\n", 1)
	return user, product


def _cache_key(key: str) -> str:
	return frappe.cache.make_key(f"{LOGIN_KEY_PREFIX}{key}")
