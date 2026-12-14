import frappe
from frappe.rate_limiter import rate_limit
from frappe.utils import get_url

from central.api.models.sites import PressSignupResponse, ProductBranding
from central.signups.press_signup import PressSignup, open_signup, press_token_auth


# nosemgrep: guest-whitelisted-method -- returns public branding only, limited by IP.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=60, seconds=60)
def get_product(product: str) -> ProductBranding | None:
	"""The branding the signup pages show for a product. None when it is unknown or disabled."""
	# A guest reads this before signing in, and it holds nothing but public branding.
	branding = frappe.db.get_value(
		"Product",
		{"name": product, "enabled": 1},
		["title", "logo", "subtitle", "setup_messages"],
		as_dict=True,
	)
	if not branding:
		return None

	branding.setup_messages = [
		line.strip() for line in (branding.setup_messages or "").splitlines() if line.strip()
	]
	return ProductBranding(**branding)


# nosemgrep: guest-whitelisted-method -- the shared press token authenticates the caller.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@press_token_auth
def create_press_signup(
	email: str,
	first_name: str,
	country: str,
	product: str,
	last_name: str | None = None,
	phone: str | None = None,
	aid: str | None = None,
	agreed_to_partner_consent: bool = False,
) -> PressSignupResponse:
	"""Frappe Cloud v1 hands over a signup whose email it verified. Returns `user` and a one-time
	`login_url` for the browser."""
	signup = PressSignup(
		email,
		first_name,
		last_name,
		country,
		product,
		phone or None,
		aid or None,
		bool(agreed_to_partner_consent),
	)
	return PressSignupResponse(**signup.complete())


# nosemgrep: guest-whitelisted-method -- a single-use key that expires in two minutes signs the user in.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=30, seconds=60)
def login_press_signup(key: str) -> None:
	"""Sign in with the key from `create_press_signup`, make the trial team and open the product's
	site onboarding. A used or expired key opens the sign-in page."""
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = get_url(open_signup(key))
