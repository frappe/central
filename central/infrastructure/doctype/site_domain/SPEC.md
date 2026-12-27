# Proxy routes

## Purpose

A `Site Domain` record routes one domain to the IPv6 address of a VM through the regional Atlas HTTP proxy. Central owns the record. The proxy holds the route map. See the proxy [control daemon API](../../../../../atlas/docs/networking/http-proxy/control-daemon.md) for the map rules.

## Configuration

| Setting | Location | Example |
|---|---|---|
| Wildcard domain | `Central Settings.wildcard_domain` | `frappe.dev` |
| Region ID | `Region.atlas_region_id` | `42` |
| Signing key | [Central SSO Settings](../../../central/doctype/central_sso_settings/SPEC.md), with **Initialize Atlas Signing Key** | `central:<hash>` |

Central reaches each regional service at `<service>.<region>.<wildcard domain>`, such as `https://proxy.in-mumbai.frappe.dev`. `Region.get_service_url(service, region)` builds the URL for `proxy`, `atlas`, and `cargo`. `Region.get_proxy_client(region)` returns a `ProxyClient` with a fresh proxy token from `central.sso.mint_proxy_token`. The token uses the Atlas signing key, the audience `atlas-proxy:<region ID>`, and the scope `site:* domain:*`.

## Site or custom domain

`Site Domain.route_type` comes from the domain. Central does not accept it as input.

| Domain | Route type | Proxy key |
|---|---|---|
| `erp.in-mumbai.frappe.dev` | Site | `erp`, in `/v1/sites` |
| `www.example.com` | Domain | `www.example.com`, in `/v1/domains` |

Central refuses the regional zone itself, a name 2 or more labels below the zone, and a wildcard. New assignments also obey the scoped [blocked domains](../blocked_domain/SPEC.md), including custom domains. The server must belong to the team and the region of the record. The optional `site` link must belong to the team. A Pilot registration fills it from the Site on the server of the Pilot. The `record_server_has_site` patch clears this link before it removes a Site from a bench-only server. The route stays, because it targets the server. See [Trial sites](../site/SPEC.md#migration).

## Routed names

The regional proxy answers a `site-*` or `*-vm-*` name below the zone from the label alone. It reads the mesh address out of the base-36 token of the label. For a `site-*` name it reads its site map first, so Central can redirect the name of a closed trial's site. It refuses a map entry for a `*-vm-*` name with HTTP 409.

`Region.get_vm_admin_host` and `Region.get_vm_site_host` build the 2 routed names of one server from `Virtual Machine.ipv6_address`. Example: `admin-vm-1z141z4.par-2.frappe.dev` and `site-1z141z4.par-2.frappe.dev`.

- Central keeps no record for a routed name. It sends a proxy route for one only to close or open a trial's site (`apply_site_host_route`). See [Closed site](../../../signups/SPEC.md#closed-site). `register_domain` returns success, because the name is live already.
- Central refuses a routed name that belongs to a different server. No record can bring that name to this server.
- A delete of a record that holds a routed name makes no proxy call.

## Operation

```text
insert --> after_insert job --> apply() --> PATCH route --> Active
                                   |
                                   '--> error --> Failed + failure_reason
Failed or lost Pending --> retry_failed (every 5 minutes, while attempts < 5) --> apply()
delete --> on_trash --> DELETE route --> record deleted
                           '--> error --> delete refused
server Terminated --> remove_server_routes job --> apply() each route --> held: deleted page URL
                                                        '--> not held: remove() --> record deleted
                                                                '--> error --> Failed + failure_reason
```

- `apply()` reads the current Virtual Machine `ipv6_address`, sends it, and stores it in `ipv6_address`. A success resets `attempts` to 0 and clears the previous failure.
- A failed apply or removal stores a safe `failure_reason` and the full traceback in `diagnostic`, which only a System Manager reads.
- The desk **Retry** button resets `attempts` and runs `apply()` again. It shows for a record that is not Active.
- A PATCH and a DELETE are safe to repeat, so a retry never needs cleanup.
- A delete fails when the proxy call fails. The record stays, so the route and the record cannot drift apart. Fix the cause and delete again.
- When a server becomes Terminated, `Virtual Machine.on_update` queues `remove_server_routes`. It sends `apply()` for every route of that server. A removal that fails stays on the record as Failed with its reason.
- `apply()` removes the proxy route of a custom domain while its Site is a closed trial's site. The record stays Active, and `apply()` sends the route again when the site opens.
- `apply()` on a route of a Terminated server removes the route instead of sending it, unless the route is held. So `retry_failed` and the **Retry** button also finish a failed removal.
- A site label is held for **Trial Deleted Page Days** (Central Settings, 0 uses 7) after its Site's Trial Deletes On, and only while the trial's backup is kept (`is_held`). See [Data after deletion](../../../signups/SPEC.md#data-after-deletion). The held route stays Active. Its address is the URL of Central's page `/site-unavailable?state=deleted&site=<address>`, so the proxy redirects to that page, and the name stays taken for every team. The daily job `release_held_routes` removes it when the hold ends, so the proxy map does not grow with old sites.
- A route of a Terminated server that is still Active, and is not held, means the removal job did not run. The **Remove routes** button on the Virtual Machine form queues it again. It needs write permission on the Virtual Machine, so only a System Manager can run it.

## Pilot registration

A Pilot uses these endpoints from its `bench-domain-provider`. Each endpoint authenticates with `X-Pilot-Token`. The route always targets the server of the Pilot credential, never a server from the request.

| Endpoint | Method | Pilot verb |
|---|---|---|
| `central.api.pilot.domain_records?domain=` | GET | `generate-dns-records` |
| `central.api.pilot.register_domain` | POST | `register` |
| `central.api.pilot.deregister_domain` | POST | `deregister` |

A site needs no DNS records. `domain_records` and `register_domain` both refuse a name that another server holds, with HTTP 409. A Site on another server that is not Terminated also holds its chosen `subdomain` before its rename routes it, so Central refuses that label too. Both also refuse a new name that is reserved. A Pilot calls `domain_records` before it creates a site, so the user sees the reason before the site task starts. `register_domain` creates the route when no other server holds the name. For a routed name of the Pilot server, it returns success and creates nothing.

A custom domain needs verification before Central creates a record:

1. `domain_records` returns a CNAME from the domain to `proxy.<region>.<wildcard domain>`, and a TXT record `_frappe-verification.<domain>` with a random token.
2. Central keeps the token in the cache for 24 hours, at `site-domain||<domain>||<pilot credential ID>||verification-token`. A repeat call returns the same token.
3. `register_domain` looks up the TXT record. It then reads `http://<domain>/.well-known/frappe-pre-authorize/`, where the regional proxy answers with its zone. A matching zone proves that the domain points at the region's proxy, also through a flattened apex or a CDN such as Cloudflare. When the TXT record or the zone does not match, Central returns HTTP 409 and creates no record. A domain that the proxy does not answer for gets one message: it does not point to `proxy.<region>.<wildcard domain>` yet.
4. When the records match, Central creates the record and sends the route. The call returns only when the route is Active. When the proxy fails, Central keeps no record, so the Pilot can retry.

`deregister_domain` deletes the record and the route. It refuses a route of another server and accepts a route that does not exist.

## Permissions

A team member with `server:view` can read the records of that team. Only a System Manager creates, retries, or deletes a record.
