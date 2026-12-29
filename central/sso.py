from __future__ import annotations

import hashlib
import time
from urllib.parse import urlencode
from uuid import uuid4

import frappe
import jwt
from frappe import _

from central.central.doctype.central_sso_settings.central_sso_settings import (
	ALGORITHM,
	CentralSSOSettings,
)

BENCH_API_TTL = 5 * 60  # Central mints a fresh bearer for every call to a pilot
SITE_LOGIN_TTL = 5 * 60  # a single-use assertion that a site exchanges for its own session
BOOTSTRAP_TTL = 30 * 60  # the first-boot enrollment window
# Short, because it cannot be revoked. A Pilot renews it in its last day, so each one calls Central daily.
DATUM_TTL = 2 * 24 * 60 * 60
ENROLL_SCOPE = "enroll"
DATUM_SCOPE = "datum"
DATUM_ACCESS = ["write"]  # datum serves no reads at all; every caller is a producer
ATLAS_TOKEN_TTL = 5 * 60
BRIDGE_TOKEN_TTL = 60  # the longest life that Bridge accepts


def mint_atlas_token(region_id: int) -> str:
	"""Mint an internal regional credential after the integration caller authorizes its operation."""
	return _mint_regional_token(region_id, f"atlas-admin:{region_id}", "*", {"tenant": "*"})


def mint_proxy_token(region_id: int) -> str:
	"""Mint a credential for the site and domain routes of one regional proxy."""
	return _mint_regional_token(region_id, f"atlas-proxy:{region_id}", "site:* domain:*")


def mint_cargo_token(region_id: int) -> str:
	"""Mint a credential for the object storage routes of one regional Cargo host."""
	return _mint_regional_token(region_id, f"atlas-cargo:{region_id}", "bucket:*")


def mint_wireguard_token(region_id: int) -> str:
	"""Mint a credential for the peer routes of one regional WireGuard gateway."""
	return _mint_regional_token(region_id, f"atlas-wg-gateway:{region_id}", "peers:read peers:update")


def mint_datum_token(region_id: int, resource_id: str) -> str:
	"""The token a pilot presents to its region's datum, for metrics and logs alike. The
	audience names one region, so every other region refuses it."""
	if not resource_id:
		frappe.throw(
			_("This pilot has no resource yet; a datum token would be unattributable."),
			frappe.ValidationError,
		)

	return _mint_regional_token(
		region_id,
		f"atlas-datum:{region_id}",
		DATUM_SCOPE,
		{"resource_id": resource_id, "access": DATUM_ACCESS},
		ttl=DATUM_TTL,
	)


def _mint_regional_token(
	region_id: int, audience: str, scope: str, extra: dict | None = None, ttl: int = ATLAS_TOKEN_TTL
) -> str:
	if type(region_id) is not int or not 0 <= region_id <= 65535:
		frappe.throw(_("The Atlas region ID must be a whole number from 0 to 65535."))

	private_key, key_id = CentralSSOSettings.instance().get_signing_key("atlas")
	# JWT needs epoch seconds; Frappe helpers return naive datetimes or discard the time of day.
	now = int(time.time())
	claims = {
		"iss": "central",
		"sub": "central",
		"aud": audience,
		"scope": scope,
		"iat": now,
		"exp": now + ttl,
		"jti": frappe.generate_hash(length=16),
		**(extra or {}),
	}

	return jwt.encode(claims, private_key, algorithm=ALGORITHM, headers={"kid": key_id})


def mint_bridge_token(receiver: str, body: bytes) -> str:
	"""Mint the token of one call to the Bridge app of another Frappe site. It is valid only for this
	receiver and this body. Bridge owns the format, in `bridge/core/signed_request.py`."""
	settings = CentralSSOSettings.instance()
	private_key = settings.get_signing_key("bridge")[0]
	# Bridge names a key by its fingerprint, not by the Central key identifier.
	fingerprint = hashlib.sha256(settings.get_public_key("bridge").public_bytes_raw()).hexdigest()[:16]
	now = int(time.time())
	claims = {
		"iss": "central",
		"aud": receiver,
		"iat": now,
		"exp": now + BRIDGE_TOKEN_TTL,
		"jti": str(uuid4()),
		"body_sha256": hashlib.sha256(body).hexdigest(),
	}

	# Bridge compares the header as text, so its keys must be in alphabetical order.
	return jwt.encode(
		claims,
		private_key,
		algorithm=ALGORITHM,
		headers={"kid": fingerprint, "typ": "bridge+jwt"},
		sort_headers=True,
	)


