from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import dns.exception
import dns.resolver
import frappe
from disposable_email_domains import blocklist
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cint, escape_html, random_string, today
from frappe.utils.telemetry import capture

from central.geo import warm_country_cache
from central.iam import STAFF_VIEWER_ROLE
from central.identity.doctype.consent_log.consent_log import ConsentLog, ConsentSource
from central.identity.email_code import EmailCode
from central.identity.two_factor import TwoFactorChallenge, needs_two_factor

if TYPE_CHECKING:
	from central.signups.doctype.product.product import Product

CENTRAL_USER_ROLE = "Central User"
STAFF_ROLE_PROFILE = "Frappe Employee"


def send_sign_in_code(email: str, full_name: str | None = None, product: str | None = None) -> None:
	"""Email a code to any address. A new address gets an account when the code is verified.

	A disabled account gets a notice instead of a code, so the caller cannot tell it apart.
	`product` labels the signup funnel event, and its branding replaces Frappe Cloud's."""
	from central.signups.doctype.product.product import get_email_product

	user = find_user(email)
	if user and not user.enabled:
		EmailCode(email).hold()
		_send_disabled_notice(email)
		return

	if (
		not user
		and frappe.get_cached_value("Central Settings", "Central Settings", "block_disposable_emails")
		and is_disposable_email(email)
	):
		frappe.throw(_("This email cannot be used to create an account."))

	subject, heading, brand = get_code_email(get_email_product(product), is_new_user=not user)
	EmailCode(email).send(subject, heading, None if user else full_name, brand)
	if not user:
		capture("signup_code_sent", "central", user=email, properties={"product": product})
		warm_country_cache()


def is_disposable_email(email: str) -> bool:
	"""True when the domain or a parent domain is on the disposable list or in Blocked Email Domains,
	or when the domain takes its mail on a Blocked Mail Server."""
	domain = email.rsplit("@", 1)[-1]
	parents = get_parent_domains(domain)
	if parents & blocklist or parents & get_listed_domains("blocked_email_domains"):
		return True

	servers = get_listed_domains("blocked_mail_servers")
	return bool(servers) and any(get_parent_domains(host) & servers for host in get_mail_servers(domain))


def get_mail_servers(domain: str) -> list[str]:
	"""The domain's MX hosts. A failed lookup returns none, so DNS trouble never stops a signup."""
	try:
		answer = dns.resolver.resolve(domain, "MX", lifetime=2)
	except dns.exception.DNSException:
		return []

	return [record.exchange.to_text(omit_final_dot=True) for record in answer]


def get_parent_domains(name: str) -> set[str]:
	"""The name and each parent domain above its top-level domain, in lower case."""
	labels = name.lower().strip(".").split(".")
	return {".".join(labels[index:]) for index in range(len(labels) - 1)}


def get_listed_domains(fieldname: str) -> set[str]:
	"""The domains of a Central Settings list, one per line."""
	value = frappe.get_cached_value("Central Settings", "Central Settings", fieldname) or ""
	return {line.strip(" @.").lower() for line in value.splitlines() if line.strip(" @.")}


def get_code_email(
	product: Product | None, is_new_user: bool
) -> tuple[Callable[[str], str], str, dict | None]:
	"""The subject builder, heading and header branding of a code email. A product with its own
	branding names itself instead of Frappe Cloud."""
	brand = product.get_email_brand() if product else None
	name = product.title if brand else "Frappe Cloud"
	if is_new_user:
		return (
			lambda code: _("{0} is your {1} signup code").format(code, name),
			_("Create your {0} account").format(escape_html(name)),
			brand,
		)

	return (
		lambda code: _("{0} is your {1} sign-in code").format(code, name),
		_("Sign in to {0}").format(escape_html(name)),
		brand,
	)


def sign_in_with_code(
	email: str, code: str, full_name: str | None = None, product: str | None = None
) -> dict:
	"""Sign in with a verified code, creating the account for a new address.

	A new address needs a name. Without one the code stays valid, so the person can add it.
	A user who needs two-factor gets a challenge instead of a session."""
	email_code = EmailCode(email)
	with email_code.lock():
		pending = email_code.verify(code)
		user = find_user(email)
		if user and not user.enabled:
			_throw_disabled()

		full_name = full_name or pending.get("full_name")
		if not user and not full_name:
			return {"needs_name": True}

		name = user.name if user else create_account_from_code(email, full_name)
		is_challenged = bool(user and needs_two_factor(name))
		if user and not is_challenged:
			ConsentLog.record_sign_in(name)
		email_code.discard()

	if is_challenged:
		return {"two_factor": TwoFactorChallenge.start(name)}

	sign_in(name, "emailed code")
	if not user:
		capture("signup_verified", "central", user=email, properties={"product": product})
		for invitation in get_pending_invitations(email):
			frappe.get_doc("Team Invitation", invitation).accept()

	return {"user": name}


def sign_in_with_two_factor(token: str, code: str) -> dict:
	"""Finish a sign-in that `sign_in_with_code` answered with a challenge."""
	user = TwoFactorChallenge(token).verify(code)
	if not frappe.db.get_value("User", user, "enabled"):
		_throw_disabled()

	ConsentLog.record_sign_in(user)
	sign_in(user, "emailed code and authenticator code")
	return {"user": user}


def sign_in(user: str, method: str) -> None:
	"""Give the request a session of `user`. The sign-in record names the `method`."""
	frappe.flags.sign_in_method = method
	frappe.local.login_manager.login_as(user)


