# Copyright (c) 2026, frappe and contributors
# For license information, please see license.txt

from typing import TYPE_CHECKING
from urllib.parse import urlencode, urlsplit

import dns.exception
import dns.resolver
import frappe
import httpx
from frappe import _
from frappe.model.document import Document
from frappe.utils import add_days, cint, get_url, getdate, now_datetime, nowdate

from central.infrastructure.doctype.blocked_domain.blocked_domain import (
	BlockedDomain,
	normalize_domain,
	validate_domain_name,
)
from central.infrastructure.doctype.region.atlas_connection import is_auto_routed_label
from central.infrastructure.doctype.region.region import Region
from central.integrations.proxy import ProxyError, get_pre_authorized_zone

if TYPE_CHECKING:
	from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential

MAXIMUM_ATTEMPTS = 5
VERIFICATION_TTL_SECONDS = 24 * 60 * 60
VERIFICATION_RECORD = "_frappe-verification"


class DomainNotVerifiedError(frappe.ValidationError):
	http_status_code = 409


class SiteDomain(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		server: DF.Link
		attempts: DF.Int
		diagnostic: DF.Code | None
		domain: DF.Data
		failure_reason: DF.SmallText | None
		ipv6_address: DF.Data | None
		last_attempt_at: DF.Datetime | None
		region: DF.Link
		route_type: DF.Literal["Site", "Domain"]
		site: DF.Link | None
		status: DF.Literal["Pending", "Active", "Failed"]
		team: DF.Link
	# end: auto-generated types

	@property
	def site_label(self) -> str:
		"""The site key in the proxy: the first label of the domain."""
		return self.domain.split(".", 1)[0]

	@property
	def has_auto_routed_name(self) -> bool:
		"""True when the region answers this hostname from its label, so the proxy holds no key."""
		return self.route_type == "Site" and is_auto_routed_label(self.site_label)

	@property
	def is_auto_routed(self) -> bool:
		"""True when the region routes this hostname to this server from the label alone."""
		return self.has_auto_routed_name and self.domain in self.get_auto_routed_hosts()

	def before_naming(self) -> None:
		self.domain = normalize_domain(self.domain)

	def validate(self) -> None:
		self.domain = normalize_domain(self.domain)
		if (
			self.has_value_changed("domain")
			or self.has_value_changed("server")
			or self.has_value_changed("team")
		):
			BlockedDomain.validate_assignment(self.domain)
		self.route_type = self.get_route_type()
		self.validate_targets()
		self.validate_auto_routed_host()
		if self.has_auto_routed_name:
			frappe.throw(_("The region routes {0} already. It needs no route record.").format(self.domain))
		self.validate_chosen_subdomain()

	def after_insert(self) -> None:
		frappe.enqueue_doc(self.doctype, self.name, "apply", enqueue_after_commit=True)

	def before_rename(self, old_name: str, new_name: str, merge: bool = False) -> None:
		BlockedDomain.validate_assignment(new_name)

	def on_trash(self) -> None:
		if self.has_auto_routed_name:
			return

		client = Region.get_proxy_client(self.region)
		try:
			if self.route_type == "Site":
				client.delete_site(self.site_label)
			else:
				client.delete_domain(self.domain)
		except (ProxyError, httpx.HTTPError) as exception:
			frappe.throw(
				_("Could not remove {0} from the proxy: {1}").format(self.domain, str(exception)), ProxyError
			)

	def get_route_type(self) -> str:
		"""Site for one label below the regional zone, Domain for anything outside it."""
		# Pilot calls this before validate, so it is the first check a customer's name meets.
		validate_domain_name(self.domain)
		zone = Region.get_zone(self.region)
		if self.domain == zone:
			frappe.throw(_("The regional zone {0} itself cannot be routed.").format(zone))
		if not self.domain.endswith(f".{zone}"):
			return "Domain"

		label = self.domain.removesuffix(f".{zone}")
		if "." in label:
			frappe.throw(_("A site must be one label below {0}.").format(zone))
		return "Site"

	def validate_targets(self) -> None:
		"""The server and site must belong to this team, and the server to this region."""
		server = frappe.db.get_value("Virtual Machine", self.server, ["team", "region"], as_dict=True)
		if not server or server.team != self.team:
			frappe.throw(_("Server {0} does not belong to team {1}.").format(self.server, self.team))
		if server.region != self.region:
			frappe.throw(_("Server {0} is not in region {1}.").format(self.server, self.region))
		if self.site and frappe.db.get_value("Site", self.site, "team") != self.team:
			frappe.throw(_("Site {0} does not belong to team {1}.").format(self.site, self.team))

	def get_auto_routed_hosts(self) -> set[str]:
		"""The hostnames the region routes to this server with no map entry of their own.

		The proxy reads the mesh address out of the base-36 token in the label, so both names
		follow from the server itself."""
		instance = frappe.get_cached_doc("Region", self.region)
		address = frappe.db.get_value("Virtual Machine", self.server, "ipv6_address")
		hosts = (instance.get_vm_admin_host(address), instance.get_vm_site_host(address))

		return {host for host in hosts if host}

	def validate_auto_routed_host(self) -> None:
		"""Refuse a label of the routed shape that names a different server. The proxy answers
		it from the label, so no record here could ever bring it to this server."""
		if self.has_auto_routed_name and not self.is_auto_routed:
			frappe.throw(_("The region routes {0} to another server.").format(self.domain))

	def validate_chosen_subdomain(self) -> None:
		"""Refuse a site label that a Site on another live server has chosen. The Site holds the
		name before its rename routes it."""
		if self.route_type != "Site":
			return

		filters = {
			"subdomain": self.site_label,
			"server": ["!=", self.server],
			"server.status": ["!=", "Terminated"],
		}
		if frappe.get_all("Site", filters=filters, limit=1):
			self.throw_registered()

	def validate_available(self) -> None:
		"""Refuse a name another server holds, or a new name that is reserved. A Pilot reaches it
		through `get_dns_records` before it creates a site, so the user sees why at once."""
		self.validate_auto_routed_host()
		if self.is_auto_routed:
			return

		server = frappe.db.get_value("Site Domain", self.domain, "server")
		if server and server != self.server:
			self.throw_registered()
		if not server:
			BlockedDomain.validate_assignment(self.domain)
			self.validate_chosen_subdomain()

	def throw_registered(self) -> None:
		frappe.throw(
			_("The domain {0} is already registered. Choose another name.").format(self.domain),
			frappe.DuplicateEntryError,
		)

	def apply(self) -> None:
		"""Send this route to the regional proxy and record the outcome. Safe to repeat.
		A terminated server's route is removed instead, unless its name is held."""
		address, status = frappe.db.get_value("Virtual Machine", self.server, ["ipv6_address", "status"])
		is_held = self.is_held()
		if status == "Terminated" and not is_held:
			self.remove()
			return

		values = {"attempts": self.attempts + 1, "last_attempt_at": now_datetime()}
		try:
			if not address and not is_held:
				raise ProxyError(_("Server {0} has no IPv6 address yet.").format(self.server))
			client = Region.get_proxy_client(self.region)
			if self.route_type == "Site":
				client.set_site(
					self.site_label,
					self.get_page_url("deleted", self.domain) if is_held else self.get_site_address(address),
				)
			elif self.is_site_closed():
				# The proxy passes a custom domain's TLS through to the server, so it cannot redirect it.
				client.delete_domain(self.domain)
			else:
				client.set_domain(self.domain, address)
		# ProxyError and missing regional config are both ValidationErrors.
		except (frappe.ValidationError, httpx.HTTPError):
			values.update(
				self.failure_values(
					_("Could not update this route. It will retry automatically."),
					"Site route update failed",
				)
			)
		else:
			values.update(
				status="Active",
				failure_reason=None,
				diagnostic=None,
				attempts=0,
				ipv6_address=address,
			)

		self.db_set(values)

	def get_site_address(self, server_address: str) -> str:
		"""The address the proxy routes this site label to. A closed trial's site redirects to Central's
		page, so no request reaches its server and the sleeping server stays asleep."""
		if self.is_site_closed():
			return self.get_page_url("closed", self.domain)
		return server_address

	def is_site_closed(self) -> bool:
		return bool(self.site and frappe.db.get_value("Site", self.site, "trial_site_closed"))

	@staticmethod
	def get_page_url(state: str, domain: str) -> str:
		"""Central's page for a closed or deleted trial site. The proxy redirects every request of the
		site label to this URL."""
		return get_url("/site-unavailable?" + urlencode({"state": state, "site": domain}))

	def is_held(self) -> bool:
		"""Whether this site label keeps its name, and redirects to Central's deleted page, after its
		server is terminated. It does for a few days after Central deleted the trial on schedule, and
		only while the trial's backup is kept. Then the proxy forgets the label, so its map stays small."""
		if self.route_type != "Site" or not self.site:
			return False

		backup_deletes_on, trial_deletes_on = frappe.db.get_value(
			"Site", self.site, ["trial_backup_deletes_on", "trial_deletes_on"]
		)
		if not (backup_deletes_on and trial_deletes_on):
			return False

		days = cint(frappe.db.get_single_value("Central Settings", "trial_deleted_page_days")) or 7
		held_until = min(getdate(backup_deletes_on), getdate(add_days(trial_deletes_on, days)))
		return held_until > getdate(nowdate())

	@staticmethod
	def apply_site_routes(site: str) -> None:
		"""Send every route of `site` again, after its trial closed or opened it. Raises when the proxy
		refuses one, so the caller rolls back and its daily job tries again."""
		for name in frappe.get_all("Site Domain", filters={"site": site}, pluck="name"):
			route = frappe.get_doc("Site Domain", name)
			route.apply()
			if route.status != "Active":
				frappe.throw(route.failure_reason, ProxyError)
		SiteDomain.apply_site_host_route(site)

	@staticmethod
	def apply_site_host_route(site: str) -> None:
		"""Redirect the Site's own `site-*` host to Central's closed page while its trial is closed, and
		remove the redirect otherwise. The proxy reads this route before it routes the host from its label."""
		site = frappe.get_doc("Site", site)
		region, status = frappe.db.get_value("Virtual Machine", site.server, ["region", "status"])
		client = Region.get_proxy_client(region)
		label = site.name.split(".", 1)[0]
		if site.trial_site_closed and status != "Terminated":
			client.set_site(label, SiteDomain.get_page_url("closed", urlsplit(site.primary_url).hostname))
		else:
			client.delete_site(label)

	def remove(self) -> None:
		"""Delete this route and its proxy entry. A proxy failure stays on the record, and
		`retry_failed` tries again."""
		try:
			# The server is gone, so the system removes its routes; no user acts here.
			frappe.delete_doc("Site Domain", self.name, ignore_permissions=True)
		# ProxyError and missing regional config are both ValidationErrors.
		except frappe.ValidationError:
			self.db_set(
				{
					**self.failure_values(
						_("Could not remove this route. It will retry automatically."),
						"Site route removal failed",
					),
					"attempts": self.attempts + 1,
					"last_attempt_at": now_datetime(),
				}
			)

	def failure_values(self, reason: str, title: str) -> dict:
		"""Build a safe failure and the operator traceback for this route."""
		diagnostic = frappe.get_traceback(with_context=False)
		self.log_error(title=title, message=diagnostic)

		return {
			"status": "Failed",
			"failure_reason": reason,
			"diagnostic": f"{title}\n\n{diagnostic}",
		}

	@staticmethod
	def new_for_pilot(credential: PilotCredential, domain: str) -> "SiteDomain":
		"""An unsaved route to the Pilot's own server. The server never comes from the request.

		A Pilot only knows its machine, so the site comes from the machine: one machine runs
		one site, which is what lets the console show a domain against the site it reaches."""
		if not credential.server:
			frappe.throw(_("This Pilot has no server yet."))

		route = frappe.get_doc(
			{
				"doctype": "Site Domain",
				"domain": normalize_domain(domain),
				"team": credential.team,
				"server": credential.server,
				"site": frappe.db.get_value("Site", {"server": credential.server}, "name"),
				"region": frappe.db.get_value("Virtual Machine", credential.server, "region"),
			}
		)
		route.route_type = route.get_route_type()

		return route

	@staticmethod
	def get_dns_records(credential: PilotCredential, domain: str) -> dict:
		"""DNS records a customer sets before the Pilot registers a custom domain. A site needs none."""
		route = SiteDomain.new_for_pilot(credential, domain)
		route.validate_available()
		if route.route_type == "Site":
			return {}

		key = route.get_verification_key(credential)
		token = frappe.cache.get_value(key)
		if not token:
			token = frappe.generate_hash(length=32)
			frappe.cache.set_value(key, token, expires_in_sec=VERIFICATION_TTL_SECONDS)

		return {
			"cname": [
				{"type": "CNAME", "host": route.domain, "value": route.get_proxy_host()},
				{"type": "TXT", "host": f"{VERIFICATION_RECORD}.{route.domain}", "value": token},
			]
		}

	@staticmethod
	def register(credential: PilotCredential, domain: str) -> None:
		"""Route a domain to the Pilot's server once it is verified. Returns only when the route is live.

		A hostname the region routes from its own label is live already and takes no record."""
		route = SiteDomain.new_for_pilot(credential, domain)
		route.validate_available()
		if route.is_auto_routed:
			return

		if frappe.db.exists("Site Domain", route.domain):
			route = frappe.get_doc("Site Domain", route.domain)
		else:
			if route.route_type == "Domain":
				route.verify_ownership(credential)
			# The Pilot credential already proves the server; the request runs as Guest.
			route.insert(ignore_permissions=True)

		route.apply()
		if route.status != "Active":
			frappe.throw(route.failure_reason, ProxyError)

		frappe.cache.delete_value(route.get_verification_key(credential))

	@staticmethod
	def deregister(credential: PilotCredential, domain: str) -> None:
		"""Remove the route of the Pilot's server. A missing route is already removed."""
		name = normalize_domain(domain)
		server = frappe.db.get_value("Site Domain", name, "server")
		if not server:
			return
		if server != credential.server:
			frappe.throw(_("{0} belongs to another server.").format(name), frappe.PermissionError)

		# The Pilot credential already proves the server; the request runs as Guest.
		frappe.delete_doc("Site Domain", name, ignore_permissions=True)

	def get_verification_key(self, credential: PilotCredential) -> str:
		return f"site-domain||{self.domain}||{credential.pilot_credential_id}||verification-token"

	def get_proxy_host(self) -> str:
		return f"proxy.{Region.get_zone(self.region)}"

	def verify_ownership(self, credential: PilotCredential) -> None:
		"""Refuse a custom domain until its TXT record proves control and it reaches the region's proxy."""
		token = frappe.cache.get_value(self.get_verification_key(credential))
		if not token:
			frappe.throw(
				_("Generate the DNS records for {0} first.").format(self.domain), DomainNotVerifiedError
			)

		if token not in _resolve_txt(f"{VERIFICATION_RECORD}.{self.domain}"):
			frappe.throw(
				_("The TXT record for {0} is not set yet.").format(self.domain), DomainNotVerifiedError
			)

		# The proxy answers with its zone, so a flattened apex or a CDN in front passes too.
		if get_pre_authorized_zone(self.domain) != Region.get_zone(self.region):
			frappe.throw(
				_("{0} does not point to {1} yet.").format(self.domain, self.get_proxy_host()),
				DomainNotVerifiedError,
			)

	@frappe.whitelist(methods=["POST"])
	def retry(self) -> None:
		"""Operator action: reset the attempt count and send the route again."""
		self.check_permission("write")
		self.db_set("attempts", 0)
		self.apply()


def retry_failed() -> None:
	"""Scheduler: send every route that is not Active yet, until it reaches the attempt limit."""
	names = frappe.get_all(
		"Site Domain",
		filters={"status": ["in", ["Pending", "Failed"]], "attempts": ["<", MAXIMUM_ATTEMPTS]},
		pluck="name",
	)
	for name in names:
		frappe.get_doc("Site Domain", name).apply()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep each outcome if a later route crashes the job


def remove_server_routes(server: str) -> None:
	"""Background job: remove every route of a terminated server. A held site label stays, with the
	proxy's deleted page."""
	for name in frappe.get_all("Site Domain", filters={"server": server}, pluck="name"):
		frappe.get_doc("Site Domain", name).apply()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep each outcome if a later route crashes the job
	for site in frappe.get_all("Site", filters={"server": server, "trial_site_closed": 1}, pluck="name"):
		SiteDomain.apply_site_host_route(site)


def release_held_routes() -> None:
	"""Daily: remove the site labels of deleted trials that are no longer held, so their names are
	free again. `apply` keeps a label that is still held."""
	site = frappe.qb.DocType("Site")
	route = frappe.qb.DocType("Site Domain")
	names = (
		frappe.qb.from_(route)
		.join(site)
		.on(site.name == route.site)
		.select(route.name)
		.where((route.route_type == "Site") & (site.trial_state == "Deleted"))
	).run(pluck=True)
	for name in names:
		frappe.get_doc("Site Domain", name).apply()
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- keep each outcome if a later route crashes the job


def _resolve_txt(name: str) -> list[str]:
	"""The TXT values of one name. Empty when the name has none."""
	try:
		answer = dns.resolver.resolve(name, "TXT")
	except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
		return []
	except dns.exception.DNSException as exception:
		frappe.throw(_("Could not look up {0}: {1}").format(name, str(exception)), DomainNotVerifiedError)

	return [b"".join(record.strings).decode() for record in answer]


def on_doctype_update():
	frappe.db.add_index("Site Domain", ["status", "attempts"])
