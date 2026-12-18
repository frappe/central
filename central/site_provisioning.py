from __future__ import annotations

import re
import time
import unicodedata

import frappe
from frappe import _

from central.billing.catalog.server_plans import get_server_plans
from central.billing.catalog.trials import trial_plan_names
from central.iam import can, get_user_team_names, resolve_team
from central.identity.doctype.team.team import Team
from central.infrastructure.doctype.blocked_domain.blocked_domain import BlockedDomain, normalize_domain
from central.integrations.images import list_images
from central.resource_actions import submit_request
from central.server_models import DNS_LABEL, SiteCreation
from central.signups.doctype.product.product import Product, get_signup_product

SIGNUP_FLOW = "Signup"
# A trial is a site the image already carries, on the Frappe version a signup runs. A
# product names its own version. The region tags what an image holds, and it matches a tag
# exactly, so an image that carries no tag is never taken for a yes.
SIGNUP_IMAGE_TAGS = {"has_site": "1", "frappe_version": "version-16-hotfix"}
# Cargo tags an image with the signup app installed on its site. A product trial asks for
# its app. A plain trial starts on the bare site, and the region cannot filter on a missing
# tag, so Central drops tagged images itself.
SIGNUP_APP_TAG = "app"
# Free mail providers, by the first label of the email domain, so yahoo.co.in matches too.
# A signup from one of these gets a name from the first name, not from the mail provider.
FREE_MAIL_PROVIDERS = frozenset(
	{
		"aol",
		"gmail",
		"gmx",
		"googlemail",
		"hotmail",
		"icloud",
		"live",
		"mail",
		"me",
		"msn",
		"outlook",
		"proton",
		"protonmail",
		"rediffmail",
		"yahoo",
		"yandex",
		"ymail",
		"zohomail",
	}
)
# Labels that sit between a company and a country code, as in acme.co.in or college.ac.in.
SECOND_LEVEL_SUFFIXES = frozenset({"ac", "co", "com", "edu", "gov", "net", "org"})
# The suggested name, then this many numbered variants of it, before the field is left empty.
SUGGESTION_VARIANTS = 2


def create_trial_site(team: str | None, subdomain: str, request_key: str, product: str) -> dict:
	"""Start the machine for a product's new trial site, under the name the customer chose. It takes
	the same creation path as a bought server, so a trial gets the same record, retry and errors."""

	team = resolve_team(frappe.session.user, team)
	signup_product = get_signup_product(product)
	subdomain = validated_subdomain(subdomain)
	configuration = trial_configuration(team, signup_product)
	site = SiteCreation(product=product)

	return submit_request(
		team=team,
		request_key=request_key,
		title=subdomain,
		resource_type="Site",
		subdomain=subdomain,
		site=site,
		**configuration,
	)


def create_trial_team(
	user: str, attribution: dict | None = None, team: str | None = None, country: str | None = None
) -> str:
	"""The team the trial funnel starts the site in.

	1. `team`, the console's current team, when the user can create servers there.
	2. Else the first other team where the user can.
	3. Else a new team owned by the user. The funnel cannot ask for a name, so it is named
	   after the user, and it skips the console's onboarding. `country` seeds its billing."""
	if team and can(user, team, "server:create"):
		return team
	for name in get_user_team_names(user):
		if can(user, name, "server:create"):
			return name

	full_name = frappe.db.get_value("User", user, "full_name") or user
	team_name = _("{0}'s Team").format(full_name)

	team = Team.create_for_current_user(team_name, first_touch(**(attribution or {})), country)
	# The product's app onboards a trial team, so the console's steps start skipped.
	team.skip_onboarding()
	return team.name