def central_url() -> str:
	"""Central's canonical base URL — the token issuer and JWKS host. Configured on
	Central SSO Settings; falls back to the site URL when unset."""
	return frappe.get_cached_doc("Central SSO Settings").issuer_url or frappe.utils.get_url()


def console_url(route: str, team: str | None = None) -> str:
	"""Console link for *route*. With *team*, the console opens on that team."""
	url = f"{central_url()}/dashboard{route}"
	if not team:
		return url
	separator = "&" if "?" in route else "?"
	return f"{url}{separator}{urlencode({'team': team})}"


def jwks_url() -> str:
	"""Where a bench fetches Central's public key(s) to verify minted tokens."""
	return f"{central_url()}/api/method/central.api.jwks.get_jwks"


def mint_bench_login(audience: str, user: str | None = None) -> str:
	"""A single-use admin SID that opens a bench. The bench verifies it against the JWKS
	and checks `aud` equals its own audience id. Pilot ends the session when it expires, so
	its TTL is the session length set in Central SSO Settings. The `user` claim names who
	signed in for Pilot's audit log. It grants nothing."""
	settings = frappe.get_cached_doc("Central SSO Settings")
	claims = {"sub": "admin"}
	if user:
		claims["user"] = frappe.db.get_value("User", user, ["email", "full_name"], as_dict=True)

	return _mint(audience, "bench", settings.bench_session_seconds, claims)


def mint_bench_api_token(audience: str) -> str:
	"""The bearer Central presents on a server-to-server call to a bench."""
	return _mint(audience, "bench", BENCH_API_TTL, {"sub": "admin"})


def mint_site_login(audience: str, site: str, user: str | None = None, full_name: str | None = None) -> str:
	"""A one-time assertion the site's pilot exchanges for a session, scoped to one site. It
	signs `user` in, created on the site when missing, or Administrator when no user is
	named. `aud` is the hosting bench's audience id; the pilot verifies it against the JWKS."""
	claims = {"sub": user or "admin", "site": site}
	if user and full_name:
		claims["name"] = full_name

	return _mint(audience, "site", SITE_LOGIN_TTL, claims)


def mint_bootstrap_token(team: str, pilot_credential_id: str) -> str:
	"""A single-use enrollment token for a new VM. The Pilot presents it once to
	`central.api.pilot.enroll` for its long-lived credential. `aud` is the `pilot_credential_id`,
	which every later token to this bench carries."""
	return _mint(pilot_credential_id, ENROLL_SCOPE, BOOTSTRAP_TTL, {"team": team})


def mint_team_identity_token(audience: str, team: str, team_name: str, hosts: list[str]) -> str:
	"""Proves a team, and the hostnames it serves, to an outside service. 5 minutes is enough
	for one exchange."""
	if not frappe.utils.validate_url(audience, valid_schemes=["http", "https"]):
		frappe.throw(_("The audience must be the URL of the service."), frappe.ValidationError)

	return _mint(audience, "team-identity", 5 * 60, {"sub": team, "team_name": team_name, "hosts": hosts})


def verify_bootstrap_token(token: str) -> dict:
	"""Validate an enrollment token with Central's own public key and return the grant it
	carries: ``{team, pcid, jti}`` (pcid = the `aud`). Raises on a bad/expired/wrong-scope
	token."""
	public_key = CentralSSOSettings.instance().get_public_key("pilot")
	try:
		claims = jwt.decode(
			token,
			public_key,
			algorithms=[ALGORITHM],
			options={"verify_aud": False, "require": ["exp", "aud", "jti", "scope"]},
		)
	except jwt.InvalidTokenError as exc:
		frappe.throw(_("Invalid enrollment token: {0}").format(exc), frappe.AuthenticationError)
	if claims.get("scope") != ENROLL_SCOPE:
		frappe.throw(_("Not an enrollment token."), frappe.AuthenticationError)

	return {"team": claims["team"], "pcid": claims["aud"], "jti": claims["jti"]}


def _mint(audience: str, scope: str, ttl: int, extra: dict | None = None) -> str:
	"""Mint a signed assertion. `scope` is a required, first-class claim (not buried
	in `extra`) so every token declares its purpose and verifiers can assert it —
	bench-login, enroll, and metrics tokens all share this key, and the scope is what
	keeps one from being accepted as another."""
	private_pem, kid = CentralSSOSettings.instance().get_signing_key("pilot")
	now = int(time.time())
	payload = {
		"iss": central_url(),
		"aud": audience,
		"iat": now,
		"exp": now + ttl,
		"jti": frappe.generate_hash(length=16),
		"scope": scope,
		**(extra or {}),
	}

	return jwt.encode(payload, private_pem, algorithm=ALGORITHM, headers={"kid": kid})