def add_sign_in_method(doc, method: str | None = None) -> None:
	"""Name the method in Frappe's record of a sign-in that Central made."""
	if frappe.flags.sign_in_method and doc.operation == "Login" and doc.status == "Success":
		doc.subject = f"{doc.subject} ({frappe.flags.sign_in_method})"


def create_account_from_code(email: str, full_name: str) -> str:
	"""A new account from the email-code sign in. An invited email skips the per-IP count."""
	if not get_pending_invitations(email):
		count_new_account_from_ip()

	return create_user(email, full_name, source=ConsentSource.EMAIL_CODE).name


def get_new_account_limit() -> int:
	"""New accounts one IP may create per hour, so one actor cannot use up the global cap."""
	return cint(
		frappe.get_cached_value("Central Settings", "Central Settings", "new_accounts_per_ip_per_hour") or 10
	)


@rate_limit(limit=get_new_account_limit, seconds=60 * 60)
def count_new_account_from_ip() -> None:
	"""Count one new account against the caller's IP. Frappe refuses the IP past the limit."""


def create_user(email: str, full_name: str, phone: str | None = None, *, source: ConsentSource):
	"""Create a Website User whose email is already verified, and log the notice it accepted.

	An invited email skips the hourly cap, because a team admin asked for it."""
	if not get_pending_invitations(email):
		_enforce_signup_limit()
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": escape_html(full_name),
			"phone": phone,
			"enabled": 1,
			"new_password": random_string(10),
			"user_type": "Website User",
			"roles": [{"role": CENTRAL_USER_ROLE}],
		}
	)
	user.flags.ignore_password_policy = True
	user.flags.no_welcome_mail = True
	# A guest creates the account, and a guest has no User create permission.
	user.insert(ignore_permissions=True)
	ConsentLog.record(user.name, source)

	return user


def grant_central_user_role(doc, method: str | None = None) -> None:
	"""Give a newly created user the Central User role.

	A new user gets no team here. An invited user joins the invited team when the
	signup accepts the invitation. Anyone else creates a team in console onboarding."""
	if _should_skip_role_grant(doc):
		return

	if CENTRAL_USER_ROLE not in {row.role for row in doc.roles}:
		doc.add_roles(CENTRAL_USER_ROLE)


def ensure_staff_role_profile() -> None:
	"""Create the Frappe Employee role profile once. An operator may change it in Desk later.

	It holds Central User, because a role profile replaces every other role of its users."""
	if frappe.db.exists("Role Profile", STAFF_ROLE_PROFILE):
		return

	# Migrate and test setup run this as the system, not as a user.
	frappe.get_doc(
		{
			"doctype": "Role Profile",
			"role_profile": STAFF_ROLE_PROFILE,
			"roles": [{"role": CENTRAL_USER_ROLE}, {"role": STAFF_VIEWER_ROLE}],
		}
	).insert(ignore_permissions=True)


def ensure_system_manager_two_factor() -> None:
	"""Mark System Manager for two-factor, because Frappe's own sign-in page reads only role marks."""
	if not frappe.db.get_value("Role", "System Manager", "two_factor_auth"):
		frappe.db.set_value("Role", "System Manager", "two_factor_auth", 1)


def validate_user_image(doc, method: str | None = None) -> None:
	"""A profile photo must be a file uploaded to that user's photo field, not any URL."""
	if not doc.user_image or not doc.has_value_changed("user_image"):
		return

	is_uploaded = frappe.db.exists(
		"File",
		{
			"file_url": doc.user_image,
			"attached_to_doctype": "User",
			"attached_to_name": doc.name,
			"attached_to_field": "user_image",
		},
	)
	if not is_uploaded:
		frappe.throw(_("Upload the image again."))


def get_pending_invitations(email: str) -> list[str]:
	return frappe.get_all(
		"Team Invitation",
		filters={"email": email, "status": "Pending", "expires_on": [">=", today()]},
		pluck="name",
		order_by="creation asc",
	)


def find_user(email: str):
	"""The name and `enabled` of the user with this email. Administrator and Guest count as disabled,
	because a mailbox alone must never open them."""
	user = frappe.db.get_value("User", {"email": email}, ["name", "enabled"], as_dict=True)
	if user and user.name in frappe.STANDARD_USERS:
		user.enabled = 0
	return user


def _send_disabled_notice(email: str) -> None:
	frappe.sendmail(
		recipients=[email],
		subject=_("Your Frappe Cloud account is disabled"),
		template="notification",
		args={
			"title": _("Your account is disabled"),
			"paragraphs": [
				_(
					"Someone tried to sign in to Frappe Cloud with this email. "
					"Contact support to restore access."
				)
			],
			"footer_note": _(
				"You are receiving this because someone tried to sign in to Frappe Cloud with this email."
			),
		},
	)


def _throw_disabled() -> None:
	frappe.throw(_("This account is disabled. Contact support to restore access."), frappe.ValidationError)


def _enforce_signup_limit() -> None:
	limit = cint(frappe.get_system_settings("max_signups_allowed_per_hour") or 300)
	if frappe.db.get_creation_count("User", 60) >= limit:
		frappe.throw(
			_("Too many users signed up recently. Please try again in an hour."),
			frappe.TooManyRequestsError,
		)


def _should_skip_role_grant(doc) -> bool:
	if not doc.enabled:
		return True
	if frappe.flags.in_install or frappe.flags.in_migrate:
		return True

	return not frappe.db.exists("Role", CENTRAL_USER_ROLE)
