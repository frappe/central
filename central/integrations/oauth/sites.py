"""Find which site of a server makes a call. All sites of a server share one Pilot credential, and Central
has a Site record only for the first one, so any other site is known by its server and its name there.
The site key, not the name, says which site owns an account route: a rename keeps the key, a copy of the
site gets a new one."""

from dataclasses import dataclass, replace

import frappe

from central.infrastructure.doctype.site.site import IMAGE_SITE_NAME


@dataclass(frozen=True)
class CallingSite:
	"""`site` is the Site record. A site with no record has `site_name`, its name on the server, instead."""

	team: str
	server: str | None
	site: str | None = None
	site_name: str | None = None
	host: str | None = None
	site_key: str | None = None

	@classmethod
	def from_sign_in(cls, owner: dict) -> "CallingSite":
		fields = ("site", "site_name", "host", "site_key")
		return cls(owner["team"], owner["server"], **{field: owner.get(field) for field in fields})

	@classmethod
	def from_pilot(
		cls, team: str, server: str | None, pilot_site: str | None, site_key: str | None
	) -> "CallingSite":
		"""The site of a call with no return URL, such as a refresh or a disconnect, by what its Pilot sends."""
		site = pilot_site and find_site_record(pilot_site, team, server)
		return cls(team, server, site=site or None, site_name=None if site else pilot_site, site_key=site_key)

	@property
	def is_known(self) -> bool:
		return bool(self.site or self.site_name)

	def owns(self, route: dict) -> bool:
		return bool(self.site_key) and (self.team, self.server, self.site_key) == (
			route.team,
			route.server,
			route.site_key,
		)


def get_calling_site(
	hostname: str, team: str, server: str | None, pilot_site: str | None, site_key: str | None
) -> CallingSite:
	"""The site that signs in. `hostname` is of its return URL, which the caller has checked to be on
	`server`. `pilot_site` and `site_key` are what Pilot sends, or None from an older Pilot."""
	return replace(find_calling_site(hostname, team, server, pilot_site), site_key=site_key)


def find_calling_site(hostname: str, team: str, server: str | None, pilot_site: str | None) -> CallingSite:
	linked_site = get_host_site(hostname, team, server)
	if not pilot_site:
		return CallingSite(team, server, site=linked_site, host=linked_site)

	site = find_site_record(pilot_site, team, server)
	if site:
		is_own_host = linked_site in (None, site)
		return CallingSite(team, server, site=site, host=site) if is_own_host else CallingSite(team, server)
	if find_site_record(hostname, team, server):
		return CallingSite(team, server)  # the address of another site
	# Central links every domain of a server to its one Site record, so that link does not name this site
	return CallingSite(team, server, site_name=pilot_site, host=hostname)


def find_site_record(name: str, team: str, server: str | None) -> str | None:
	"""The Site record of the site that the server calls `name`: its own address, the name the customer
	chose, or the name that every image gives its site."""
	sites = frappe.get_all("Site", {"team": team, "server": server}, ["name", "subdomain"]) if server else []
	if name == IMAGE_SITE_NAME:
		return sites[0].name if len(sites) == 1 else None
	for site in sites:
		zone = site.name.split(".", 1)[-1]
		if name == site.name or (site.subdomain and name == f"{site.subdomain}.{zone}"):
			return site.name
	return None


def get_host_site(hostname: str, team: str, server: str | None) -> str | None:
	"""The team's site on `server` that answers on `hostname`: its own address or an active domain."""
	filters = {"team": team, "server": server}
	if site := frappe.db.exists("Site", {"name": hostname, **filters}):
		return site

	# a Site Domain checks only the team of its site, so check the site's server here
	site = frappe.db.get_value("Site Domain", {"name": hostname, "status": "Active", **filters}, "site")
	return frappe.db.exists("Site", {"name": site, **filters}) if site else None


def is_host_on_server(route: dict) -> bool:
	"""Whether the route's host still belongs to its server. A removed domain can go to another customer,
	who must not get the events."""
	if route.site:
		# Central owns the address of a Site record, and a sign-in saves that address as the host
		return route.host == route.site
	return bool(frappe.db.exists("Site Domain", {"name": route.host, "server": route.server}))
