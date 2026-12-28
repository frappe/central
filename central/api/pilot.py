import functools
from collections.abc import Callable

import frappe
from frappe import _

from central.infrastructure.doctype.pilot_credential.pilot_credential import PilotCredential
from central.infrastructure.doctype.site_domain.site_domain import SiteDomain
from central.integrations.oauth.sites import CallingSite
from central.services.doctype.service_detail.service_detail import ServiceDetail

TELEMETRY = "telemetry"


TOKEN_HEADER = "X-Pilot-Token"
SITE_HEADER = "X-Pilot-Site"
SITE_KEY_HEADER = "X-Pilot-Site-Key"


def pilot_credential_auth(func: Callable) -> Callable:
	"""Authenticate a pilot by its X-Pilot-Token. Exposes the resolved credential on
	frappe.local.pilot_credential; rejects a missing/unknown/revoked/expired token with
	401. Sits under @frappe.whitelist(allow_guest=True).

	Not the Authorization header: Frappe claims it and refuses any scheme it cannot map
	to a user before an allow_guest endpoint runs."""

	@functools.wraps(func)
	def wrapper(*args, **kwargs):
		credential = PilotCredential.verify(frappe.get_request_header(TOKEN_HEADER) or "")
		if not credential:
			frappe.throw(_("Invalid or expired pilot credential."), frappe.AuthenticationError)
		frappe.local.pilot_credential = credential

		return func(*args, **kwargs)

	return wrapper


def get_pilot_site() -> str | None:
	"""The site that made this call through its Pilot, by its name on the server. Pilot checks the site's
	own token before it sends the name. An older Pilot sends none."""
	return (frappe.get_request_header(SITE_HEADER) or "").strip().lower() or None


def get_pilot_site_key() -> str | None:
	"""The key of the calling site: a hash of its database name, which a rename keeps and a copy of the site
	does not. Only Pilot sets it, from the site's own config. An older Pilot sends none."""
	return (frappe.get_request_header(SITE_KEY_HEADER) or "").strip() or None


def get_pilot_caller(credential: PilotCredential) -> CallingSite:
	"""The site that made this call, for a call with no return URL, such as a refresh or a disconnect."""
	return CallingSite.from_pilot(credential.team, credential.server, get_pilot_site(), get_pilot_site_key())


def get_pilot_region(credential: PilotCredential) -> str | None:
	"""The region this pilot runs in, or None while Atlas has not bound its VirtualMachine.
	`VirtualMachine.region` links directly to Region, so no separate lookup is needed."""
	if not credential.server:
		return None

	return frappe.get_cached_value("Virtual Machine", credential.server, "region")


def get_telemetry_base_url(region: str | None) -> str | None:
	"""Where one region takes metrics and logs, or None until its telemetry host reports.

	The region's own report is the only thing that knows this, and it stops being handed
	out the moment that host reports itself down."""
	return ServiceDetail.endpoint_for(region, TELEMETRY) if region else None


@frappe.whitelist(allow_guest=True, methods=["GET"])
@pilot_credential_auth
def heartbeat() -> dict:
	"""Liveness + identity probe: proves a pilot can reach and authenticate to Central,
	and reports which team/pilot Central resolved it to."""
	credential = frappe.local.pilot_credential

	return {
		"ok": True,
		"team": credential.team,
		"pilot_credential_id": credential.pilot_credential_id,
		"server_time": frappe.utils.now(),
	}


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@pilot_credential_auth
def config() -> dict:
	"""Discovery the pilot pulls on boot (and refreshes on a TTL): where Central's JWKS
	lives and this deployment's audience id — all a bench needs to verify minted tokens.
	No issuer is returned: it is Central's own URL (the same host the pilot already calls),
	and the bench binds tokens by signature + audience, not issuer."""
	from central.sso import jwks_url

	credential = frappe.local.pilot_credential

	return {"jwks_url": jwks_url(), "audience_id": credential.audience_id}


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@pilot_credential_auth
def get_server_access() -> dict:
	"""Whether this server is locked by an open free trial. Pilot then refuses the site's
	config edits and config downloads, because they reach past the site."""
	from central.signups.access import is_server_locked

	server = frappe.local.pilot_credential.server
	# A Pilot whose server is not linked yet cannot prove it is not a trial, so it stays locked.
	return {"is_locked": not server or is_server_locked(server)}


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@pilot_credential_auth
def storage_regions() -> dict[str, str]:
	"""Each region that serves object storage now, mapped to its S3 endpoint. The region
	name is also the S3 region a client signs with."""
	return dict(
		frappe.get_all(
			"Service Detail",
			filters={"service": "storage", "status": "Available", "service_endpoint": ("is", "set")},
			fields=["region", "service_endpoint"],
			order_by="region",
			as_list=True,
		)
	)


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@pilot_credential_auth
def datum_token() -> dict:
	"""The JWT this Pilot presents to Datum for metrics and logs.
	It expires, so the Pilot fetches it again on a 401. The resource ID is the Atlas name of the
	Virtual Machine, the ID that Atlas lists to Beacon, so it is refused until Atlas binds the VM."""
	from central.sso import DATUM_TTL, mint_datum_token

	credential: PilotCredential = frappe.local.pilot_credential
	region = get_pilot_region(credential)
	atlas_vm_id = frappe.db.get_value("Virtual Machine", credential.server, "atlas_vm_id")
	if not atlas_vm_id:
		frappe.throw(_("Atlas has not bound the virtual machine of this pilot yet."), frappe.ValidationError)

	return {
		"token": mint_datum_token(region_id_of(region), atlas_vm_id),
		"expires_in": DATUM_TTL,
		"resource_id": atlas_vm_id,
		"endpoint": get_telemetry_base_url(region),
	}


