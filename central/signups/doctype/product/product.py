# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

import re
from urllib.parse import urlsplit

import frappe
from frappe import _
from frappe.email.email_body import inline_style_in_html
from frappe.model.document import Document
from frappe.utils import add_days, cint, escape_html, formatdate, get_email_address, nowdate
from frappe.utils.html_utils import sanitize_html

from central.api.models.servers import ImagePage
from central.api.models.sites import EmailPreview

PRODUCT_KEY_PATTERN = re.compile(r"[a-z][a-z0-9-]*")
# A Frappe app's module name, which Cargo writes as the image's app tag.
# A path on the site itself, never another host.
LANDING_ROUTE_PATTERN = re.compile(r"/[A-Za-z0-9_/-]*")
# A path on the site, which can name a whitelisted method such as /api/method/app.module.method.
CONNECTOR_ROUTE_PATTERN = re.compile(r"(?!.*(//|\.\.))/[A-Za-z0-9_./-]*")
# A bare host name, such as mcp.example.com, with no scheme, port or path.
HOST_PATTERN = re.compile(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+")
APP_NAME_PATTERN = re.compile(r"[a-z][a-z0-9_]*")
# A Frappe branch as Cargo writes it in the image's frappe_version tag.
FRAPPE_VERSION_PATTERN = re.compile(r"develop|version-[0-9]+(-hotfix)?")
# The lifecycle emails a product can add a note to, as in Product Email Note.
PRODUCT_EMAILS = (
	"site_ready",
	"trial_unopened",
	"trial_tips",
	"trial_check_in",
	"trial_expiring",
	"trial_ended",
	"trial_deletion_soon",
	"trial_converted",
)
# The emails that welcome a customer to a new site, which carry the getting started link.
GETTING_STARTED_EMAILS = ("site_ready", "trial_unopened")
# The emails whose button opens the site itself.
SITE_EMAILS = (*GETTING_STARTED_EMAILS, "trial_tips", "trial_check_in")
# The emails a product sends on a day it chooses, and only when it has a note for them.
SCHEDULED_EMAILS = ("trial_tips", "trial_check_in")


class Product(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from central.signups.doctype.product_email_note.product_email_note import ProductEmailNote
		from central.signups.doctype.product_plan_note.product_plan_note import ProductPlanNote

		ai_credit_note: DF.SmallText | None
		connector_hosts: DF.SmallText | None
		connector_route: DF.Data | None
		email_notes: DF.Table[ProductEmailNote]
		enabled: DF.Check
		frappe_version: DF.Data
		getting_started_url: DF.Data | None
		hide_plan_specs: DF.Check
		landing_route: DF.Data | None
		logo: DF.AttachImage | None
		one_trial_warning: DF.Check
		plan_notes: DF.Table[ProductPlanNote]
		reply_to: DF.Data | None
		product_key: DF.Data
		setup_messages: DF.SmallText | None
		signup_app: DF.Data
		subtitle: DF.SmallText | None
		title: DF.Data
		trial_days: DF.Int
		trial_deletion_days: DF.Int
		trial_plan: DF.Link | None
		use_own_email_branding: DF.Check
	# end: auto-generated types

	def validate(self) -> None:
		if not PRODUCT_KEY_PATTERN.fullmatch(self.product_key or ""):
			frappe.throw(_("Use lowercase letters, numbers and hyphens for the product key."))

		if not self.is_new() and self.has_value_changed("product_key"):
			frappe.throw(_("The product key cannot change after creation."))

		if not APP_NAME_PATTERN.fullmatch(self.signup_app or ""):
			frappe.throw(_("Use the app's module name for the signup app, such as raven."))

		if not FRAPPE_VERSION_PATTERN.fullmatch(self.frappe_version or ""):
			frappe.throw(
				_(
					"Use a Frappe branch for the Frappe version, such as develop, version-16 or version-16-hotfix."
				)
			)

		if self.landing_route and not LANDING_ROUTE_PATTERN.fullmatch(self.landing_route):
			frappe.throw(_("Use a path on the site for the landing route, such as /raven."))

		if self.connector_route and not CONNECTOR_ROUTE_PATTERN.fullmatch(self.connector_route):
			frappe.throw(_("Use a path on the site for the connector route."))

		self.validate_connector_hosts()
		self.validate_emails()

		if self.trial_plan and not frappe.db.get_value("Plan", self.trial_plan, "available_on_trial"):
			frappe.throw(_("Choose a trial plan that is marked Available on Trial."))

		plans = [row.plan for row in self.plan_notes]
		if len(plans) != len(set(plans)):
			frappe.throw(_("Add at most one note for each plan."))

	def validate_connector_hosts(self) -> None:
		"""One bare host per line, in lower case, so the check at sign in is an exact match."""
		hosts = (self.connector_hosts or "").lower().split()
		for host in hosts:
			if not HOST_PATTERN.fullmatch(host):
				frappe.throw(_("Use one host per line for connector hosts, such as mcp.example.com."))

		self.connector_hosts = "\n".join(hosts) or None

	def validate_emails(self) -> None:
		"""An email client loads the logo without a session, so it must be a public file. An HTML
		note is sanitized here, so the saved HTML and the preview are what the customer gets."""
		if self.use_own_email_branding and not (self.logo or "").startswith("/files/"):
			frappe.throw(_("Upload a public logo to use the product's branding in emails."))

		if self.getting_started_url and not self.getting_started_url.startswith("https://"):
			frappe.throw(_("Use an https:// address for the getting started page."))

		events = [row.event_type for row in self.email_notes]
		if len(events) != len(set(events)):
			frappe.throw(_("Add at most one note for each email."))

		for row in self.email_notes:
			self.validate_email_note(row)

	def validate_email_note(self, row) -> None:
		"""Keep only the field of the note's format. The form asks for it, but the server must too."""
		if row.note_format == "HTML":
			row.note = None
			# sanitize_html keeps a document frame and form controls, which a note must not hold.
			frame_and_form = [
				"html",
				"head",
				"meta",
				"link",
				"body",
				"form",
				"input",
				"button",
				"select",
				"textarea",
			]
			row.note_html = sanitize_html(
				row.note_html or "", always_sanitize=True, disallowed_tags=frame_and_form
			)
		else:
			row.note_html = None

		if not (row.note_html or row.note or "").strip():
			frappe.throw(_("Write the note for the {0} email.").format(row.event_type))

		if row.event_type not in SCHEDULED_EMAILS:
			row.send_on_day = 0
		elif cint(row.send_on_day) < 1:
			frappe.throw(_("Set the day to send the {0} email.").format(row.event_type))

	def get_email_brand(self) -> dict | None:
		"""The logo and title for an email header, or None to keep Frappe Cloud's. Both are
		escaped, because a Product Operator writes them and Jinja does not escape."""
		if not self.use_own_email_branding:
			return None

		from central.sso import central_url

		# get_url() gives http:// in background jobs, which email clients can't load
		return {"title": escape_html(self.title), "logo_url": escape_html(f"{central_url()}{self.logo}")}

	def get_email_extras(self, event_type: str) -> dict:
		"""What an email about a site of this product adds: the branding, the note as escaped
		paragraphs or as its sanitized HTML, and the getting started link on a welcome email."""
		row = next((row for row in self.email_notes if row.event_type == event_type), None)
		note = (row.note if row else None) or ""
		url = self.getting_started_url if event_type in GETTING_STARTED_EMAILS else None

		return {
			"brand": self.get_email_brand(),
			"notes": [escape_html(part.strip()) for part in note.split("\n\n") if part.strip()],
			"note_html": row.note_html if row else None,
			"getting_started_url": escape_html(url) if url else None,
		}

	def get_email_day(self, event_type: str) -> int | None:
		"""The trial day of a scheduled email, or None when the product has no note for it."""
		row = next((row for row in self.email_notes if row.event_type == event_type), None)
		return row.send_on_day if row and event_type in SCHEDULED_EMAILS else None

	def is_connector_return(self, url: str) -> bool:
		"""A connector sign in returns only over https, to a host this product lists. A fragment
		is refused, since the site is added to the query and must not land after it."""
		parts = urlsplit(url)
		hosts = (self.connector_hosts or "").split()
		return (
			bool(self.connector_route)
			and parts.scheme == "https"
			and not parts.fragment
			and parts.netloc.lower() in hosts
		)

	def get_plan_notes(self) -> dict[str, str]:
		"""The note for each plan, by plan name."""
		return {row.plan: row.note for row in self.plan_notes}

	@frappe.whitelist(methods=["POST"])
	def preview_email(self, event_type: str) -> EmailPreview:
		"""Operator action: the email as a customer sees it, with sample values and the form's
		unsaved changes. Needs write access to the product. It renders a copy, because Frappe
		sends this document back to the form, and validation would rewrite the unsaved notes."""
		self.check_permission("write")
		product = frappe.get_doc(self.as_dict())
		product.validate_emails()
		if event_type == "signup_code":
			subject, html = product.render_code_email()
		else:
			subject, html = product.render_lifecycle_email(event_type)

		return EmailPreview(subject=subject, html=inline_style_in_html(html))

	def render_code_email(self) -> tuple[str, str]:
		from central.users import get_code_email

		subject_for, heading, brand = get_code_email(self, is_new_user=True)
		# nosemgrep: frappe-ssti -- a fixed template that ships with the app, filled only with values.
		html = frappe.render_template(
			"templates/emails/verification_code.html",
			{"code": "123456", "heading": heading, "brand": brand, "expires_minutes": 10},
		)
		return subject_for("123456"), html

	def render_lifecycle_email(self, event_type: str) -> tuple[str, str]:
		from central.notification.engine import get_event_type, render_notification_email

		event = get_event_type(event_type) if event_type in PRODUCT_EMAILS else None
		if not event:
			frappe.throw(_("Choose one of the product's emails to preview."))

		context = self.get_preview_context()
		extras = self.get_email_extras(event_type)
		if event_type in SITE_EMAILS:
			extras["site_url"] = f"https://{context['context']['address']}{self.landing_route or ''}"

		return render_notification_email(event, context, extras)

	@frappe.whitelist(methods=["POST"])
	def send_test_email(self, event_type: str) -> str:
		"""Operator action: send the previewed email to the operator's own address, and return that address."""
		email = self.preview_email(event_type)
		recipient = get_email_address()
		frappe.sendmail(
			recipients=[recipient],
			subject=_("[Test] {0}").format(email.subject),
			message=email.html,
			reply_to=self.reply_to,
			now=True,
		)
		return recipient

	def get_preview_context(self) -> dict:
		from central.signups.trial import NOTICE_DATE_FORMAT

		address = (
			f"acme.{frappe.db.get_value('Region', {'status': 'Active'}, 'proxy_domain') or 'example.com'}"
		)
		return {
			"team": "",
			"team_name": _("Acme"),
			"reference_title": address,
			"message": "",
			"server": "acme",
			"context": {
				"product": self.title,
				"address": address,
				"ends_on": formatdate(add_days(nowdate(), 3), NOTICE_DATE_FORMAT),
				"deletes_on": formatdate(add_days(nowdate(), 17), NOTICE_DATE_FORMAT),
				"days_left": 3,
			},
		}

	@frappe.whitelist(methods=["POST"])
	def preview_images(self, region: str, offset: int = 0) -> ImagePage:
		"""1. Require a System Manager or a Staff Viewer, because the preview reads the region as
		the system tenant. A Product Operator may not."""
		from central.iam import OPERATOR_BYPASS_ROLE, STAFF_VIEWER_ROLE
		from central.integrations.images import preview_images
		from central.site_provisioning import product_image_tags, signup_offering

		frappe.only_for([OPERATOR_BYPASS_ROLE, STAFF_VIEWER_ROLE])

		return ImagePage(
			**preview_images(signup_offering(), region, offset, extra_tags=product_image_tags(self))
		)


def get_email_product(product_key: str | None) -> Product | None:
	"""The product whose branding and notes an email uses, or None for Frappe Cloud's own."""
	if not product_key or not frappe.db.exists("Product", product_key):
		return None

	return frappe.get_cached_doc("Product", product_key)


def get_server_product(server: str) -> Product | None:
	"""The product of the sites on a server, or None when they have none or more than one."""
	products = frappe.get_all(
		"Site", filters={"server": server, "product": ["is", "set"]}, pluck="product", distinct=True
	)
	if len(products) != 1:
		return None

	return frappe.get_cached_doc("Product", products[0])


def get_signup_product(product_key: str) -> Product:
	"""The enabled product a signup names, or a refusal the customer can read."""
	if not frappe.db.exists("Product", {"name": product_key, "enabled": 1}):
		frappe.throw(_("This product is not available for signup."))

	return frappe.get_cached_doc("Product", product_key)
