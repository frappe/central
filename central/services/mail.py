from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

import frappe
from frappe import _
from frappe.utils import cint

from central.errors import MailroomError, MailroomUnavailable
from central.integrations.mailroom import MailroomControlClient, MailroomTenantClient
from central.services.doctype.team_mail_tenant.team_mail_tenant import LIVE_STATUSES

if TYPE_CHECKING:
	from central.services.doctype.team_mail_tenant.team_mail_tenant import TeamMailTenant

MAIL_REGIONS_CACHE_KEY = "central:mail_regions"
MAIL_REGIONS_TTL_SECONDS = 600
TENANT_FIELDS = (
	"name",
	"mail_region",
	"mail_region_title",
	"status",
	"mail_hostname",
	"jmap_url",
	"creation",
)
# Mailroom writes these sentences for the admin who made the change: each names the object and
# says what to do next. Every other failure is Mailroom's or Central's to fix.
CUSTOMER_REFUSALS = {
	"ValidationError": frappe.ValidationError,
	"InvalidInputError": frappe.ValidationError,
	"DomainNotVerifiedError": frappe.ValidationError,
	"ClusterRejectedError": frappe.ValidationError,
	"DuplicateEntryError": frappe.DuplicateEntryError,
	"DoesNotExistError": frappe.DoesNotExistError,
}


@contextmanager
def customer_errors() -> Iterator[None]:
	"""Turn a Mailroom failure into what a customer reads: Mailroom's own sentence for a
	refusal of the request, and one sentence for everything else, which is logged."""
	try:
		yield
	except MailroomError as error:
		# The client's own message names Mailroom's method, which is for operators.
		frappe.clear_last_message()
		refusal = CUSTOMER_REFUSALS.get(error.type)
		if refusal and error.detail and not isinstance(error, MailroomUnavailable):
			frappe.throw(error.detail, refusal)

		frappe.log_error(title="Mailroom request failed", message=str(error))
		frappe.throw(_("Mail is not available right now. Try again in a few minutes."), MailroomUnavailable)


def get_mail_regions() -> list[dict]:
	"""The mail regions where a team can turn mail on, each with its `code` and `title`. They
	are Mailroom's own regions, the ones with an active cluster, and not Central's regions. Kept
	for 10 minutes. None while Mail Settings is empty."""
	if not frappe.get_cached_doc("Mail Settings").is_configured:
		return []

	regions = frappe.cache.get_value(MAIL_REGIONS_CACHE_KEY)
	if regions is None:
		listed = MailroomControlClient.from_settings().list_mail_regions()
		regions = [{"code": region["code"], "title": region["title"]} for region in listed]
		frappe.cache.set_value(MAIL_REGIONS_CACHE_KEY, regions, expires_in_sec=MAIL_REGIONS_TTL_SECONDS)

	return regions


def get_mail_region(code: str) -> dict:
	"""One mail region that Mailroom serves now. Mailroom puts a tenant of a region it does not
	serve on its default cluster without saying so, so Central refuses first."""
	region = next((region for region in get_mail_regions() if region["code"] == code), None)
	if not region:
		frappe.throw(_("Mail is not available in region {0}.").format(code))

	return region


def get_tenants(team: str) -> list[dict]:
	"""The team's live Mail Tenants, oldest first, without their secrets."""
	# Team Mail Tenant is operator-only because it holds a secret; this read leaves the secret out.
	return frappe.get_all(
		"Team Mail Tenant",
		filters={"team": team, "status": ("in", LIVE_STATUSES)},
		fields=list(TENANT_FIELDS),
		order_by="creation asc",
	)


def get_tenant(team: str, name: str | None, for_update: bool = False) -> TeamMailTenant:
	"""One of this team's live Mail Tenants. Another team's tenant is not found."""
	filters = {"name": name, "team": team, "status": ("in", LIVE_STATUSES)}
	if not name or not frappe.db.exists("Team Mail Tenant", filters):
		frappe.throw(
			_("Mail is not on for this team in that region. Return to Mail and refresh the page."),
			frappe.DoesNotExistError,
		)

	return frappe.get_doc("Team Mail Tenant", name, for_update=for_update)


