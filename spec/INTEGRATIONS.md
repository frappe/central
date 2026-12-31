# Integrations with Atlas, Pilot, and Cargo

## Purpose

Central owns identity, Team capabilities, catalog policy, and billing. Atlas owns regional images, virtual machines, placement, and proxy routing. Pilot owns the benches and sites inside a server. Cargo builds the prepared images.

Central reaches each service through `central/integrations/`. Team authorization follows [IAM](IAM.md) and [Capabilities](../CAPABILITIES.md).

## Who owns what?

```text
Customer -> Central Team -> trial VM -> Pilot site
                |
Central: permissions, product choice, operation record, domain claim
                |
                +-> Atlas: VM creation, placement, power, sleep, host migration
                +-> Regional proxy: applied hostname routes
                +-> Pilot: site/admin rename, site configuration, certificates
                +-> Cargo: regional storage lifecycle and bucket operations

Atlas/Cargo report -> central.api.state_delivery.receive -> scoped state update
Central repair scan -> same state update
```

Central does not issue certificates, edit guest nginx, transfer VM disks, or select Metal hosts. All remote calls stay under `central/integrations/`.

Central owns authorization and the customer-visible result. It verifies that a requested domain belongs to the caller before it changes a regional route.

The customer Team owns the trial before and after a paid upgrade. A Team can own several VMs with the same network tenant ID.

## Regional authentication

Region stores the direct regional URL and numeric region ID, alongside its geography and display identity. Central signs a short-lived token for that region. Each request carries the Team tenant ID in `X-Tenant-ID`. Atlas verifies the token and enforces the tenant boundary. Each request also carries the Central trace ID in `X-Frappe-Request-Id`. Atlas uses it as its own trace ID, so a Central Error Log and the Atlas logs of the same work share one ID. Both need `monitor` on in the site config.

System images form a shared regional catalog. The tenant header identifies the authorized caller. It does not make those images Team-owned. Operator connection checks use the system tenant.

See [Regional configuration](../central/infrastructure/doctype/region/SPEC.md) for trust setup and connection checks.

## How are tenants and regional keys managed?

Allocate unique, immutable, unsigned 32-bit Team tenant IDs through a persistent sequence. Reserve tenant zero for infrastructure. Preserve verified existing mappings and reject ambiguous data.

Do not reuse committed tenant IDs. Backfill before you enforce constraints. Test concurrent allocation and the actual migration order.

Store regional VM references with their Region. A VM name alone is not globally unique. Do not change existing Central resource IDs without need.

Central owns image offering presentation and matching tags. Central fetches regional System image builds from Atlas on demand. See [Image offerings](../central/infrastructure/doctype/image_offering/SPEC.md).

The Atlas image response exposes tags, architecture, availability, and disk size. Declare and test software resource requirements at the image builder. Do not duplicate regional builds or copy runtime metadata into Central by hand.

A matching size permits a warm start but does not guarantee that the selected host has the warm artifact. Cold startup must stay usable.

Regional tokens use Ed25519 keys with a `central:` key identifier. Atlas tokens carry `iss=central`, `aud=atlas-admin:<region ID>`, `scope=*`, and `tenant=*`. See [SSO](SSO.md) for every token type.

The client supplies `X-Tenant-ID` from the authorized Team. Never accept a customer-supplied tenant header as authority.

Publish keys before use and verify consumer acceptance. Serialize first-use key creation. Restrict key changes to operators.

A public key-set read must not rotate keys. Keep private keys and bootstrap credentials out of customer responses.

Region is the single owner of regional identity and connection configuration.

## Image contract

Central fetches available System images when the customer selects a region and Image Offering. An offering contains presentation fields, allowed flows, and required tags. It does not store regional builds.

Atlas must return the following fields with each build:

| Field | Central use |
|---|---|
| ID, title, tags, and architecture | Identify and describe the selected build. |
| Enabled flag and availability state | Show only usable builds. |
| Root filesystem size in MiB | Reject plans whose disk cannot hold the image. |

Cargo's current Pilot image contains `default-bench` and `site.local`. Server and signup flows use that image layout. Ubuntu uses a base image. SSH keys are optional. See [Image Offering](../central/infrastructure/doctype/image_offering/SPEC.md) for selectors and pagination.

Server creation has three network options. Central sends an option to Atlas only when the customer selects it:

| Option | Atlas create field |
| --- | --- |
| Public IPv4 | `public_ipv4: "auto"`. Refused when the region has no IPv4 price. |
| Public IPv6 | `public_ipv6: "auto"` |
| Firewall | `firewall.enabled: true` with the rules below |

Each option has a flag in Central Settings > Feature Flags > Networking: Enable Public IPv4, Enable Public IPv6, and Enable Firewall. Each flag is off by default. When a flag is off, the New server page hides that option, and Central refuses a creation request that selects it.

Every creation sends `ipv4_internet_access: true`, so a new server reaches sites that have only IPv4 addresses, such as GitHub, without a public IPv4. Atlas has the same default, but Central sends the value so that a change of the Atlas default does not change new servers. The customer can turn it off later on the Networking tab.

Every creation also sends the disk IOPS, disk throughput, and private and public network throughput from Central Settings > Servers > Server Limits. A change applies to servers created after it.