def first_touch(
	utm_source: str | None = None,
	utm_medium: str | None = None,
	utm_campaign: str | None = None,
	referrer: str | None = None,
	product: str | None = None,
	agreed_to_partner_consent: bool = False,
) -> dict:
	"""How the signup first found us, trimmed to fit the team. It only labels the team,
	so a bad value is dropped instead of refusing the signup."""
	return {
		"utm_source": _clip(utm_source, 140),
		"utm_medium": _clip(utm_medium, 140),
		"utm_campaign": _clip(utm_campaign, 140),
		"referrer": _clip(referrer, 1000),
		"landing_product": product if product and frappe.db.exists("Product", product) else None,
		"agreed_to_partner_consent": int(bool(agreed_to_partner_consent)),
	}


def _clip(value: str | None, length: int) -> str | None:
	return (value.strip()[:length] or None) if isinstance(value, str) else None


def validated_subdomain(subdomain: str) -> str:
	"""The customer's name, or a refusal saying why it cannot be theirs."""
	availability = subdomain_availability(subdomain)
	if not availability["available"]:
		frappe.throw(availability["reason"])

	return availability["subdomain"]


def subdomain_availability(subdomain: str) -> dict:
	"""Whether a name is free. It is checked in every trial zone, because the region a trial
	lands in is chosen only when it is created."""
	subdomain = normalize_domain(subdomain)
	answer = {"subdomain": subdomain}

	if not DNS_LABEL.fullmatch(subdomain):
		reason = _("Use lowercase letters, numbers and hyphens, starting and ending with one.")
	elif not any(character.isalpha() for character in subdomain):
		reason = _("Include at least one letter.")
	elif any(
		BlockedDomain.is_blocked(f"{subdomain}.{frappe.get_cached_value('Region', region, 'proxy_domain')}")
		for region in trial_regions()
	):
		reason = _("That name is reserved. Please choose another.")
	elif is_subdomain_taken(subdomain):
		reason = _("That name is taken. Please choose another.")
	else:
		return {**answer, "available": True, "reason": None}

	return {**answer, "available": False, "reason": reason}


def is_subdomain_taken(subdomain: str) -> bool:
	"""Taken as the chosen name of a site on a live server, which exists before the rename
	routes it, or as a route in any trial zone. A route holds its name until its removal
	succeeds, even for a terminated server, because registration refuses a name in use."""
	domains = [
		f"{subdomain}.{frappe.get_cached_value('Region', region, 'proxy_domain')}"
		for region in trial_regions()
	]
	site_filters = {"subdomain": subdomain, "server.status": ["!=", "Terminated"]}
	if frappe.get_all("Site", filters=site_filters, limit=1):
		return True

	return bool(domains) and bool(frappe.db.exists("Site Domain", {"name": ["in", domains]}))


def get_suggested_subdomain(user: str) -> str | None:
	"""A free name to prefill for a new site: the company of a work email, else the first name.
	It tries the name and then numbered variants, and returns None when none of them is free."""
	base = get_subdomain_base(user)
	if not base:
		return None
	variants = (f"{base}-{number}" for number in range(2, SUGGESTION_VARIANTS + 2))
	return next(
		(name for name in (base, *variants) if subdomain_availability(name)["available"]),
		None,
	)


def get_subdomain_base(user: str) -> str:
	"""The user's email domain without its suffix, or the first name for a free mail address."""
	email, first_name = frappe.db.get_value("User", user, ["email", "first_name"]) or ("", "")
	company = get_email_company((email or "").rpartition("@")[2])
	return to_subdomain(first_name if company in FREE_MAIL_PROVIDERS else company)


def get_email_company(domain: str) -> str:
	"""The label before the domain suffix: acme for acme.com, acme.co.in and eng.acme.com."""
	labels = domain.lower().split(".")[:-1]
	if len(labels) > 1 and labels[-1] in SECOND_LEVEL_SUFFIXES:
		labels.pop()
	return labels[-1] if labels else ""


def to_subdomain(text: str | None) -> str:
	"""Lowercase letters, digits and single hyphens, short enough to take a numbered variant."""
	ascii_text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
	return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")[:56].strip("-")