def get_client(team: str, name: str | None) -> MailroomTenantClient:
	"""The Mailroom client for one of this team's tenants, once Mailroom holds the tenant."""
	tenant = get_tenant(team, name)
	if tenant.status == "Suspended":
		frappe.throw(_("Mail is suspended in this region. Contact support to use it again."))
	if tenant.status != "Active":
		frappe.throw(_("Mail is not ready in this region yet. Finish its setup on the Mail page."))

	return MailroomTenantClient.from_tenant(tenant)


def validate_send_limit(team: str, name: str, limit: int | None) -> None:
	"""Refuse a daily send limit above the ceiling of the team's tenant. A limit at or below
	the ceiling passes, so a team can always lower a limit."""
	if limit is None:
		return

	ceiling = get_tenant(team, name).send_limit_ceiling
	if ceiling and cint(limit) > ceiling:
		frappe.throw(
			_("The highest daily send limit for your team is {0}. Contact support to raise it.").format(
				f"{ceiling:,}"
			)
		)


def get_allowed_send_limits(team: str, name: str, send_limits: list[int]) -> list[int]:
	"""The daily send limits of Mailroom that the team can select: those up to its ceiling."""
	ceiling = get_tenant(team, name).send_limit_ceiling

	return [limit for limit in send_limits if not ceiling or limit <= ceiling]


def enable(team: str, mail_region: str) -> str:
	"""Turn mail on for a team in a mail region. Safe to repeat: a setup that did not finish is
	tried again, and Mailroom answers with the same tenant."""
	# Two enables at once would both pass the check below; the team row serialises them.
	frappe.db.get_value("Team", team, "name", for_update=True)
	filters = {"team": team, "mail_region": mail_region, "status": ("in", LIVE_STATUSES)}
	name = frappe.db.get_value("Team Mail Tenant", filters)
	if not name:
		tenant = frappe.get_doc({"doctype": "Team Mail Tenant", "team": team, "mail_region": mail_region})
		# The route checked mail:manage; Team Mail Tenant is operator-only because it holds a secret.
		name = tenant.insert(ignore_permissions=True).name
		# Committed first, so an answer lost on the way back leaves a Pending record to retry.
		frappe.db.commit()  # nosemgrep

	# The row lock keeps two retries apart: each would be given a secret that ends the other's.
	tenant = frappe.get_doc("Team Mail Tenant", name, for_update=True)
	tenant.flags.ignore_permissions = True
	tenant.provision()

	return name


def disable(team: str, name: str) -> None:
	"""Turn mail off for a team in a region. Mailroom closes the tenant for good. Refused while
	the tenant holds a domain, so no mailbox is deleted by a slip."""
	tenant = get_tenant(team, name, for_update=True)
	if tenant.status == "Suspended":
		frappe.throw(_("Mail is suspended in this region. Contact support to turn it off."))
	if tenant.status == "Active" and get_domain_count(tenant):
		frappe.throw(_("Delete the domains in this region first. Then turn mail off."))

	# The route checked mail:manage; Team Mail Tenant is operator-only because it holds a secret.
	tenant.flags.ignore_permissions = True
	tenant.archive()


def get_domain_count(tenant: TeamMailTenant) -> int:
	return MailroomTenantClient.from_tenant(tenant).get_profile()["usage"]["domains"]


def set_team_suspended(team: str, suspended: bool) -> None:
	"""Suspend or resume every Mail Tenant of a team at Mailroom. A Pending tenant has nothing there."""
	status = "Active" if suspended else "Suspended"
	for name in frappe.get_all("Team Mail Tenant", {"team": team, "status": status}, pluck="name"):
		tenant = frappe.get_doc("Team Mail Tenant", name)
		if suspended:
			tenant.suspend()
		else:
			tenant.resume()


def count_live_tenants(team: str) -> int:
	return frappe.db.count("Team Mail Tenant", {"team": team, "status": ("in", LIVE_STATUSES)})
