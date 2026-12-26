import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.sessions import get_csrf_token
from frappe.utils import validate_email_address

from central.identity.doctype.consent_log.consent_log import ConsentSource
from central.identity.doctype.team_invitation.team_invitation import get_invitation_by_token
from central.identity.email_code import EmailCode
from central.users import create_user, send_sign_in_code, sign_in, sign_in_with_code, sign_in_with_two_factor

FULL_NAME_MAX_LENGTH = 140
# The rate limit key holds its window, so the window cannot follow a setting.
RATE_LIMIT_WINDOW_SECONDS = 10 * 60


# nosemgrep: guest-whitelisted-method -- sending is limited by IP and by email.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=RATE_LIMIT_WINDOW_SECONDS, methods="POST")
@rate_limit(
	key="email",
	ip_based=False,
	endpoint="central.auth.code_send",
	limit=EmailCode.get_max_sends,
	seconds=RATE_LIMIT_WINDOW_SECONDS,
	methods="POST",
)
def send_code(email: str, full_name: str | None = None, product: str | None = None) -> dict:
	"""Email a sign-in code. A new email gets a code too, and the account is made on verify."""
	email = _validated_email(email)
	send_sign_in_code(email, _optional_full_name(full_name), _known_product(product))

	return {"message": _("We sent a code to {0}.").format(email)}


# nosemgrep: guest-whitelisted-method -- a short-lived code and an attempt limit authenticate the user.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=RATE_LIMIT_WINDOW_SECONDS, methods="POST")
@rate_limit(
	key="email",
	ip_based=False,
	endpoint="central.auth.code_verify",
	limit=10,
	seconds=RATE_LIMIT_WINDOW_SECONDS,
	methods="POST",
)
def verify_code(email: str, code: str, full_name: str | None = None, product: str | None = None) -> dict:
	"""Sign in with an emailed code. Returns `needs_name` when a new account has no name yet,
	`two_factor` when `verify_two_factor` must follow, and the new session's CSRF token once signed in."""
	email = _validated_email(email)
	if not _is_six_digits(code):
		frappe.throw(_("Enter the 6-digit code from your email."), frappe.ValidationError)

	result = sign_in_with_code(email, code, _optional_full_name(full_name), _known_product(product))
	if "user" in result:
		result["csrf_token"] = get_csrf_token()
	return result


# nosemgrep: guest-whitelisted-method -- the token proves the email step, and wrong codes lock the user.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=RATE_LIMIT_WINDOW_SECONDS, methods="POST")
def verify_two_factor(token: str, code: str) -> dict:
	"""Sign in with the authenticator code that `verify_code` asked for."""
	if not _is_six_digits(code):
		frappe.throw(_("Enter the 6-digit code from your authenticator app."), frappe.ValidationError)

	return {**sign_in_with_two_factor(token, code), "csrf_token": get_csrf_token()}


# nosemgrep: guest-whitelisted-method -- the emailed token verifies the address, and the IP rate limit applies.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=10, seconds=RATE_LIMIT_WINDOW_SECONDS, methods="POST")
def sign_up_with_invitation(token: str, full_name: str) -> dict:
	"""Create the invited user's account and join the team.

	The emailed token verifies the address. An existing account must sign in instead."""
	full_name = _required_full_name(full_name)
	invitation = get_invitation_by_token(token)
	if not invitation.is_pending:
		frappe.throw(
			_("This invitation is no longer valid. Ask a team admin to send a new invitation."),
			frappe.ValidationError,
		)
	if frappe.db.exists("User", {"email": invitation.email}):
		frappe.throw(
			_("An account with this email already exists. Sign in to accept."), frappe.ValidationError
		)

	user = create_user(invitation.email, full_name, source=ConsentSource.INVITATION)
	sign_in(user.name, "invitation link")
	# Only this invitation: the others for the email stay pending for the user to answer.
	invitation.accept()

	return {"user": user.name, "team": invitation.team}


def _is_six_digits(code: str) -> bool:
	return len(code) == 6 and code.isascii() and code.isdigit()


def _validated_email(email: str) -> str:
	if len(email) > 254:
		frappe.throw(_("Enter a valid email address."), frappe.ValidationError)

	email = email.strip().lower()
	if validate_email_address(email, throw=True) != email:
		frappe.throw(_("Enter a valid email address."), frappe.ValidationError)

	return email


def _optional_full_name(full_name: str | None) -> str | None:
	return None if full_name is None else _required_full_name(full_name)


def _required_full_name(full_name: str) -> str:
	# No User exists yet to validate, so the name is checked here.
	if not full_name.strip():
		frappe.throw(_("Enter your full name."), frappe.ValidationError)

	full_name = full_name.strip()
	if len(full_name) > FULL_NAME_MAX_LENGTH:
		frappe.throw(
			_("Enter a full name with {0} characters or fewer.").format(FULL_NAME_MAX_LENGTH),
			frappe.ValidationError,
		)

	return full_name


def _known_product(product: str | None) -> str | None:
	"""A guest names the product to label funnel events and brand the code email. An unknown one is dropped."""
	return product if product and frappe.db.exists("Product", product) else None