def trial_zone(team: str, product: Product | None = None) -> str:
	"""The zone of the region a trial site of this team and product starts in."""
	region = trial_configuration(team, product)["region"]
	return frappe.get_cached_value("Region", region, "proxy_domain")


def trial_regions() -> list[str]:
	"""Regions that can serve a trial site at all.

	A region needs a proxy zone to serve one: a site's address is built from that zone, so
	a region without one can never give a site an address."""
	return frappe.get_all(
		"Region",
		filters={"status": "Active", "proxy_domain": ["is", "set"]},
		pluck="name",
		order_by="name asc",
	)


def trial_configuration(team: str, product: Product | None = None) -> dict:
	"""The region, image and plan a trial site starts on: the first region that offers this team
	a trial plan and has a trial image. The plan must match the shape the image was baked at,
	or the region cold-boots instead of restoring a warm image."""
	offering = signup_offering()
	has_plan = False
	for region in trial_regions():
		plan = get_cheapest_trial_plan(team, region, offering, product)
		if not plan:
			continue

		has_plan = True
		if images := trial_images(team, region, offering, product):
			minimum_age = frappe.get_cached_doc("Central Settings").signup_image_minimum_age_minutes
			cutoff = time.time() - minimum_age * 60
			preferred = (
				[image for image in images if image["created_at"] <= cutoff] if minimum_age else images
			)
			newest = max(preferred or images, key=lambda image: image["created_at"])
			return {"region": region, "offering": offering, "image_id": newest["id"], "plan": plan}

	if not has_plan:
		frappe.throw(_("No region is offering trial sites right now. Please try again shortly."))
	frappe.throw(_("No trial image is available right now. Please try again shortly."))


def trial_images(team: str, region: str, offering: str, product: Product | None) -> list[dict]:
	"""The region's trial images with the product's app installed, or with no app at all."""
	tags = product_image_tags(product) if product else SIGNUP_IMAGE_TAGS
	images = []
	offset = 0
	while True:
		page = list_images(team, region, offering, SIGNUP_FLOW, offset=offset, extra_tags=tags)
		images.extend(page["items"])
		if (offset := page.get("next_offset")) is None:
			break

	return images if product else [image for image in images if SIGNUP_APP_TAG not in image["tags"]]


def product_image_tags(product: Product) -> dict[str, str]:
	"""The tags of a trial image that has the product's app installed on its Frappe version."""
	return {
		**SIGNUP_IMAGE_TAGS,
		"frappe_version": product.frappe_version,
		SIGNUP_APP_TAG: product.signup_app,
	}


def signup_offering() -> str:
	"""The image offering the signup flow builds on.

	An offering marked for signup alone wins over one shared with the server flow, so an
	operator can point signups at a dedicated image without hiding it from the catalog."""
	offerings = frappe.get_all(
		"Image Offering",
		filters={"enabled": 1, "available_in": ["in", [SIGNUP_FLOW, "Both"]]},
		fields=["name", "available_in"],
		order_by="title asc",
	)
	if not offerings:
		frappe.throw(_("No signup image offering is configured."))

	dedicated = [row for row in offerings if row.available_in == SIGNUP_FLOW]

	return (dedicated or offerings)[0].name


def get_cheapest_trial_plan(
	team: str, region: str, offering: str, product: Product | None = None
) -> str | None:
	"""The cheapest marked trial plan the Team's regional catalog has for `offering`, or None.
	A product with a Trial Plan starts only on that plan."""
	trial_plans = trial_plan_names()
	if not trial_plans:
		return None

	if product and product.trial_plan:
		trial_plans &= {product.trial_plan}

	plans = [
		row
		for rows in get_server_plans(team, cluster=region, include_trial_plans=True, offering=offering)[
			"plans"
		].values()
		for row in rows
		if row["plan"] in trial_plans
	]
	return min(plans, key=lambda plan: plan["rate"])["plan"] if plans else None