# TODO: This hack should goaway once region id is integrated into the region doctype
def region_id_of(region: str | None) -> int:
	"""The Atlas region id the token's audience names. A pilot with no region yet has no
	datum to write to, so it is refused here rather than handed a token nothing accepts."""
	if not region:
		frappe.throw(
			_("This pilot has no region yet; a datum token would name no host."),
			frappe.ValidationError,
		)

	return frappe.get_doc("Region", region).get_atlas_region_id()


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["GET"])
@pilot_credential_auth
def domain_records(domain: str) -> dict:
	"""DNS records to set before `register_domain`. Empty for a site in the regional zone."""
	return SiteDomain.get_dns_records(frappe.local.pilot_credential, domain)


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@pilot_credential_auth
def register_domain(domain: str) -> None:
	"""Route a site or a verified custom domain to this Pilot's server."""
	SiteDomain.register(frappe.local.pilot_credential, domain)


# nosemgrep: guest-whitelisted-method -- pilot_credential_auth verifies the caller below.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@pilot_credential_auth
def deregister_domain(domain: str) -> None:
	"""Remove a route of this Pilot's server."""
	SiteDomain.deregister(frappe.local.pilot_credential, domain)


# nosemgrep: guest-whitelisted-method -- a signed, short-lived, single-use token authenticates enrollment.
@frappe.whitelist(allow_guest=True, methods=["POST"])
def enroll(bootstrap_token: str) -> dict:
	"""First-boot handshake: exchange a single-use, create-time bootstrap token for this
	pilot's long-lived credential plus its discovery config — in one call. The bootstrap
	token (signed by Central, short-lived, single-use) is the only authentication; the
	pilot has no credential yet."""
	from central.sso import BOOTSTRAP_TTL, central_url, jwks_url, verify_bootstrap_token

	grant = verify_bootstrap_token(bootstrap_token)

	# Single-use: atomically claim the token's jti before minting, so a replay (the token
	# leaking from VM metadata) — or two concurrent enrolments racing — can't both succeed
	# and rotate a live pilot's credential out from under it. SETNX is atomic; a check-then-set
	# would leave a window where both callers pass. Keyed via make_key so it stays site-scoped.
	consumed_key = frappe.cache.make_key(f"pilot:enroll:consumed:{grant['jti']}")
	if not frappe.cache.set(consumed_key, 1, nx=True, ex=BOOTSTRAP_TTL):
		frappe.throw(_("This enrollment token has already been used."), frappe.AuthenticationError)

	# The pilot_credential_id is this bench's audience id: every downward token Central mints
	# for it carries `aud = pcid`, and the bench verifies against it. issue_for preserves any
	# VirtualMachine link the VM events already bound (billing reads it) — enrollment only mints the token.
	try:
		token = PilotCredential.issue_for(
			team=grant["team"], pilot_credential_id=grant["pcid"], audience_id=grant["pcid"]
		)
		# Commit before returning: a rollback of this request must not strand the pilot with a
		# token Central will not recognise.
		frappe.db.commit()  # nosemgrep: frappe-manual-commit -- commit before returning
	except Exception:
		frappe.cache.delete(consumed_key)
		raise

	return {
		"auth_token": token,
		"central_endpoint": central_url(),
		"jwks_url": jwks_url(),
		"audience_id": grant["pcid"],
	}


# nosemgrep: guest-whitelisted-method -- the pilot credential authenticates the caller.
@frappe.whitelist(allow_guest=True, methods=["POST"])
@pilot_credential_auth
def get_team_identity_token(audience: str) -> dict:
	"""Proves the pilot's team, and the hostnames of its server's sites, to the service at `audience`."""
	from central.infrastructure.doctype.site.site import get_server_hostnames
	from central.sso import mint_team_identity_token

	credential = frappe.local.pilot_credential
	team_name = frappe.db.get_value("Team", credential.team, "team_name")
	hosts = get_server_hostnames(credential.team, credential.server)

	return {"token": mint_team_identity_token(audience, credential.team, team_name, hosts)}