Every new server gets the default rules in [Firewall](#firewall): inbound all traffic from the private network, ICMP, and TCP ports 22, 80, and 443, and all outbound traffic. The option only sets `firewall.enabled`. A disabled firewall permits all traffic and keeps the rules for when the customer turns it on.

A creation request can carry `user_data` of up to 16 KiB, which is also the Atlas limit. Central sends it to Atlas unchanged as `guest.user_data`, and cloud-init in the guest runs it on first boot. A caller uses it to set up a server without signing in after creation. Central saves it on the Resource Action with the other creation inputs, so it must not hold a long-lived secret.

Atlas reports the guest public IPv6 as a `/128` prefix. Central stores the address without the prefix length in `public_ipv6`, and stores `public_ipv4` as reported. See [Public addresses](#public-addresses) for changes after creation. The overview shows `ssh root@<address>` for every image and uses the IPv6 address first. See [Team SSH Key](../central/infrastructure/doctype/team_ssh_key/SPEC.md) for selected keys and rotation.

A member with `server:console` can open the web console of a running server of any image. In the server actions, Web console opens a submenu with two modes. Central sends the selected mode to Atlas through `POST /virtual-machines/{id}/actions/console-token`.

| Mode | Session | Password |
| --- | --- | --- |
| `ssh` | A new shell as `root`. Atlas adds a temporary key for the session and removes it when the session ends. The guest SSH service must run. | Not necessary. |
| `tty` | The shared serial console. It replays recent boot output and stays open across a restart. Use it when SSH does not respond. | Necessary. The guest shows a login prompt. |

`open_console(team, resource_id, mode)` accepts only `ssh` or `tty`. Central does not change the mode. If Atlas refuses an `ssh` token, the member sees a message that tells them to open the serial console. Central returns the `console_url` from the Atlas reply unchanged. It opens the region's public console, `https://atlas-console.<region domain>/#<token>`, which stays reachable when Atlas is behind a VPN. The dashboard asks for a new token each time a member opens the console from the overview or the server actions, because Atlas spends the token on first use. It opens the URL in a popup window. The console page isolates itself from other pages, so a second request opens another window with its own session. The token expires after 30 seconds and stays in the URL fragment, so the browser does not send it to a server.

## Firewall

The Networking tab of a server shows its firewall. A member with `server:network` can change it.

| Change | What Central sends | Confirmation |
| --- | --- | --- |
| Turn the firewall on or off | `enabled`, plus default rules when enabling an empty firewall | When it opens every port, or blocks SSH or all outbound traffic |
| Apply changes | `inbound` and `outbound` only | When the saved rules block SSH or all outbound traffic on an enabled firewall |
| Apply rulesets | `enabled: true` with the merged rules of the selected rulesets | When the merged rules block the private network, SSH, or all outbound traffic |

Rule edits stay in the browser until the customer selects Apply changes. Each direction is a table with the columns Service, Port and Allowed from or Allowed to. Removing a rule takes it out of the table at once. Undo, or Cmd+Z on macOS and Ctrl+Z elsewhere, restores the draft one step at a time. Quick edits to one rule count as one step. In a text field and in a dialog, the shortcut keeps its normal text behavior. A footer below the rules always shows the number of unsaved changes or the reason Apply changes is blocked, with Undo, Discard and Apply changes. Discard restores the saved lists. An unchanged background observation does not replace a pending draft. If the saved rules change, Apply changes is blocked until the customer discards the draft to load the latest saved rules. The built-in rule sets Web server, SSH only, and Private only are in the Apply ruleset dialog and fill the rule lists for review before applying. Enabling a firewall with no saved rules allows SSH, HTTP, HTTPS and all outgoing connections.

Each row selects a service and has one field for its addresses. The field shows each address as a removable chip and has a list of named sources: Any IPv4, Any IPv6, Frappe Cloud network (`fdaa::/16`), Your VPN devices (`fdac::/16`), each WireGuard VPN device, and the addresses that other rules in the same direction use. A name shows its range on hover. A typed IP address or canonical CIDR range is added with Enter, or when the field loses focus. A single IP becomes a one-address range. Incomplete rules show guidance and cannot be applied. Invalid entries show a field error. An empty TCP or UDP port means all ports for that protocol. Custom ports stay editable when their value matches a preset service port. Central validates the complete change before sending it to Atlas.

`update_server_firewall` takes a list of servers and returns an error or `null` for each one. Central validates the change first: protocol `any`, `tcp`, `udp`, or `icmp`; ports only for TCP and UDP, as one port or one ascending range; address ranges in canonical CIDR form; and each rule only once.

Central sends the change through `PATCH /virtual-machines/{id}/network`. Atlas replaces each firewall field it gets and keeps the others. Central sends exactly the customer's rules and adds none of its own, so the dashboard shows every rule that Atlas enforces. A new server starts with these inbound rules, which the customer can remove:

| Rule | Why |
| --- | --- |
| All traffic from `fdaa::/16` | The regional proxy and the team's other servers reach a machine over the mesh, and an enabled firewall filters mesh traffic too. The web console does not need it, because Atlas opens the console inside the machine's network namespace. |
| ICMP from anywhere | IPv6 neighbour discovery and path MTU need it. |
| TCP 22, 80, and 443 from anywhere | SSH, HTTP, and HTTPS. |

A WireGuard VPN device reaches a server only through a rule that allows its address in `fdac::/16`. Central used to add all traffic from `fdac::/16` to every server and hide it. The patch `remove_wireguard_device_firewall_rule` queues a background job that reads each live server from Atlas and removes the `fdac::/16` rule when the server has it. The job is safe to run again: `central.integrations.servers.remove_legacy_device_rules`.

Atlas checks at most 50 address ranges across all rules. The PATCH reply does not hold the firewall, so Central reads the VM again. Every read stores `is_firewall_enabled` and the customer's rules in `firewall_rules`. A server that Central has not read since this field was added shows its firewall after the next reconcile, which runs every 10 minutes.

### Firewall rulesets

A `Firewall Ruleset` holds named inbound and outbound rules for one Team. Members manage rulesets in Settings > Firewall rulesets. A member needs team-wide `server:network` to create, change, or delete a ruleset, because a ruleset changes every server that uses it.

A server can use more than one ruleset. `Virtual Machine.firewall_rulesets` lists them. Central merges their rules, keeps each rule once, and sends the result as the firewall of the server. Central refuses a selection that holds more than 50 address ranges together.

| Operation | Behavior |
| --- | --- |
| `set_server_firewall_rulesets(team, resource_id, rulesets)` | Sends the merged rules with `enabled: true`, then saves the list on the server. An empty list removes every ruleset and the server keeps the rules as its own. |
| Change the rules of a ruleset | A background job sends the merged rules again to each server that uses the ruleset. A server that fails is named in `last_sync_error`, and Desk has a Sync Servers button to send again. |
| `update_server_firewall` with rule lists | Refused while the server uses a ruleset. The firewall state can still change. |
| Delete a ruleset | Refused while a server uses it. |

The Apply ruleset dialog shows the merged rules before it applies them, with the ruleset each rule comes from. It names a rule that a wider rule already covers, a sensitive service that is open to anyone, and a ruleset that adds no rule.

## Public addresses

A member with `server:network` on a server can attach or detach its public IPv4 and IPv6 addresses, and turn IPv4 internet access on or off, from the Networking tab.

| Operation | Atlas request | Notes |
| --- | --- | --- |
| Attach | `PUT /virtual-machines/{id}/public-ipv{4,6}` with `{"public_ip": "auto"}` | Atlas picks an address from the region's pool. For IPv4, Central first turns on IPv4 internet access, because Atlas requires it. |
| Detach | `DELETE /virtual-machines/{id}/public-ipv{4,6}` | The address goes back to the pool. The customer cannot get it back. |
| IPv4 internet access | `PATCH /virtual-machines/{id}/network` with `ipv4_internet_access` | Stays on while the server has a public IPv4. |

Atlas applies an attach or detach after it replies. Central waits up to 30 seconds for Atlas to report the change, then reads the server. A slower change appears on the next reconcile. Central does not use reserved addresses yet, so an address always belongs to one server.

A public IPv4 is billed for each UTC day the server held it at a moment its subscription had an open billing period. Central keeps one Usage Segment each time a report attaches or releases an address, and the recount writes the billed days from the segments and the subscription's billing periods. The month bills the address count of each day divided by the days in the month, at the current Catalog Rate of the `public-ipv4` metered plan for the team's currency, optionally per region. The starter rates are INR 170 and USD 2 per month. Central refuses to attach an IPv4, or to create a server with one, in a region without a rate. A trial server's address is free until the trial converts. IPv6 is free. See the billing [architecture](../central/billing/ARCHITECTURE.md) for the details.

## WireGuard gateway

A region with **WireGuard Gateway** on serves customer devices at `https://wireguard.<region zone>`. Central signs a token with audience `atlas-wg-gateway:<region ID>` and scope `peers:read peers:update`, with no tenant claim. Each device is the Team `tenant_id` and a client ID. See [WireGuard Device](../central/infrastructure/doctype/wireguard_device/SPEC.md).

| Operation | Request | Notes |
| --- | --- | --- |
| Add a device | `POST /v1/peers` | Central retries once on HTTP 503. HTTP 409 means the key is in use. |
| Remove a device | `DELETE /v1/peers` | A missing device is not an error, so the retry job is safe. |
| Restore a region | `GET /v1/peers`, then `PUT /v1/peers` | Operator action on Region. Never retried by itself. |
| Server access | `PATCH /virtual-machines/{id}/network` with `wireguard_gateway_access` | Needs `server:network`. Off by default. |

## Compute settings

Atlas owns the sleep and CPU burst settings of a VM. Central stores no copy. **Compute Settings** on the Virtual Machine form reads them from `GET /virtual-machines/{id}` and sends only the changed fields to `POST /virtual-machines/{id}/actions/resize`. Atlas takes these fields in any VM state, except while it moves the VM to another host. A customer server that sleeps answers its first request late.

The server owner changes only `sleep_after_idle_seconds`, on the **Settings** tab of the server. Only internal teams, which have **Is Internal** set on their Billing Profile, get this section, until a sleeping server costs customers less. Both routes refuse other teams. `central.api.servers.get_idle_sleep` needs `server:view`. `central.api.servers.set_idle_sleep` needs `server:resize`, and refuses an open free trial. It takes zero, or 5 minutes to 24 hours. Zero also turns deep sleep and coma off. Deep sleep, coma, and CPU burst stay in Desk.

| Field | Atlas field | Effect |
| --- | --- | --- |
| Sleep After Idle (seconds) | `sleep_after_idle_seconds` | Saves memory and stops the VM after this idle time. The next request wakes it. |
| Deep Sleep After Idle (seconds) | `deep_sleep_after_idle_seconds` | Moves the saved memory to object storage. |
| Coma After Idle (seconds) | `coma_after_idle_seconds` | Also moves the disk to object storage. It must be longer than deep sleep. |
| Burstable | `is_burstable` | Lets the VM use CPU above its baseline. Off clears the baseline and the window. |
| Baseline CPU (millicores) | `baseline_cpu_millicores` | CPU the VM can always use. Zero uses 20% of its CPU. |
| Sliding Window (minutes) | `sliding_window_minutes` | How far back Atlas measures average CPU use. Zero uses 60. |

Zero turns a setting off. Atlas refuses deep sleep and coma on a VM with more than 4 GiB of memory or 50 GiB of disk. Desk makes these two fields read-only on a larger server. Atlas explains sleep in [Sleepy VMs](https://github.com/frappe/atlas/blob/develop/docs/compute/sleepy-vms.md).

A resize keeps the sleep settings, because Atlas keeps every field that a resize leaves out. When the new size is past the offload limit, Central first turns deep sleep and coma off, because Atlas refuses that size while they are set. A resize off a trial plan turns all three sleep settings off.

### Usage alerts

Pilot owns the usage alert limits of a server and Central stores no copy. The **Settings** tab of the server reads them from `GET /api/v1/settings` and sends only the changed values to `PATCH /api/v1/settings`, in the `resource_limits` object. Each value is a whole percentage from 1 to 95, or 0 to turn that alert off. Central refuses a higher value, because an alert above 95 percent leaves no time to act. Pilot turns each alert on at 90 percent by default, also on older hosts. A value outside that range, a value that is not a whole number, or an unknown key is refused before Central calls Pilot.

| Field | Pilot key | Alert |
|---|---|---|
| CPU % | `cpu_usage_limit` | CPU use stays above this percentage. |
| Memory % | `memory_usage_limit` | Memory use stays above this percentage. |
| Disk % | `disk_space_limit` | Disk use stays above this percentage. |

`central.api.servers.get_usage_alert_limits` needs `server:view`. `central.api.servers.set_usage_alert_limits` needs `server:resize`. Both routes resolve the server from the team and the resource id.

### Limits on a server's replies

A customer controls the server that Pilot runs on, so Central reads each reply within a size limit and a total time limit. `send_limited_request` in `central/integrations/limited_request.py` owns this. Use it for every request to a host that a customer controls. The size counts after decompression. The total time covers the headers and the body. The function never follows a redirect, so a token reaches only the host that Central named.

| Request | Largest reply | Total time | Reason |
|---|---|---|---|
| Pilot Admin API | 5 MiB | 60 seconds | A page of 5000 log lines or query rows is 1 to 2 MiB with normal lines. Other replies are below 200 KiB. |
| Site login | 5 MiB | 120 seconds | A cold Frappe process can need most of this time. |
| Pilot health check | Only the status | 3 seconds | The body has no use. |
| Site ping | 4 KiB | 3 seconds | The answer is about 20 bytes. |
| Pre-authorize check of a custom domain | 1 KiB | 10 seconds for all addresses | The answer is one hostname. |

A larger reply raises `ReplyTooLarge` and a slower one raises `requests.ReadTimeout`. To read a long log, ask for fewer lines. The download of a trial's backup file is a stream with no size or total time limit, because Central passes it to the browser and does not keep it.

### Events that a Pilot reports

A Pilot reports alerts through `central.notification.api.report_pilot_event`. The Team and the server come from its credential. The same event for the same `reference_name` makes one notification in 60 minutes, unless another event about that reference came between. An event without a `reference_name` is about the server. Each credential can send 60 events in an hour, and Central refuses more with HTTP 429. So a burst always tells the Team about its first alerts. Pilot sends a refused site or resource alert again on its next check, unless its webhook or mail accepted it.

## Termination protection

A member with `server:terminate` can turn termination protection on or off with the lock button in the server header, or in Desk with **Server > Turn On Termination Protection** on the Virtual Machine form. Central sends `PATCH /virtual-machines/{id}/termination-protection` and stores the `is_termination_protected` value that Atlas returns on the Virtual Machine. Atlas does not report this value in a VM read, so the stored value changes only through this request. Central refuses a terminate request for a protected server before it queues a Resource Action, and Atlas also refuses to delete a protected VM.

## Server operation contract

Central stores each authorized operation in Resource Action before dispatch. Atlas receives one create or power request. Central saves the accepted VM identity before local finalization. A lost mutation response remains uncertain and must not trigger another remote mutation.

Scoped regional reads confirm VM state and repair interrupted local finalization. A failed read does not prove deletion. A scoped not-found response confirms deletion and triggers local credential and billing cleanup. It must carry Atlas's own error code `not_found`, because a proxy or a wrong address also answers 404.

Central builds the automatic management address itself. The regional proxy decodes a VM's mesh address from its hostname label, so Central encodes the same label from the observed mesh address and the region's proxy domain. The tenant API does not publish the regional zone, so an operator sets `proxy_domain` on [Region](../central/infrastructure/doctype/region/SPEC.md). A management address alone does not prove Pilot readiness. Pilot creation also receives credential-bound `pilot-central` metadata and `pilot-common-config` metadata with the telemetry settings when the region has a telemetry host. When Central Settings has a **Common Site Config**, every server also gets it as `pilot-common-site-config`, which Pilot merges into `sites/common_site_config.json` at bootstrap, such as an app's relay URL. The customer can read it, so it holds nothing Central keeps from them (a trial's Grove key is the customer's own credential). Every Pilot server's `pilot-common-site-config` also holds `fc_team`, the server's Team, so Frappe's Pulse telemetry on each site files its events under that Team. When the region links an enabled **FrappeMail Service**, Central takes a ready mailbox from that service's pool, records it as a **User Mail Account** for the creation, and adds its SMTP settings to `pilot-common-site-config`: the SMTP server on port 587 with STARTTLS or port 465 with SSL/TLS, the mailbox as login and sender, and `always_use_account_email_id_as_sender`. Pilot and every site then send mail through it. The password belongs to that one server. An empty pool fails the creation. A job every 5 minutes fills the pool to the service's minimum with send-only mailboxes, named `notifications-<hash>@<domain>`. It adds at most 50 in one run. Central removes a server's mailbox when the server is terminated. Central creates and deletes mailboxes through Mailroom's tenant API. See [Mailroom mailboxes](#mailroom-mailboxes). Atlas refuses guest metadata with more than 16 entries or more than 48 KiB as compact JSON, and the region's host refuses a key longer than 128 bytes. `AtlasClient.create_vm` refuses the same metadata before it calls Atlas, because Atlas saves a draft machine before the host rejects a key.

When the region has a **Max Storage Bundle Size** above 0, Central creates a Cargo bucket for each new Pilot server, named `<tenant>-<region>-<server>`, and caps it at that size in GiB through the Cargo quota API. Central sends the bucket key as the `[s3]` section of `pilot-config`, which Pilot merges into `bench.toml` and uses for backups. Cargo enforces the quota. A failure to create the bucket fails the creation. When a creation fails before it gets a server, Central deletes its bucket. A retry first deletes a bucket that an earlier attempt left. A team's own bucket takes the name the team gives it, and Central refuses a name in the `<tenant>-<region>-` shape, so a team bucket never takes a server's bucket name. The bucket outlives the server, but its key does not. Central replaces the key when the server is terminated, when its billing is paused and when an operator suspends the Team, and the new key stays in Cargo. The Virtual Machine shows this in **Backup Key State**: `Replacing` until Cargo answers, then `Replaced`. A job makes the calls, so Cargo cannot hold up a termination, and a failure stays in **Backup Key Error**. Central keeps no key ID, so it reads the ID from a URL that Cargo signs. When the Team is Active, billing is not paused and the server runs, Central replaces the key once more and writes it with `PATCH /api/v1/settings` on the server's Pilot, if Pilot still uses that bucket. A job repeats each unfinished change every 10 minutes. A server that moves to a plan without storage keeps its bucket and key, and `bundled_buckets` bills all that the bucket holds. Once the server is terminated, a member with `server:snapshot` browses, downloads and deletes its files through `central.api.server_backups`. Central keeps no bucket key, for a server's backup bucket or a team's own bucket. `BucketInteractions` asks Cargo's `get_signed_url` to sign each S3 request, Cargo Settings decide which operations it signs and for how long, and Central makes the list and delete requests itself. Central refuses a signed URL that is not at the bucket's own endpoint. Only download and upload URLs reach the browser. A team sees its bucket's secret once, when the bucket is made or its key is rotated.

Pilot creation includes the requesting user's email as `letsencrypt.email` in `pilot-common-config`. Pilot saves it in `common_config.toml` for certificate requests. Central reads the user from `Resource Action.requested_by`, not from the dispatch worker session. This setting is sent even when telemetry is unavailable. A request with no user email leaves the setting unset. This applies to new VMs; existing VMs keep their current setting.

A free-trial creation also gets a Grove key when AI Settings keeps a pool of them for its product (a **Trial Products** row with a pool size above 0). Central mints each product's pool ahead, every 5 minutes, under the fixed Grove Team `Central Trial`, which an operator makes at Grove first, in the geography AI Settings names and, when the product's row names one, in that Model Group on top of the team's catalog; each key is capped for its life at **Trial Key Cap** and carries no expiry at Grove: Central revokes it **Revokes Automatically After** days after its assignment, or sooner when its server is terminated. Each key is an **AI Trial Key** record that holds the secret; the record's id is the key's title at Grove. The creation takes the oldest ready key of its product, records the creation on it, and adds it to `pilot-common-site-config` as `ai_keys`: the key's gateway URL and secret, the entry Pilot writes for a team's own keys. A paid creation gets no key. A creation that finds the pool empty mints its own key, with a 10 second timeout, unless **Pause Key Assignment** is on; **Pause Pool Refill** does not stop it. A mint Grove refuses does not fail the creation: the trial starts without AI, and the Error Log names the creation's Resource Action. Central revokes the key at Grove when the creation fails, when the server is terminated and when AI Settings' **Revokes Automatically After** days have passed since the key was assigned, and tries a refused revoke again every hour. When the trial converts, Central hands the key to the team at Grove in the background: the same secret, now the team's, titled by the site, out of the product's group and without the trial's expiry, so the server's config keeps working and the team finds the key in its dashboard (AI is turned on for the team first; every conversion path has a payment method). The record goes Converting, then Converted. While it is Converting the team creates no key (`create_api_key` refuses and the dashboard says why), so none takes the key count, the spend-limit room or the title the hand-over needs. A hand-over Grove refuses or cannot hear is tried again every hour and given up after three attempts as Conversion Failed, said on the record and the Site with Grove's last answer (the record's **Last Error**, kept from any failed hand-over or revoke until one lands); the key is then revoked like any trial key's (the record's **Revoked** box ticks once Grove has it; its status keeps the failure) and the team creates its own key, told once by the `ai_key_handover_failed` notification that the old one will stop working. A trial's end stops its server and leaves its key, so an operator's **Extend Trial** of an ended trial starts it with the key it still holds. The gateway closes the key's books at the push that moves it, so what the trial spent stays Central Trial's and what follows is the team's.

An operator can give a trial key a new secret, also after its trial converted. Central asks Grove for it (`grove.api.keys.rotate_key`) under the team that holds the key, keeps it on the AI Trial Key record, and then writes `ai_keys` again with `PATCH /api/v1/settings/common-site-config` on the server's Pilot, because Pilot reads `pilot-common-site-config` only at bootstrap. Grove sends the secret once, so Central saves it before the write to Pilot. Central writes only to a running server. It does not wake a sleeping server and does not start a stopped server: the job that runs every 5 minutes writes the secret after the server runs again. A terminated server gets no write. A key in the pool has no server, so its rotation ends at Grove. Central gives no trial a pool key while its rotation is under way, and tries the rotation again every hour until Grove answers. The secret of a converted key stays on the record only until the server has it, and Central then removes it. Before Central rotates a converted key, it reads the keys of the team (`grove.api.usage.figures`), because the team can revoke the key at Grove: Central does not rotate a key that is not active there. A revoke comes first: a key that Central revokes drops its rotation.

See [Resource Action](../central/infrastructure/doctype/resource_action/SPEC.md) for states, authorization, recovery, accepted quotes, and customer responses.

## Mailroom mailboxes

A FrappeMail Service connects to one Mail Tenant on [Mailroom](https://github.com/frappe/mailroom), the app that runs the mail servers. Central authenticates each call with `Authorization: Tenant <id>:<secret>` and reaches only the domains and accounts of that tenant. The client is `central/integrations/mailroom.py`, and the contract is the [Mailroom API](https://github.com/frappe/mailroom/tree/develop/docs/api).

| Call | When Central makes it |
|---|---|
| `tenant.ping` | On **Refresh SMTP Server**, and on insert when **SMTP Server** is empty. Central takes the SMTP server from `mail_hostname`. |
| `mail.domains.get_domain` | When the URL, tenant, secret, or domain changes. The save fails unless the tenant holds the domain and the domain is enabled and verified. Central also makes this call after a deletion that finds no account. |
| `mail.accounts.create_account` | For each mailbox that the pool needs. Central creates it with `disable_receiving` and with the password that it stores on the User Mail Account. |
| `mail.accounts.delete_account` | When a mailbox is removed. |

Mailroom does not name an SMTP port. **SMTP Port** is 587 by default, and an operator can set 465.

Mailroom gives the same 404 for an account that does not exist and for an account of another tenant. Central records the mailbox as Deleted only when its tenant still holds the mailbox domain. Otherwise the mailbox keeps its status, Central writes an Error Log, and the 5-minute job tries again. This prevents a wrong tenant from hiding a mailbox that can still send mail.

Do these checks on the Mail Tenant in Mailroom:

- The tenant holds the domain of each mailbox that the service already has.
- **Allowed IP Addresses** is empty or includes the outbound address of Central.
- **Max Accounts** covers the assigned mailboxes and the pool minimum.
- **Default Send Limit** is sufficient for one server. Each new mailbox gets this daily recipient limit.

Central and other clients of the tenant use the same secret. **Rotate Secret** in Mailroom, and **Rotate Mail Secret** in Suite Cloud when Suite Cloud manages the tenant, stop the old secret at once. After a rotation, enter the new secret on the FrappeMail Service.

A service without credentials creates and removes no mailboxes, and each failure writes an Error Log. Servers can still take its ready mailboxes.

## Mailroom mail service

Central offers mail to a Team through the same Mailroom. A Team turns mail on in a mail region, and Central creates one Mail Tenant for that Team and mail region. Mail regions belong to Mailroom and are not Central Regions. See [Team Mail Tenant](../central/services/doctype/team_mail_tenant/SPEC.md) for the record, its states, and the Desk actions.

Central uses two credentials, with two clients in `central/integrations/mailroom.py`:

| Client | Authorization | Reaches |
|---|---|---|
| `MailroomControlClient` | `token <key>:<secret>` of a Mailroom user that has only the **Mailroom Client** role. **Mail Settings** holds the URL and this key. | The client API: the mail regions, and the Mail Tenants that this user created. It cannot read what a tenant holds. |
| `MailroomTenantClient` | `Tenant <id>:<secret>`. Each Team Mail Tenant holds its own secret. | The tenant API: the domains, accounts, and credentials of that one tenant. |

| Call | When Central makes it |
|---|---|
| `client.list_mail_regions` | When a Team opens the Mail page or turns mail on. The answer is the list of mail regions that the console offers: each mail region with an enabled, active cluster. Central keeps the answer for 10 minutes. |
| `client.tenants.create_tenant` | When a Team turns mail on in a mail region, and on each retry of a setup that did not finish. The `reference` is the name of the Team Mail Tenant, so a repeat returns the same tenant with a new secret. Central sends no `limits`, so Mailroom gives the tenant the limits of a new tenant and raises them as the tenant ages. Central sends the `client_type` `Frappe Cloud`, which Mailroom's operators see on the tenant. |
| `client.tenants.suspend_tenant`, `resume_tenant` | When an operator suspends or resumes the Team, or uses the Desk action on one tenant. |
| `client.tenants.archive_tenant` | When a Team turns mail off, with `delete_data`. Mailroom then deletes the data of the tenant. |
| `client.tenants.get_tenant` | Before Central closes a Pending record, with the record name as the `reference`. A setup call that got no answer can leave a tenant at Mailroom, and Central archives that tenant too. |
| `client.tenants.rotate_secret` | On **Rotate Secret** in Desk. |
| `tenant.ping` | To read the limits and the usage of a tenant, and before a Team turns mail off. |
| `tenant.update_tenant_profile` | When a member sets the daily send limit or the storage limit that a new account starts with. |
| `tenant.get_mail_activity` | To show the mail that the tenant sent and received on each day. |
| `mail.domains.*`, `mail.accounts.*` | When a member reads or changes a domain, an account, an alias, an app password, or an API key on the Mail page. |

Central does not store domains, accounts, or credentials. Each route in `central/services/api/mail.py` checks `mail:view` or `mail:manage`, finds the Team's tenant, and calls Mailroom as that tenant. A tenant of another Team is not found.

An account has no password. Central sends none when it creates the account, so no person can sign in with one. A person signs in to a mail client with an app password, and an app uses an API key. Central returns the secret of a new credential one time and does not store it.

A daily send limit is the largest number of recipients that an account can send to in one UTC day. The Team pays for the mail that it sends, so a member with `mail:manage` selects the limit of each account and the default for new accounts. Mailroom lists the values that a limit can take as `limits.send_limits` in the tenant profile, and its mail server enforces the limit. Central stores no limit of an account. Mailroom holds a ceiling for each tenant, its **Max Daily Send Limit**: `send_limits` are the values up to the ceiling, and Mailroom refuses a higher limit. The ceiling of a new tenant is low, and Mailroom raises it as the tenant ages.

A storage limit is the disk quota of an account in GB. A tenant can have a total disk quota, `limits.max_disk_gb` in the tenant profile, that its accounts share. Then each account must have a storage limit, and the limits together cannot be more than the total. Mailroom enforces this and reports the sum as `usage.allocated_disk_gb`. Only the Mailroom client or a Mailroom operator can set the total. Central does not set it: Mailroom gives a new tenant a total and raises it as the tenant ages, and an operator changes the limits of one tenant on its Mail Tenant in Mailroom. A member with `mail:manage` sets the storage limit that a new account starts with, `limits.default_disk_quota_gb`.

Mailroom puts a tenant of a region that it does not serve on its default cluster and does not report this. Central refuses to turn mail on in a mail region that `list_mail_regions` does not return.

A refusal that Mailroom writes for the person who made the request, such as a domain that is not verified or an address that is taken, reaches the customer with the text from Mailroom. For every other failure, Central writes an Error Log and tells the customer that mail is not available.

A suspended tenant keeps its data. Mailroom refuses its API calls at once. A Mailroom job then stops its mail on the mail server: its accounts cannot sign in or send, and mail that is sent to them bounces. Mailroom repeats a job that fails. Central does not see the result of the job, so **Suspended** in Central does not prove that the mail has stopped. To confirm it, an operator reads **Status on Cluster** on the Mail Tenant in Mailroom. A resume works in the same way. If Mailroom does not accept the call, the call fails and the tenant keeps its status in Central. The operator sees the error and repeats the action.

## How does a site prove its team to an outside service?

An app on a site, such as Raven, asks Central for a token through Pilot's Central proxy: `central.api.pilot.get_team_identity_token(audience)`. Pilot's credential names the team, so a site cannot get a token for another team.

`get_team_identity_token` returns a token that Central signs with its Pilot key. The token is valid for 5 minutes. Central stores no account and no secret for the outside service.

| Claim | Value |
|---|---|
| `iss` | Central's issuer URL |
| `aud` | The service URL that the site gave as `audience` |
| `sub` | The team, such as `TEAM-00042` |
| `team_name` | The team's name |
| `scope` | `team-identity` |
| `hosts` | The hostnames of the team's sites on the Pilot's server: each site's own address and its active Site Domain records. Empty when the credential has no server. |

The service gets Central's public keys from `central.api.jwks.get_jwks` and verifies the signature, `iss`, `aud`, `exp` and `scope`. Then the service decides what access the team gets, for example a team account and its API keys. The Pilot credential names the team and its server, so a site cannot get a token for another team or for a hostname that the team does not serve. A service uses `hosts` to accept a site's hostname as the team's. A Pilot refuses a `team-identity` token as a login token.

## Who may change billing from in-app cloud?

A site's Cloud Settings shows a Billing panel. It calls `central.billing.api.billing_api` through Pilot's Central proxy, and the Pilot credential fixes the team and the server. Frappe shows Cloud Settings only to site users with the System Manager role, so every System Manager on the server's sites can change the plan, the payment methods and the billing profile. Give System Manager on a site only to people who may manage its billing.

Two **In-App Cloud Billing** checkboxes control this: one on the Team, for every server, and one on each Virtual Machine. Both are on by default, and both must be on. Turn off the one on the Virtual Machine when someone else, such as a partner, pays for that server. Then `get_billing_summary` returns only `managed_by`, the paying team's name, and the panel shows who manages billing. Every other in-app billing call refuses. This includes `subscribe_service` and `get_credit_balance`. A credential with no linked server is refused too. The other metered-service calls, `list_service_plans`, `get_service_subscription`, `check_service_allowance` and `report_usage`, do not depend on this checkbox, so a service that the team already uses keeps working.

A team member with `billing:manage` changes it with the **In-app cloud billing** switch on the server's **Settings** tab in the dashboard. The switch shows only for a server with an active Pilot credential, and `server_overview` returns its value as `allow_in_app_billing`. An operator changes it with the **Enable In-App Cloud Billing** or **Disable In-App Cloud Billing** action on the Virtual Machine form. Both call `central.api.servers.set_in_app_billing`, which needs `billing:manage` on the team. The team's switch is on the **Team** tab of the dashboard settings. It calls `central.api.teams.set_in_app_billing`, which needs a team-wide `billing:manage` grant, and `my_teams` returns its value. While it is off, the server's switch shows off and cannot change. An operator changes it with the **Enable In-App Cloud Billing** or **Disable In-App Cloud Billing** action on an Active Team.

## How does a Pilot read private GitHub repositories?

Central owns one GitHub App, set on the GitHub tab of Central Settings. Pilot grants and push-to-deploy use the same App. The App private key and secrets stay in Central. A Pilot gets only a token for one repository, with `contents: read`, that expires in about an hour. Only a deploy asks GitHub for `statuses: write`, to show its status on a commit, and for `deployments: write`, to record a live deploy in the `production` environment. GitHub then shows the app's domain in the repository's Deployments section.

**Enable Push to Deploy** in Central Settings controls push-to-deploy. It is off by default. While it is off, no one can connect a repository to deploy, and a push queues no deploy. Deployed apps keep running. Pilot grants do not depend on it. Do not clear the App ID to stop deploys: that disables every Pilot grant too.

A `GitHub Installation` is the only record of a team's access to one installation of the App. It holds the installation ID and its status. A `GitHub Connection` (a Pilot's grant) and a `Deploy App` link to it and read the installation ID from it.

```text
Pilot ── start_connection ──> Central ── authorize, install ──> GitHub
  ^                             │ user with server:console picks repositories
  └──── repository_token ───────┘ GitHub Connection (grant)
```

1. Pilot calls `central.api.integrations.github.start_connection(return_url)` with its credential and gets a link to `/dashboard/github/connect/<attempt>`. The attempt lives in Redis for 1 hour after the last activity. The `return_url` lives 24 hours, so an expired link still leads back to the server.
2. The first user who opens the link must hold `server:console` on the Pilot's server. The attempt binds to that user. The OAuth `state` and a PKCE verifier bind the GitHub callback to the attempt and the user's session.
3. The user authorizes or installs the App, then selects repositories in one or more accounts. The user must be a GitHub admin of each one. `complete_connection` links the team's `GitHub Installation` and saves one `GitHub Connection` per Pilot credential and installation, with the numeric GitHub ID of the user. An account sent with no repositories loses its grant.
4. Pilot calls `status`, `repositories` and `repository_token(repository)` with its credential. Each grant change increases the connection `version`. Central refuses a token when the grant changed while GitHub minted it. `status` also returns `reconnect`: for each account that someone must connect again, the `account`, the `reason`, and `reconnect_before`, the last day of a grant that still works, or null.
5. The signed GitHub webhook `central.api.integrations.github.webhook` keeps the `GitHub Installation` in step with GitHub. A removed installation becomes Disabled: its Pilot grants and its deploy apps are disabled, and each must connect again. A suspended installation becomes Suspended: its Pilot grants are disabled, and its deploy apps pause. When GitHub unsuspends it, it becomes Active and its deploy apps resume, but each Pilot must connect again. A suspended installation cannot be linked again. The webhook also removes repositories the installation lost from the grants, updates the name of a renamed repository, and sends a `push` to push-to-deploy. The App must subscribe to the `repository` and `push` events. `disconnect` disables the Pilot's grants. Issued tokens stay valid until they expire.

A grant holds only while the person who made it can write to the repository on GitHub. Before Central asks for a repository token, it reads the login of the recorded GitHub ID (`GET /user/{account_id}`) and the permission of that login (`GET /repos/{owner}/{repo}/collaborators/{username}/permission`), with an installation token that has only `metadata: read`. A daily job asks the same for every grant.

| GitHub's answer | Effect |
| --- | --- |
| `admin` or `write`. GitHub reports maintain as `write`, and a custom role as its base permission. | The Pilot gets the token. |
| `read` or `none`, or the GitHub account does not exist. | Central removes that repository from the grant and notifies the team. The other repositories stay. |
| No answer, a rate limit, an error, or an unclear answer. | Central refuses this token. The grant does not change. |

The check adds 3 GitHub calls to a token request. Each one waits at most 2 seconds to connect and 3 seconds for an answer, because a Pilot waits 10 seconds for Central. A Pilot process keeps a token until 10 minutes before it expires, so it does not ask on each update.

The daily job, `github_connection/daily_checks.py`, runs one background job per installation, also when several teams use the installation. A job checks at most 400 repositories, those checked longest ago first, so it makes at most 801 calls. GitHub allows 900 a minute and at least 5,000 an hour for each installation. The job stops when GitHub limits its calls or is down.

A grant with no recorded GitHub ID works for 14 days, until **Reconnect Before**. The daily job emails the team at the start and again 3 days before the end, then disables the grant. A new connection records the ID and clears the date.

The App needs one callback URL, `central.api.integrations.github.oauth_callback` on Central's issuer URL (`central_url()`). The callback sends the state of a deploy attempt to push-to-deploy, and every other state to the Pilot connection. "Create GitHub App" in Central Settings creates the App from a manifest and fills the GitHub tab. A new App ID disables every `GitHub Installation`, so each Pilot and each deploy must connect GitHub again.

## How does the trial flow work?

1. Authenticate the customer and resolve the Team.
2. Validate the trial limit, approved image, size, region, and existing eligibility.
3. Persist the request and its unique customer request key.
4. Issue and store a VM-specific Pilot credential and audience.
5. Call Atlas with the image, size, sleep policy, and `pilot-central` metadata.
6. Store the returned VM reference and automatic site and admin names.
7. Observe the VM and verify bounded Pilot and site readiness.
8. Record the site already present in the prepared image.
9. Return the site login through the dashboard.

Metadata contains `central_endpoint`, `central_auth_token`, `jwks_url`, `jwks_audience_id`, and `initial_jwks_cache`. Do not put customer credentials into the shared image. An operator can replace `central_auth_token` on an existing server, see [Pilot credentials](../central/infrastructure/doctype/pilot_credential/SPEC.md).

`pilot-central-address` holds the host name of Central and its public IPv4 addresses, such as `{"host": "central.example.com", "ipv4": ["203.0.113.10"]}`. A new server can start before its DNS works. The domain provider in the image asks DNS first and uses these addresses only when DNS gives no answer, so a change of the address needs no update of old servers. Central finds the addresses in DNS and caches them for 1 hour. It leaves the value out when DNS gives no answer.

A VM running event can finish VM provisioning. It cannot prove that the site is ready for login. Keep VM state and site readiness separate.

Persist the request before remote work and enqueue after commit. A recovery sweep finds requests lost between commit and enqueue.

Central request deduplication does not make Atlas creation safe to repeat after a network timeout. Keep uncertain acceptance as an explicit state. Resolve an uncertain create through a verified lookup or operator recovery. Do not send a second create automatically without an upstream idempotency contract.

Bind credentials to the known VM. Revoke unused credentials after confirmed provisioning failure and bound credentials after confirmed deletion.

Do not disable eligibility, Team authorization, size validation, or trial-abuse checks.

## How do server creation and lifecycle work?

Trial, Pilot-server, and plain-Ubuntu creation use the same authorized Atlas adapter. Each flow has an explicit readiness rule.

| Resource | Configuration | Completion |
|---|---|---|
| Trial | Prepared Pilot image, one existing site, metadata credential, approved idle timeout. | VM accepted, Pilot ready, site reachable, and site login succeeds. |
| Pilot server | Cargo Pilot image with its prepared bench and site, plus metadata credential. | VM is ready and Central can open the correct Pilot admin. |
| Plain Ubuntu | Approved Ubuntu image, allowed size, hostname, and SSH keys. | Atlas confirms the requested running state and the agreed access configuration. No Pilot or Site record is required. |
| App server | Cargo app image and user data from Cargo, built from the answers to the app's inputs. | Atlas confirms the requested running state. The service sets itself up at first boot. See [How is an app server created?](#how-is-an-app-server-created). |

Show Open Pilot only for a Pilot-managed resource. A plain Ubuntu VM must not fail because it has no Pilot process or site.

Do not expose privileged VM creation or system tenant zero to customers.

Idle sleep is on for a trial server. Other servers sleep only when the owner turns sleep on.

Record each operation separately from observed state and show a useful error on failure.

An explicit stop sets the desired state to stopped. It is different from idle sleep, where desired state stays running. Customer traffic must not undo an explicit stop.

A restart completes when the region accepts it and Central then reads the server as Running. The host stores the restart before Atlas replies, and the region never reports a state other than running during a restart. A failed restart shows as an error on the server, which Central records as Failed.

Opening Pilot uses a short-lived audience-bound token and the automatic admin name. Deny another Team's access.

A System Manager has five more actions on the Virtual Machine form in Desk. Central records **Open Bench as Administrator**, **Revoke Pilot Access** and a changed **Compute Settings** as a Comment on the server.

| Action | Effect |
| --- | --- |
| **Open Bench as Administrator** | Opens the bench with the same one-click token, for a Running server with a gateway. |
| **Revoke Pilot Access** | Revokes every Pilot Credential of the server, so its Pilot can no longer reach Central. |
| **Retry Admin Domain** | Asks Pilot again for the admin hostname, when the server shows an admin domain error. |
| **Web Console** | Opens an SSH session or the serial console (TTY) of a Running server, through `open_console`. |
| **Compute Settings** | Reads and changes the sleep and CPU burst settings of a live server. See [compute settings](#compute-settings). |

Pilot links back to its server in the console with `/dashboard/servers?pilot=<jwks_audience_id>&action=<action>`. The action is `overview` or `resize`; any other value opens the overview. A resize link opens the dialog only when the server can take a change and the user may resize it. The server list returns each server's active audience as `pilot_audience`, and the console matches the link against it. When the active Team does not hold that server, the console shows the server list and a message. On a fresh page, the link waits for the first server list load before it looks for the server.

Display supported network and SSH information for a plain Ubuntu server. Do not imply that a private mesh address is publicly reachable.

Delete only after the customer confirms the action. Confirm remote absence, revoke any Pilot credential, and preserve existing billing cancellation behavior.

## How is an app server created?

An app is a fixed service, such as Redis or MariaDB, that a region's Cargo builds into an Atlas image tagged `purpose: one-click`. The **Apps** Image Offering lists these images.

1. The console lists the region's apps with `central.api.images.list_apps`, and reads the inputs and minimum size of the selected one with `central.api.images.get_app_requirements`. Central gets both from Cargo.
2. `eligible_plans` shows only the plans with enough CPU, memory and disk for the app.
3. The customer sends the answers as `app_inputs`. Central refuses a plan below the app's minimum size, refuses customer user data, checks each answer against the app's inputs, and writes the answers as cloud-init user data to `/etc/one-click/inputs.env`. A blank answer is left out, and the server makes the value itself.
4. The server boots from the image. Its first-boot script sets up the service and keeps the settings, including generated passwords, in `/etc/one-click/app.env` on the server.

Cargo also returns the app's `documentation` link, from the `documentation` field of its template. Central keeps it only when it is an `https://` address. The console links to it in the app picker, and Central saves it with the app name on the `Virtual Machine` as `documentation_url` and `application`, so the server page shows **Getting started**. A server restored from a snapshot has neither.

An app server is a normal server after creation. Central does not route a name to it and does not open its ports. Without a public address, the service is reachable only on the region's private network. A server restored from a snapshot of an app server has no app requirements.

## What does creation depend on?

The current creation flow requires the Atlas VM API and automatic management hostname. Staging also needs current schema, key trust, a healthy host, available images, and wildcard DNS.

Central receives signed state reports at `central.api.state_delivery.receive`. See [Inbound webhooks](WEBHOOKS.md) for the contract. State reports supplement repair reads. They do not replace durable intent, and a callback is never the only recovery path. Resize uses the Atlas resize API, which moves a VM to another host when its host cannot fit the new size. When no host in the region can fit the new size, Atlas keeps the old size. Central then starts the server again if it was running, and fails the resize with `REGION_AT_CAPACITY`. Atlas does not stop a paused VM, so a CPU or memory resize starts a paused server first. A sleeping VM reports `stopped` but keeps its sleep checkpoint, so Central waits for a stop until Atlas reports no `sleep_state`. A VM in deep sleep or coma gets its memory or disk back from object storage first, so the stop can take minutes. A resize sets the target plan's CPU burst after the server starts again, because Atlas refuses the change while it moves the VM.

Central verifies domain ownership and owns the proxy route through [Site Domain](../central/infrastructure/doctype/site_domain/SPEC.md). The regional proxy terminates TLS for a regional name. For a custom domain, the proxy passes TLS to the VM, and Pilot holds the certificate. Central does not issue or store certificates.

## How does state delivery work?

Atlas uses Framework's Webhook DocType to send reports. Do not rebuild an Atlas event service or a generic message platform.

Atlas and Cargo both deliver to `central.api.state_delivery.receive`. `X-FC-Source` selects the handler. [Inbound webhooks](WEBHOOKS.md) is the contract.

### Atlas sender

Configure a Webhook on Virtual Machine State with `on_update`. Verify that it covers insertion and later saves in the deployed Framework revision.

The payload carries the event, the VM ID, the observed status, and `observed_at`. Do not serialize an entire document.

The state writer saves on each host report, even when the status is unchanged. Use a tested condition for first observation or status change to avoid continuous duplicate callbacks. Do not assume that editing a Webhook filters unchanged values.

The state row has no tenant, desired state, operation ID, or site readiness. Central resolves the Team through its stored Region and VM mapping.

A callback can arrive before Central stores the create response. Central drops it as `unknown server`, and a repair read records the state later. Do not create a Team or resource from untrusted callback fields. The callback must not assign a machine to a customer based on its name.

### Verification and ordering

Central verifies `X-Frappe-Webhook-Signature` with base64 HMAC-SHA256 over the exact raw request body. Each region has its own secret for each sender. A region identifier selects a candidate secret. It becomes trusted only after signature verification.

**Enroll Atlas** gives the region a new secret each time. Central accepts the new secret before it sends it to Atlas, and accepts the old one for 15 minutes after Atlas confirms the change. See [Region](../central/infrastructure/doctype/region/SPEC.md#operation).

Central validates the source, fields, status, and resource mapping. It rejects unknown senders and bad signatures uniformly.

Central orders Atlas reports by the region's `observed_at`, stored as `Virtual Machine.last_reported_at`. It ignores a report that is not newer, or that is more than 5 minutes ahead of Central's clock. A signature authenticates the body but does not prevent replay. Monotonic ordering prevents state regression.

Central does not persist a receipt and does not deduplicate by payload digest. A queued job holds the accepted report.

Do not run provisioning, billing, or remote calls in the HTTP receiver. Do not put bearer tokens, passwords, or private keys in payloads or delivery logs.

### Delivery limits and recovery

Framework queues after commit and records configured delivery retries. A process can still fail between commit and enqueue. Retries can also be exhausted.

Verify sender workers, scheduler, retry configuration, and Webhook Request Log on staging. A supported DocType is not proof of active delivery.

Webhooks give the normal prompt state update. A paginated scan of known Region and tenant assignments (`central.integrations.servers.reconcile`, every 10 minutes) repairs missed observations.

Use bounded detail checks for active operations and deletion. Do not poll every guest or replace the webhook with a high-frequency fleet loop.

Atlas sends `vm.state.deleted` when it deletes the Virtual Machine State row. This report never ends a server. Central reads the server through the correctly scoped Atlas API and ends it only when Atlas answers `not_found`.

A scoped `404` is also Atlas's response for another tenant's resource. Check the stored Region and tenant before you mark a known resource absent.

Fleet reads, detail reads, and webhook reports share one writer and freshness policy. Keep source observation time separate from local fetch time. An older callback or delayed read must not undo a newer result.

Follow all pages. An incomplete scan, timeout, or server error cannot prove deletion.

### Sleep

A state callback can report stopped when a VM sleeps. It does not carry the desired state.

Read Atlas detail when that difference matters. Do not mark sleep as customer shutdown, cancel a subscription, or report a failed deployment from the callback alone.

Routine synchronization must not call the guest. Signup readiness and user-requested actions may contact Pilot with bounded retries.

## How does Central register Cargo?

Central registers each region's Cargo after a health check. `cargo_connection.register_cargo` calls `CargoClient.configure_webhooks`, which sends Central's receiver URL, a fresh secret and the storage Service's `report_secret` when it is set. Central stores the secret in `Region.cargo_webhook_secret` and sets `cargo_status` to `Registered`. **Enroll Cargo** on the Region form runs this on demand. `register_pending_cargo` retries Draft regions every 10 minutes.

Cargo reports `service`, `status`, and `service_endpoint`. Central accepts only the [addresses where Cargo serves each service](WEBHOOKS.md#cargo-reports) in that region. Central records availability in Service Detail. Do not label a service healthy from a provisioning event.

## How do Central errors reach Beacon?

Each minute, Central sends its new Error Logs to the Datum of one region: the Region with **Central Telemetry Region** set. Only one Region can have it. Without it, Central sends nothing. Set it on the region where Central runs, so the telemetry does not cross regions. Central signs each request with a Datum token for resource `central` and keeps its place in the cache key `central:telemetry:error_log_cursor`. The telemetry host reports an `internal-` address on the WireGuard mesh, which Pilots use. Central is not on the mesh, so it sends to `https://telemetry-svc.<proxy_domain>` of that region, and only while the telemetry Service Detail is Available. Beacon reads the rule `beacon/rules/central-errors.sql` from this repository and alerts when one error repeats. Change the rule in the same pull request as the data that it reads.

## Which security logs does Central send to Datum?

The same job, `central.integrations.datum.publish_logs`, sends the records that Frappe and Central already write. `LOG_SOURCES` lists them. Each source keeps its own cursor. Each line has product `central`, service `security`, and the DocType as its source.

| Source | What it shows | Message |
|---|---|---|
| `activity_log` | Sign-ins, refused sign-ins, sign-outs, and a user who signs in as another user | `Login`, `Logout`, `Impersonate` |
| `activity_event` | Consoles, sign-in links, support sessions, members, and server actions | The event, such as `server.ssh_console_opened` |
| `access_log` | Exports, 20 minutes late, because Frappe writes these logs every 15 minutes | `Access Log` |
| `version` | Who changed which fields of a record in `WATCHED_DOCTYPES`, and the roles that a user got | `Version` |
| `deleted_document` | Who deleted a record in `WATCHED_DOCTYPES` | `Deleted Document` |
| `server_script` | New Server Scripts | `Server Script` |
| `user` | New accounts, and who made them. A `System User` was created with Desk access | `User` |

People show as their email, because the name of a User is a random ID. A refused sign-in shows `unknown` when the user does not exist, because people type passwords in that field. The values of a change stay in Central. Long tokens, such as session IDs, are masked in every attribute.

## How do the web requests of Central reach Datum?

The Datum agent on the machine that runs Central sends them. The agent is Vector, so it also sends while the workers of Central are stopped. Its lines have product `central` and source `file`, and stay in Datum for 30 days.

| Service | Read from | What it shows |
|---|---|---|
| `nginx` | `logs/nginx-access.log` | Each request that nginx passes to Central: `ip`, `method`, `path`, `status`, `host` and `seconds`. nginx writes no query string. |
| `frappe` | `logs/monitor.json.log` | Each API call and job: its method, `status`, duration, `exception` and `request_id`. An Error Log line of the same request has the same `request_id`. |
| `ssh` | The journal | Each SSH login on the machine |

Use the `ip` of the `nginx` lines. Frappe reads its own from a header that a client can set, so the agent does not send that one. The agent masks long values with a digit in a path, because they can be tokens, and leaves out successful health checks. It sends at most 20,000 web and API lines a minute, and keeps up to 256 MiB on disk when there are more or when Datum is down. `datum_agent_dropped_events_total` counts the lines that it loses.

`central/integrations/datum_agent/` has the configuration. To install the agent or to update it, install the `acl` package and run the script as root on the machine:

```bash
BENCH=/home/frappe/pilot/benches/central SITE=dashboard.frappe.io RESOURCE_ID=central-machine \
  bash /home/frappe/pilot/benches/central/apps/central/central/integrations/datum_agent/install.sh
```

`RESOURCE_ID` is the name of the machine in Datum. When the machine is an Atlas VM, use the name of its Virtual Machine in Atlas. It cannot be `central`, because Datum limits the requests of each resource and the app uses that one.

A timer, `datum-refresh-token.timer`, gets a new token from `get_machine_credential` each 12 hours, because a token lasts 2 days. When no lines arrive, run `systemctl status vector datum-refresh-token` and `journalctl -u vector --since "15 minutes ago"`. A `401` means that the token expired: run `systemctl start datum-refresh-token`.

## What does Central report to Datum?

Each minute, `central.integrations.metrics.publish_metrics` sends gauges to the same Datum. Each gauge is a count or an age, never a label for each record. All gauges of one collection share one timestamp, and the rules read only the newest collection, so a gauge that Central stops sending clears its alert.

| Gauge | Meaning |
| --- | --- |
| `central_requests{group,status_class}` | API requests since the last accepted push, by `central.api` module and status class. The `after_request` hook `count_request` counts them in Redis. The minute job reads and resets the counts, and puts them back when the push fails. |
| `central_signup_steps_last_hour{step,product}`, `central_signup_failed{product,site,error}` | The signup funnel of the last hour: new accounts (`verified`), trial sites `requested` and `ready`, every failed trial site (`failed_attempt`), and teams left without a trial (`failed`). A trial site is a Site create Resource Action. A team is left without a trial when its newest trial site failed more than 5 minutes ago and it has no later trial site that runs or succeeded. `central_signup_failed` names the newest failed trial site of the first 20 such teams. |
| `central_signup_setup_seconds{region,quantile}`, `central_signup_oldest_waiting_seconds{region}` | The median (`p50`) and the longest (`max`) time from a trial request to a ready site in the last hour, and the oldest trial request of the last day that has no ready site, did not fail, and whose server is not terminated. |
| `central_resource_action_oldest_open_seconds{region,resource_type,action}`, `central_resource_actions_finished_last_hour{...,status,requested_by}` | Open and finished Resource Actions. `requested_by` is `system` for an action that Central started on its own as Administrator, such as a dunning stop, and `customer` for every other action. |
| `central_payment_attempts_last_hour{gateway,status}`, `central_payment_last_capture_seconds{gateway}` | Payment Attempts and the newest capture. |
| `central_gateway_webhooks_unprocessed{gateway}`, `central_gateway_webhook_oldest_unprocessed_seconds{gateway}`, `central_gateway_webhooks_failed_last_hour{gateway}` | Webhook Events that wait or failed. |
| `central_billing_run_oldest_open_seconds`, `central_invoices_sync_failed` | The oldest Billing Run that did not complete and still has an invoice to issue or a team that failed to draft, and invoices that failed to sync to accounting. An invoice held for the customer's billing details does not keep a run open. |
| `central_card_setups_last_hour{gateway,method_type,outcome}`, `central_card_setup_failed{gateway,team,code}` | Card and UPI setups (Payment Methods) of the last hour: `started`, `succeeded`, `failed` and `expired`. Failed and expired count only setups that were never checked. A Cancelled setup is one that the team's next attempt replaced, so it is not counted. The first 20 failed ones are named with their decline or failure code. |
| `central_card_setup_unfinished_attempts{team}`, `central_card_setup_oldest_pending_seconds{gateway}` | Teams that started 2 or more setups in the last hour and finished none, and the oldest setup that is still Pending Validation. |
| `central_trial_conversions_blocked{reason}`, `central_trial_conversions_unmoved` | Active trials whose team has had an active card for 10 minutes, by Trial Error, and converted trials whose server still runs a trial plan. |
| `central_site_domains_failed_last_hour{route_type}`, `central_site_domain_oldest_pending_seconds{route_type}` | Proxy routes. |
| `central_vm_snapshots_failed_last_day{snapshot_type}`, `central_vm_snapshot_oldest_pending_seconds` | VM Snapshots. |
| `central_emails_failed_last_hour`, `central_email_oldest_unsent_seconds` | The Email Queue. An email with a later `send_after` waits from that time. |
| `central_job_queue_length{queue}`, `central_scheduled_job_late_seconds{job}` | Queues, and how late each scheduled Central job is. |
| `central_jobs_failed_last_hour{queue,method}`, `central_scheduled_job_runs_last_hour{job,status}` | Background jobs that failed in the last hour, read from the newest 100 entries of each queue's failed registry. A job that ran again under the same id and did not fail, or that Frappe refused in maintenance mode, does not count. Scheduler runs are counted by Scheduled Job Log status. |
| `central_resource_actions_finished_within_last_hour{region,resource_type,action,requested_by,le}`, `central_signup_ready_within_last_hour{region,le}` | Succeeded actions, and trial sites that became ready, within each latency bucket of 30, 60, 120, 300 and 600 seconds. The counts are cumulative: an action of 40 seconds counts in the 60, 120, 300 and 600 buckets. |
| `frappe_webhook_requests_last_day{webhook,status}` | Webhook Request Logs of the last day. `Exhausted` means Frappe gave up after its retries. |
| `*_failed_last_5_minutes`, `frappe_webhook_requests_exhausted_last_5_minutes` | The failures of the last 5 minutes for each failure count of the last hour or day, with the label that the rule groups by. `CentralMetrics.add_recent` counts them. A rule alerts on a count of the last hour or day only while this gauge is sent, so the alert resolves about 5 minutes after the last failure. |

The rules in `beacon/rules/` read these gauges, and the runbooks in `beacon/runbooks/` tell the responder what to do.

The SLOs in `beacon/services/` read the same data. All are global, so in Beacon set their Query Region to the Central Telemetry Region. Each SLO file holds its own target, so a target change needs no Central release.

| Service | Good | Target | Status page |
|---|---|---|---|
| `dashboard-api` | Requests that did not fail with 5xx | 99.9% | Shown |
| `server-actions` | Finished create, start, stop, restart and resize actions that succeeded | 99% | Shown |
| `server-action-latency` | Succeeded server actions that a customer requested, within their target: create, start and restart 60 s, stop 30 s, resize 120 s | 99% | Hidden |
| `signups` | Trial sites ready within 120 s of the request. A team left without a trial counts as bad. | 99% | Hidden |
| `scheduled-jobs` | Scheduler runs that completed | 99.9% | Hidden |

`billing` is a declared service with no query: a published incident in Beacon sets its status.

Three checks in `beacon/rules/` call Central from outside: `central-dashboard-unreachable.http`, `central-api-unreachable.http` and `central-certificate.tls`. They use `{central_url}` from Beacon Settings and have no region, so Beacon adds them turned off. In Beacon, set their Regions to the Central Telemetry Region and turn them on.

## How do rename, routes, and TLS work?

Central calls the Pilot Admin API for renames.

| Operation | Pilot endpoint |
|---|---|
| Rename site | `POST /api/v1/sites/<name>/actions/rename` with `new_name` and `keep_old_hostname`. |
| Rename admin domain | `POST /api/v1/settings/admin-domain` with `domain` and `tls`. |

Central stores the returned task ID. An accepted response is not completion. Central keeps the stable Site identity while the Pilot site name changes. Preserve an automatic management alias for recovery.

A Pilot registers its site and custom-domain routes through `central.api.pilot.register_domain` and removes them through `deregister_domain`. Central verifies DNS ownership and applies the proxy route through [Site Domain](../central/infrastructure/doctype/site_domain/SPEC.md).

| Name | Route owner | TLS owner |
|---|---|---|
| Automatic VM name | Proxy computes the VM address. No map write. | Proxy regional wildcard certificate. |
| Friendly regional name | Proxy site map. | Proxy regional wildcard certificate. |
| Customer domain | Proxy domain map to the VM. | Pilot on the VM. |

Atlas provisions the regional proxy and its wildcard certificate. The separate proxy control API applies map changes. Do not give a customer VM an unrestricted regional proxy token.

Wildcard or shared-proxy DNS resolution alone does not prove customer ownership. A domain-specific ownership check is required before a route can move between Teams.

The proxy forwards customer HTTPS as TLS with PROXY protocol v2 to VM port 443. Certificates and renewal stay in Pilot. Central stores the domain record, the operation result, and useful failure information.

## How does the investigator read and change a server?

The Central Investigator is a Flow agent for operators. It is defined in `central/investigator/agents.py` and uses the first enabled Flow Model. It follows the `server-support-guide`, `performance-inspection`, and `virtual-machine-investigation` skills in `skills/`.

| Layer | Read | Change | Contract |
| --- | --- | --- | --- |
| Central | `read_records`, `run_report` | `run_desk_action`, `call_central_api` | The permissions of the user. A change runs a whitelisted document method or a `central.api` method. |
| Pilot | `send_pilot_read_request`, `get_performance_snapshot`, `run_database_query` | `send_pilot_write_request` | Central mints the bench token for each call and attaches it. The agent never sees the token. |
| Insights | `run_region_dashboard_queries` | None | Runs the SQL of an Atlas workbook query on `Region.telemetry_data_source`. Only workbook queries, no free SQL. |
| Atlas | `start_region_investigation`, `get_region_investigation_status`, `get_region_investigation` | None | `POST /investigations` and `GET /investigations/<id>` with the operator client of the region. |

A session works on one server. `central/investigator/scope.py` owns this rule. The first Pilot call that the user approves sets the server, and the session keeps it.

| Call | Approval |
| --- | --- |
| The first Pilot call of the session | The user approves it. |
| A Pilot read of the server of the session | None. |
| A Pilot call to another server | The user approves each call. |
| `run_database_query`, or a `send_pilot_read_request` with a parameter that is not a fixed word or a small number | The user approves each call, on any server. |
| `read_records` before the first Pilot call | None, because the agent must find the server. |
| `read_records` after the first Pilot call | None with a filter that names the server or its team, or for `Region`. The user approves any other read. |
| `run_report` after the first Pilot call | The user approves each call, because a report can ignore a filter. |

A person answers these cards also in Auto mode, where a model approves other calls. In an Auto-approve session nobody answers a card, so the session reads only its first server and its own records, and Central refuses every call that needs approval. A session that started before a tool asked for approval cannot ask, so its Pilot calls are refused. Start a new session.

A confirmation prompt names the server title, its ID, and its team. The customer controls the server, so each Pilot result comes back as `{"notice", "server", "data"}`, and the notice tells the model that the data is untrusted. An error status comes back in the same form, as `{"error"}` in `data`.

A session starts read-only. A change needs these, in order:

1. The agent asks the user to switch the session to read-write, and the user approves the `switch_to_read_write` call. The switch lasts one hour.
2. The user approves each change call.

A session whose approval mode is not Ask cannot switch: in Auto a model approves its tool calls, and in Auto-approve, as in a Trigger session, nobody does. `central/investigator/access.py` refuses any change that terminates or destroys a resource, or that returns a login, a console, or a secret. The operator does these in Desk.

The agent can read any Pilot `GET` path except those in `PILOT_DENIED_READ_PATHS`, which return a credential, a login, or a backup file. Performance data (database, monitor, metrics, system, storage, and site monitoring) comes back exact, because a scrub changes numbers and query text. Other results are scrubbed. `run_database_query` runs one `SELECT`, `WITH`, `EXPLAIN`, `SHOW`, or `DESCRIBE` statement in a read-only transaction. A `SELECT` stops after 10 seconds. A read-only transaction does not stop DDL, so the tool refuses any other statement. `PILOT_DENIED_WRITE_PATHS` refuses code, credentials, setup, and SQL changes.

The `Central` and `Pilot` knowledge bases hold the Central documents and the Pilot documents from GitHub, including the generated `docs/admin-api-reference.md`. Each migrate reloads the changed documents. If the load fails, for example without GitHub access, the migrate prints the error and continues. To load them without a migrate:

```sh
pilot --site <site> execute central.investigator.knowledge.load_knowledge_bases
```

## How does Central create and list support tickets?

Central calls a Frappe Helpdesk site through `central/integrations/helpdesk.py`. Ticket policy lives in `central/support.py`. Central uses one service user on that site with the `Agent` role. That user also needs the `Agent Manager` role, because Central creates HD Customer and Contact rows. An operator sets the Helpdesk URL, the API key and the API secret in Central Settings under General > Helpdesk. Central stores the secret in a Password field.

A request to Helpdesk carries `Authorization: token <key>:<secret>`. Frappe reads the key, finds the service user and runs the request as that user. No customer session and no Central token reaches Helpdesk. The service user is the actor that Helpdesk records as `owner` and `modified_by`.

Central sends stock `HD Ticket` fields only. It does not change the Helpdesk schema or its forms. For support access, Central also reads the existing custom fields `custom_allow_database_access`, `custom_server_name`, and `custom_site_name`. A console ticket sets `custom_server_name`, and `custom_site_name` when the customer picked a site.

| Field | Value |
| --- | --- |
| `subject` | `[<Category> · <Topic>] <customer subject>` |
| `description` | The customer's escaped text, then a Context block with Team, User, Category, Topic, the Server and Site that the caller can view, and links to the Team and records in Central |
| `raised_by` | The caller's email |
| `customer` | The team id, such as `TEAM-00012` |
| `source` | `Portal` |

A critical issue is `Unreachable or down`, `Site setup or provisioning failed`, or `Payment method or failed charge`. A ticket for one of these is `Critical`, a priority that must exist in Helpdesk. Every other ticket gets the Helpdesk default priority. The client cannot set a priority.

Each Context block ends with an `Open in Central` line. It links the Team, and the Server or Site when the ticket names one, to the Desk record. An agent opens the record from the ticket. After Helpdesk creates the ticket, Central adds an agent note with a console link that names the team and the ticket. A Support Operator gets a support session from it, with the ticket in the reason, as described in [Support Sessions](IAM.md#support-sessions).

Each Central Team is one `HD Customer`, named by the team id, such as `TEAM-00012`. Helpdesk names a customer by its `customer_name`, so Central creates the customer once and reuses it. Central also writes the title `<team name> (<team id>)`, such as `Acme (TEAM-00012)`, to the HD Customer custom field `custom_display_name`. On the Helpdesk site, an operator adds that field with Customize Form, sets it as the Title Field, and turns on Show Title in Link Fields. A customer link then shows the title, and the ticket still stores the team id. A Helpdesk site without the field ignores the value. Every Active member of the team is a `Contact` of that customer, one Contact per member email. A member who holds `support:manage` in the team is a Customer Manager, with `is_manager` set to `1`. Every other member has `is_manager` set to `0`. Helpdesk grants and removes the `HD Customer` and `HD Customer Manager` roles from these rows itself, so Central writes only the rows.

Central writes the customer's contact table from the team's Active members. It does this in a background job when a team is created, or its members, status or name change. Before it opens a ticket, Central creates the customer only when Helpdesk does not have it. The job is deduplicated per team and runs after the commit. A System Manager or a Support Operator can also run the sync by hand with Sync to Helpdesk on the Team form. The sync creates only the Contacts that Helpdesk does not have, then replaces the customer's contact table with the full list. A member who leaves the team loses the customer role at the next sync.

Every ticket Central opens carries `customer` set to the team id. The Context block still starts with `<hr><p><strong>Context</strong><br>Team: <team><br>`, which names the team for an agent. A list request asks for the tickets of the team's customer where `status_category` is not `Resolved`. A member without `support:manage` gets only the tickets they raised, because Central adds a `raised_by` filter to the request. Related-ticket search uses the same rule. Helpdesk indexes `HD Ticket.customer`, so the list is one indexed filter and does not read descriptions. A ticket that waits on the customer is `Paused`, not `Resolved`, and stays in the list. When Helpdesk is unreachable, the list fails at once and does not try again.

The data patch `sync_helpdesk_customers` makes every existing Team a customer. It queues one sync per team, so a slow Helpdesk cannot time out the whole run, and each team that fails is logged by its own job. It then runs `central.support.assign_marked_tickets` on the long queue after the commit. That job reads the tickets that the service user owns and that have no customer, reads the team from the `Team:` line of each description, and sets the customer for each team that exists. A team whose ticket write fails is logged and does not stop the rest. Central reads the service user once with `frappe.auth.get_logged_user` and caches it for a day. The patch is safe to run again.

Before a customer opens a ticket, the console asks Helpdesk for up to 5 matching articles and up to 5 of the team's tickets. An operator turns on Show Help Articles in Central Settings under Helpdesk after the desk publishes articles. While it is off, the dialog opens on the contact form and does not search. Central first reads up to 500 of the team's ticket names by customer, then sends those names in a POST body to Helpdesk's search for the customer's query, so a match in the subject or in the thread counts. Central keeps only ticket and email rows. It drops agent comments, because Helpdesk returns them to an agent and Central reads Helpdesk as an agent. The ticket search accepts any status, because a resolved ticket can still answer the question. Central drops a search row that points to a ticket outside the team list. A failed search returns no tickets and never blocks ticket creation.

Central waits up to 3 seconds to connect and 5 seconds for a search or list answer, because a late answer is no use while the customer types. It waits up to 30 seconds for a new ticket. A user can open 10 tickets an hour and run 60 searches a minute.

Central logs each failed Helpdesk call once in the Error Log, with the status and the body. When Helpdesk cannot be reached, or answers 502, 503, or 504, the customer reads that support is unavailable. Any other refusal, or a reply that is not Frappe JSON, shows a generic message. An operator also sees the status and the start of the body.

A ticket row opens `<Helpdesk URL>/help/my-tickets/<ticket name>`. This is the Helpdesk customer portal, so the customer needs a Helpdesk account there. The portal opens a ticket for the person who raised it and for a Customer Manager of the team. A member with `support:manage` is a Customer Manager, so every ticket they list links to the portal. Helpdesk links the Contact to the Helpdesk user by email, so the link works from their first sign-in.

A member needs `support:view` in an Active team to open or list tickets. Owner, Admin, Billing, Developer and Viewer have it, and Viewer does not have `support:manage`. A member of a suspended team can create and list their own tickets without it, because a suspended team holds no grants and that member needs support to learn why the team was suspended. See [Capabilities](../CAPABILITIES.md). When Helpdesk is not configured, the console keeps the external Support Ticket URL and shows no in-app form.

### Helpdesk portal ticket form

A customer can also open a ticket in the Helpdesk portal. The portal's Server and Site fields ask Central for their options. The Site field is optional. Helpdesk calls `GET /api/method/central.api.support.get_portal_resources?email=<customer email>` with the API key of one Central user. An operator names that user in Central Settings under General > Helpdesk > **Helpdesk Caller**. Frappe refuses a Website User on these endpoints, so Central Settings accepts only a user with a role that has desk access or with a custom User Type. Only that user, a `System Manager` or a `Support Operator` can call the Helpdesk endpoints `get_portal_resources` and `request_site_access`. Only that user can call `record_site_access_consent`. Any other caller gets a permission error, a `Staff Viewer` too. When **Helpdesk Caller** is empty, Helpdesk cannot call Central and the portal fields show no options. `CentralSettings.require_helpdesk_caller` holds this check.

Central finds the enabled user with that email and reads the lists as that user, so the same grants as the console apply. Only teams where the user holds `support:view` are in the lists, because the console refuses a ticket in any other team. A member scoped to one server gets only that server and its sites. A terminated server, a site on it, and a deleted trial site are not in the lists.

```json
{
  "has_account": true,
  "servers": [
    {"label": "web-1 (Acme Retail)", "value": "server-2ap71e7ep6", "team": "TEAM-00042", "team_title": "Acme Retail", "plan": "Standard 4 GB", "can_allow_access": true}
  ],
  "sites": [
    {
      "label": "acme.par-2.fc.frappe.dev (Acme Retail)",
      "value": "site-1z15c03.par-2.fc.frappe.dev",
      "team": "TEAM-00042",
      "team_title": "Acme Retail",
      "server": "server-2ap71e7ep6",
      "plan": "Standard 4 GB",
      "console_url": "https://cloud.frappe.io/dashboard/servers/server-2ap71e7ep6?team=TEAM-00042",
      "can_allow_access": true
    }
  ]
}
```

| Field | Meaning |
|---|---|
| `label` | What the customer reads: the server title or the site's console address. The team title always follows in brackets, for example `shop.bom.frappe.cloud (Acme Retail)`, so the customer can tell a Frappe Cloud v2 entry from a v1 entry in the same list. |
| `value` | What the ticket stores: the server name or the site name. |
| `team`, `team_title` | The team that owns the server or site. |
| `server` | The site's server. |
| `plan` | The title of the server's plan, which the console shows for the server and its sites. |
| `console_url` | The console page that shows the site. The console has no page for one site, so this is the page of its server, opened on its team. |
| `can_allow_access` | Whether the user may allow support to access the server. On a site row, this is the site's server. It uses the approver rule of [IAM: Support Access](IAM.md#support-access), through `iam.is_support_access_approver`. A site that Central does not manage has no Administrator login, but its server access still uses this rule. |

`has_account` is `false` when no enabled user has the email, and both lists are then empty.

## How does support get access to a customer server?

Helpdesk server scripts call Central with the same **Helpdesk Caller** key that the portal ticket form uses. To check a consent, Central reads the ticket's `Version` rows in Helpdesk, so the Helpdesk user of Central's own API key must read `Version`, for example as a `System Manager` on Helpdesk. When Central cannot read them, it gives no access. The key cannot give access, because Central checks the ticket, and it cannot sign in to a site, because only a `Support Operator` or a `System Manager` can. Central then reads the ticket from Helpdesk with its own key. The rules and states are in [IAM: Support Access](IAM.md#support-access).

| When | Helpdesk calls | Body |
|---|---|---|
| A customer creates a ticket in the portal with **Allow Site Access: Yes** | `POST /api/method/central.api.support.record_site_access_consent` | `{"ticket": "<HD Ticket name>"}` |
| An agent asks for access on a ticket | `POST /api/method/central.api.support.request_site_access` | `{"ticket": "<name>", "reason": "<text>", "agent": "<agent email>"}` |

Both return `{"name", "status", "site", "access_allowed_till"}`. Central reads `owner`, `raised_by`, `customer`, `custom_allow_database_access`, `custom_server_name`, and `custom_site_name` from the ticket. `custom_server_name` holds the server name. `custom_site_name` holds the Central site name when the customer picked one. An older ticket without `custom_server_name` uses `custom_site_name` to find the server. After the customer answers, Central adds an internal comment for the agents through `HD Ticket.new_comment`. Helpdesk accepts it only from an agent, so the Central service user on Helpdesk must be an active agent.

## Validation

Run the shared contract tests before deployment. Complete the live journeys in [Staging validation](STAGING_VALIDATION.md) against the actual staging revisions. Mocked responses do not prove VM startup, Pilot login, SSH access, or webhook delivery.

## Rescue mode

The server Settings tab and the operator's Desk Rescue mode action read the two nullable rescue fields directly from Atlas. Central does not persist a rescue selection. Unknown state is not disabled state. Use Refresh status after boot; a successful power action alone does not confirm the boot image.

Changing the selection requires both `server:power` and `server:console` on the server, and the existing server-access restriction applies to trials. The selection takes effect at the next cold boot. Start or restart remains a separate action. Enabling rescue can wake a sleeping server. Repairs modify the original disk; take a snapshot first.

CPU or memory resizing is refused before power changes while rescue is selected or active. Disk-only growth remains available unless the VM is in rescue with idle shutdown configured: Central cannot complete its required idle-setting update in that state, so it refuses before growing the disk. Leave rescue and boot normally before that resize.

## Kernel

The server Settings tab shows the kernel that the server boots and lets a user boot another one. Central reads `kernel_id` and `architecture` from the Atlas VM, and lists the region's kernels for that architecture with `GET /kernels`. Central does not store the kernel.

Changing the kernel requires both `server:power` and `server:console` on the server, the same as rescue mode, and the free-trial server-access restriction applies. Central refuses a kernel that the region does not list for the server's architecture, and the kernel the server already boots. It then calls `POST /virtual-machines/{id}/actions/change-kernel`, and records a `server.kernel_changed` activity event with the old and new kernel titles.

Atlas restarts the server at once. The restart is a cold boot, so the server loses its memory state, and a sleeping server loses its sleep checkpoint. Atlas refuses the change while the server is stopped or rescue mode is enabled, so the console disables the action in those states. The guest needs the matching `linux-modules-<version>` package before the change, or it cannot load kernel modules. The dialog shows the commands that install this package and hold it with `apt-mark hold`, so that apt cleanup does not remove it. The version comes from the kernel title. When the title has no version, the dialog shows commands that use `uname -r` and that the user runs after the restart. When the Atlas reply is lost, Central does not retry. The user refreshes the page to see the kernel the server boots.
