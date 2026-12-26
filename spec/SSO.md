# SSO: Central-minted login

Central is the signing authority. It mints short-lived EdDSA login assertions with its Pilot key. A bench verifies them offline against the JWKS that Central publishes. Atlas is not in the login path.

## Regional authentication

Atlas regional requests use a separate Ed25519 key. The shared `central.api.jwks.get_jwks` endpoint publishes both Pilot and Atlas public keys. Pilot login and enrollment use the Pilot Ed25519 key. Read [Signing keys](../central/central/doctype/central_sso_settings/SPEC.md) for initialization, token authority, and verifier checks.

## How does a member log in?

**Bench (console) login**: `central.api.sso.get_bench_link`

1. The caller supplies a server. Central checks access to that server and resolves its `gateway_url` and the `audience_id` of its Active `Pilot Credential`. A local server uses the same path with its local gateway URL.
2. Central mints `mint_bench_login(audience, user)`: `scope=bench`, `sub=admin`, single-use `jti`. The `user` claim holds the `email` and `full_name` of the person, for the audit log of Pilot. It grants nothing. A person outside the team opens the server [for support](IAM.md#support-opens-a-server). Its lifetime is **Session Length** in Central SSO Settings, 60 minutes by default.
3. The browser opens `{gateway}/?sid=<jwt>`. The bench SPA exchanges it for a local session cookie. Pilot ends that session when the token expires, so Session Length is also the session length.
4. `VirtualMachine.get_bench_login_url` adds an [Activity Event](../central/central/doctype/activity_event/SPEC.md) with the person and the IP address.

**Bench login from a site**: `central.api.sso.open_bench?pilot=<audience>`

The "Open server" link in a site's cloud settings is a browser GET to this route. Central finds the server by the `audience_id` of its Active `Pilot Credential` and redirects straight to the bench login URL above, with the same access checks. A guest, an unknown audience, or a refused login goes to the dashboard link. Support goes to the same link with `view_as=<team>`, because the dashboard asks for the reason. The dashboard link is `/dashboard/servers?pilot=<audience>&action=open-bench`. That page signs the member in or shows why the server does not open.

**Site login**: `central.api.sites.login_site`

1. `login_site` checks `server:console` and calls `Site.get_login_url`.
2. `Site.get_pilot_access` reads `Virtual Machine.gateway_url` and the `audience_id` of the Active `Pilot Credential` for the site's `{server, team}`.
3. `central.integrations.pilot.fetch_site_login_url` mints `mint_site_login(audience, site)` (`scope=site`, `site` claim, 5 minutes) and POSTs it to `{gateway}/api/v1/sites/<site>/login` as the `Bearer`.
4. The bench verifies the assertion (JWKS, `aud`, `site` match), logs into the Frappe site locally, and returns `{url: .../desk?sid=<session id>}`.
5. `on_host` moves that URL onto the site's public host. Central redirects the member there. An Administrator session adds an Activity Event with the person and the IP address.

If the Pilot has not enrolled, the server has no Active Pilot Credential and there is no login URL.

A sleeping server opens like a running one. Both logins first ask for the Pilot health check or the site, and that request wakes the server. Until the server answers, `get_bench_link` raises `PilotStarting` and `login_site` returns `login_pending`. The dashboard asks again every 3 seconds, for up to 5 minutes.

The console (bench) login is carried by the browser. Only the site login is a relay from Central to the bench.

## Where do tokens live?

| What | Stored | Notes |
|------|--------|-------|
| Pilot signing key | `Central SSO Settings`: `pilot_private_key` (Password, encrypted), `pilot_public_key`, `pilot_key_id` | Signs bench login, site login, and bootstrap tokens. An operator initializes it. |
| Bench durable credential | `Pilot Credential.token_hash` (SHA-256) | Plaintext bearer returned once at enroll. Only a [replacement token](../central/infrastructure/doctype/pilot_credential/SPEC.md) is stored, encrypted, until the server uses it |
| Site to bench binding | `Site.server` to `Pilot Credential` (`server`, `audience_id`) | A reference, not a token |
| Bench and site login assertions | Nowhere | Stateless JWTs, minted on demand and handed off |
| Bootstrap single-use guard | Redis SETNX on the `jti` | Ephemeral |

On the bench (Pilot), the durable bearer is in the `pilot-central` key of the instance metadata, which Pilot reads on every call. Central holds only its hash. `[admin].jwks_url` and `jwks_audience` are public verification configuration shared by the host. The bench does not store login assertions. It tracks the single-use `jti` in memory (`used_logins`) and then drops it. The real site session id lives in the Frappe site's own session store.

## Contract

- **EdDSA (Ed25519) and JWKS**, verified offline. Benches hold only the public key.
- **`aud` is the bench's `audience_id`**, assigned by Central. Bench B rejects a SID for bench A. A Pilot cannot declare its own audience.
- **Short TTL.** The bench login SID lasts for the configured Session Length, from 1 to 1440 minutes. The browser carries it, and it is single-use (the bench tracks the `jti`). The upper limit matches the 24-hour Pilot session cookie. The site assertion lasts 5 minutes and goes only from Central to the bench. The browser never sees it.
- **Fail closed.** A bench rejects any assertion whose scope it does not understand (`Session.has_scope` is an allowlist). It does not downgrade to Administrator.
- **Extensibility (distinct scope).** Site login is Administrator today. A future per-user session must use a new scope (for example `site_user`), so that older benches reject it. The identity goes through `SiteLogin.create_session(login_as=...)`, which defaults to Administrator. Adding it is additive: a new claim and a new scope handler, with no contract change.

## Which tokens does Central mint?

Central separates token purposes by the required `scope` claim and by the audience. Login and enrollment tokens use the Pilot key. Regional tokens use the Atlas key. Both keys are Ed25519.

| scope | minter | `aud` | TTL | Key | Consumed by |
| --- | --- | --- | --- | --- | --- |
| `bench` | `mint_bench_login` | bench's `audience_id` | Session Length (default 60 min) | Pilot (Ed25519) | the bench (login SID) |
| `bench` | `mint_bench_api_token` | bench's `audience_id` | 5 min | Pilot (Ed25519) | the bench (`Bearer` on each Central call to Pilot) |
| `site` | `mint_site_login` | bench's `audience_id` | 5 min | Pilot (Ed25519) | the bench (site login) |
| `enroll` | `mint_bootstrap_token` | `pilot_credential_id` | 30 min | Pilot (Ed25519) | Central (`verify_bootstrap_token`, asserts `scope == enroll`) |
| `datum` | `mint_datum_token` | `atlas-datum:<region id>` | 2 days | Atlas (Ed25519) | Datum, for metrics and logs |
| regional | `mint_atlas_token` / `mint_proxy_token` / `mint_cargo_token` / `mint_wireguard_token` | `atlas-admin:<region id>` / `atlas-proxy:<region id>` / `atlas-cargo:<region id>` / `atlas-wg-gateway:<region id>` | 5 min | Atlas (Ed25519) | Atlas, the regional proxy, Cargo, the WireGuard gateway |

One `datum` token serves both write paths. A Pilot calls `central.api.pilot.datum_token` with its Pilot credential, and gets a token for `resource_id` = the name of its Atlas Virtual Machine (`atlas_vm_id`). That is the ID that Atlas lists to Beacon. The route refuses a Pilot whose Virtual Machine Atlas has not bound yet. Central does not issue a token for Cargo: the region's Cargo signs the Datum tokens of the Cargo site and of its machines with its own key. Datum tells metrics from logs by the route the Pilot posts to, not by the credential. A second token would carry the same `resource_id` and the same authority. It is signed with the Atlas key, not the Pilot key, because Datum verifies against the merged key set that Atlas publishes. `iss` is the literal `central`, and the key id has the `central:` namespace. Datum uses these two values to bind one to the other. The audience names one region, so every other region refuses the token.

The token carries `resource_id` and `access: ["write"]` as top-level claims, which `Identity.from_claims` reads directly. Datum stamps every row with `resource_id`, so a Pilot cannot write as another resource. Datum serves no reads.

There is no revocation list. The 7-day TTL and the Pilot's re-fetch on 401 or near expiry (`api/pilot.py`) are the bound. `verify_bootstrap_token` requires `scope`, so Central never accepts a `bench` token as an enrollment token. Central refuses a `datum` token earlier, on its signature.

`mint_datum_token` needs the Atlas signing key, so an operator must initialize it in Central SSO Settings before any Pilot can send telemetry. The Pilot tokens need the Pilot signing key in the same way. A server creation fails before dispatch without it.

## OpenID Connect provider

Central is an OpenID Connect provider for internal tools such as Warpgate. It uses Frappe's OAuth clients, authorization endpoint, and userinfo endpoint. It adds RS256 ID tokens, a JWKS, and a discovery document. [`central/oidc.py`](../central/oidc.py) owns the behavior.

| Item | Value |
|---|---|
| Issuer | `<Central URL>/oidc`. The Central URL is **Issuer URL** in Central SSO Settings, or the site URL when it is empty. |
| Discovery | `https://<central>/oidc/.well-known/openid-configuration` |
| Token endpoint | `/api/method/central.api.oidc.get_token`, with `client_secret_basic` or `client_secret_post` |
| JWKS | `/api/method/central.api.oidc.get_jwks` |
| Signing key | The OIDC key in Central SSO Settings |

The issuer is under `/oidc`, because Frappe serves `/.well-known/openid-configuration` itself.

An ID token always carries `sub`. The `email` scope adds `email`. The `profile` scope adds `name`, `given_name`, `family_name`, `picture`, and `roles`. Warpgate reads `roles` to find its admins.

To add a client:

1. Initialize the OIDC signing key in Central SSO Settings.
2. Create an **OAuth Client** with the scopes `openid email profile`, the Authorization Code grant type, and the redirect URI of the client.
3. Add at least one role to **Allowed Roles**. Frappe refuses a user who has none of these roles.
4. In the client, set the issuer URL to `https://<central>/oidc`.

Operators give people Warpgate access to hosts or the admin UI with a [Warpgate Access](../central/infrastructure/doctype/warpgate_access/SPEC.md).

Warpgate example:

```yaml
sso_providers:
  - name: central
    label: Frappe Central
    provider:
      type: custom
      issuer_url: https://<central>/oidc
      client_id: <OAuth Client ID>
      client_secret: <OAuth Client secret>
      scopes: [openid, email, profile]
```
