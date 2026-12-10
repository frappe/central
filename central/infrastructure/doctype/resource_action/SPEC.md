# Resource actions

## Purpose

Resource Action owns the durable intent and outcome of server creation, resize, start, stop, restart, and termination. Virtual Machine is the server record. Its observed fields hold the last state a region reported. An action is not proof of the server's current state.

```text
Customer -> authorized service -> Resource Action -> queued integration worker
                                      |                      |
                                saved configuration       Atlas tenant API
                                      |                      |
                                accepted quote       regional VM identity
                                      |                      |
                                 Subscription <--- Virtual Machine record
```

## Request contract

The server APIs accept a Team, region, display name, image offering, regional image ID, and request key. A preset request adds a plan. A composed request adds a profile and resource quantities. Guest hostname, public IPv6, firewall, and SSH keys are separate inputs. A request selects saved [Team SSH Keys](../team_ssh_key/SPEC.md) in `ssh_key_ids` or pastes public keys in `ssh_keys`, not both. Keys are optional for every image. Each list can contain at most 20 keys, and each pasted key can contain at most 16,384 characters. A `snapshot` input replaces the offering and image with the source of the snapshot.

Central checks the capability, current image selector, image availability, plan eligibility, resource sizes, and billing policy before saving the action. It locks the Team while reserving budget. Pending requests count toward the trial server limit (Trial Servers Limit on the Trials tab of Central Settings, default 3, counted per owner for free trial sites) and the paid spending limit. A server can use from 0.1 through 32 virtual CPUs, in whole millicores. Atlas applies a fraction of a vCPU as a CPU quota. Memory and disk must resolve to positive whole MiB values. The disk must fit the image.

The request key is unique within a Team. Reusing it with identical inputs returns the same action. Reusing it with changed inputs fails. The saved configuration contains the accepted shape, image identity, currency, and billing cycle. The reserved rate becomes the opening subscription price even if the catalog changes while the request waits.

A trial creation records its Product in a read-only link field as well as its saved site configuration. Onboarding filters this field to resume the selected product before a Site exists. The `record_trial_action_product` patch copies products from existing trial payloads.

A repeat under a new key is also answered with the saved action, when the same requester sent the same settings and no region has returned a VM identity yet. Central saves the request before it calls a region, so a lost reply leaves the record while the caller keeps nothing. A request that already holds a VM identity never matches, so a deliberate second server is still a second record. The request digest covers the settings only, not the key.

API routes remain thin. `central/server_models.py` defines input and saved-configuration models. `central/resource_actions.py` owns intake: creation policy and command authorization. `central/integrations/resource_actions.py` owns dispatch, recovery and completion. `central/integrations/servers.py` holds the plain Atlas server calls. Billing catalog modules own purchase and repricing policy. Remote calls and observed-state writes belong to `central/integrations/`. Resource Action queues every server and trial-site operation after the request transaction commits.

## Console API

| Operation | Method and inputs | Capability | Result |
|---|---|---|---|
| List the fleet | `GET central.api.servers.registry(team)` | `server:view` | Servers include `region`. Sites include their machine region. Unfinished creations are returned separately. |
| Read one server | `GET central.api.servers.server_overview(team, resource_id)` | `server:view` | The server contains its `region`; `region_details` contains its display name, provider, and country code. |
| Create a preset server | `POST central.api.servers.create_server(team, region, title, request_key, plan, offering, image_id, ...)` | `server:create` | A queued Action Status. |
| Create a custom server | `POST central.api.servers.create_composed_server(team, region, title, request_key, includes, sub_category, offering, image_id, ...)` | `server:create` | A queued Action Status. |
| Start, stop, or restart | `POST central.api.servers.<action>_server(team, resource_id)` | `server:power` | A queued Action Status. |
| Resize | `POST central.api.servers.resize_server(team, resource_id, plan or includes, ...)` | `server:resize` | A queued Action Status and subscription identity. |
| Terminate | `POST central.api.servers.terminate_server(team, resource_id, take_snapshot)` | `server:terminate`; also `server:snapshot` when requested | A queued Action Status. |
| Read progress | `GET central.api.servers.action_status(name)` | `server:view` on the action's Team | Current Action Status. |
| Retry a failed creation | `POST central.api.servers.retry_action(name)` | `server:create` on the action's Team | The same action returned to Queued. |

Action Status contains `action`, `status`, `resource_id`, `title`, and an optional customer-safe error. Mutations are asynchronous. A successful HTTP response means Central saved the operation, not that the region completed it. The caller reads progress from the action or the fleet. The action's Team is the ownership boundary for both the route and direct document access.

## State and recovery

| State | Meaning and next action |
|---|---|
| Queued | Intent is saved. The worker rechecks the requester's capability before dispatch. |
| Dispatching | The dispatch marker is committed before the remote mutation. A replacement worker must not send it again. |
| Sent | Atlas accepted the request and Central saved its VM identity. Local finalization or observation can be retried. |
| In Progress | A scoped read has not confirmed the target state. |
| Uncertain | The mutation may have succeeded and the region could not be reached to find out. A creation is looked up again on the next sweep. |
| Succeeded | A scoped read confirmed the target state, or termination returned a scoped not-found response. |
| Failed | A definite rejection or observed failure is recorded. The record retains the error and any accepted VM identity. |
| Timed Out | A power, restart, or terminate command did not reach its goal within 10 minutes of dispatch. A creation never times out, and elapsed time never permits a repeated create. |

The worker saves the remote VM identity before billing or local finalization. A local failure retains that identity and a readable error. Recovery retries local finalization and regional reads. It does not repeat the create call. A resize saves its absolute target before dispatch. Recovery observes the current shape before it sends another resize, and billing changes only after the observed shape matches the target. A rerun starts a server that is not running, because an earlier run can stop after the resize and before the start. A plan change that keeps the shape does not call Atlas, so a stopped server stays stopped. A Sent resize only retries billing. A resize of a server that Atlas no longer has fails with `RESOURCE_GONE`. While a resize waits for a power change, it reads Atlas again up to 3 times (`POWER_READ_RETRIES`) before it stops the run. An Atlas state report for a server with a pending resize queues the resize again, so a run that stopped continues within seconds. A resize does not hold the server row lock while it calls Atlas, so the state report does not wait.

The recovery job runs every minute. It selects actions that have not finished for 3 minutes, and a pending resize or a failed read after 15 seconds (`SOON_RETRY_SECONDS`), because both are safe to run again. Redis and database locks serialize workers. A dispatch job and its Redis lock share one timeout: 20 minutes, or 35 minutes for a resize, which waits for a stop and a start. So a second worker cannot start while the first still works. Only a resize and a terminate with a final snapshot run on the long queue, because they hold a worker while they wait for a power change. Every other action sends one request, reads the result, and returns, so it runs on the short queue and does not wait behind long batch jobs, such as the trial site closes that the daily trial job queues. Customer retries cannot change an existing action's payload. A power, resize, or terminate request cannot start while another action is pending for the same server. `ResourceAction.get_pending` owns this rule: it returns the pending action when the request repeats it, and refuses a different one. `ResourceAction.queue` saves every new action, and `ResourceAction.is_allowed` rechecks the requester before dispatch against the one `ACTION_CAPABILITIES` map. `ResourceAction.fail` records an Atlas or validation error: an uncertain reply becomes Uncertain and any other error becomes Failed. `ResourceAction.finish` settles a create or a command from the observed server status and `GOAL_STATUS`.

A creation the region never answered settles itself. Central stamps its action ID into the guest metadata of every create, so it asks the region what that request built. The region lists newest first, and the search stops at the first machine older than the dispatch. Central reads every page of the tenant's servers, 100 at a time (`SERVER_PAGE_SIZE`), so it also finds a machine on a later page. A machine counts only when its tenant, image and action marker all match, so another request's machine is never adopted.

| Search result | Outcome |
|---|---|
| A matching machine | Central records its identity and the creation carries on. |
| No matching machine | The creation failed and nothing was built. The customer can send it again. |
| The region could not be reached | Nothing is decided. The request stays open for the next sweep. |

Only a search that completed can report that nothing was built, so an unreachable region never turns into a false failure. **Check Progress** queues another safe check and enforces permissions on the server.

**Cancel Request** fails an action that is still Queued, with the `ACTION_CANCELLED` error. Central has not sent it, so the server does not change, and the queued job finds a finished action and returns. It needs write permission on Resource Action, so only an operator can use it. It takes the row lock that the worker takes before it leaves Queued, so a cancel and a dispatch cannot both happen. A terminate that already stopped the server for its final snapshot cannot be cancelled. The team gets the usual notice for a failed action.

## Retry

A failed creation is sent again on its own record, through `retry`. The record already holds the validated configuration, the request key and the accepted quote, so nothing about the request changes and no second record opens.

| Condition | Result |
|---|---|
| A creation that failed or timed out, with no VM identity | The record returns to Queued and dispatches again. |
| Any record that already holds a VM identity | Refused. That identity is the region's receipt, and a second dispatch would build a second server. |
| A creation that is still running, including one waiting on a lookup | Refused. **Check Progress** is the safe read for a request in flight. |
| Start, stop, restart, and terminate | Refused. These are repeated from the server, which opens a fresh record. |

A retry requires `server:create` and re-checks the plan, the trial limit and the team's remaining spending headroom, because a failed request holds no reserved budget. The reserved rate itself does not change.

## Pilot and Ubuntu

A Pilot creation needs the Pilot signing key. Without it, the action fails before Central issues a credential or calls the region. A Pilot creation issues one credential before dispatch. `get_bootstrap_metadata` in `central/integrations/pilot.py` mints it and builds two guest metadata values. `pilot-central` holds the Central configuration. `pilot-common-config` holds the region's Datum endpoint as `{"telemetry": {"endpoint": ...}}`. Pilot merges it into `common_config.toml` at bootstrap. It holds no token: a Datum token names the Atlas VM, which does not exist yet, so Pilot fetches its token from `datum_token` after Atlas binds the VM. It is optional: a failure leaves the value out and records a diagnostic. Atlas receives `pilot-central` with the Central endpoint, bearer token, public-key endpoint, audience ID, and the signing key set itself. The keys travel with the credential so the Pilot's first token needs no fetch, and a boot before Central is reachable still verifies. Central stores the token hash, not its plaintext, and keeps credentials outside the saved request payload and customer status. A creation that fails before the region accepts a machine revokes this credential. An Uncertain creation keeps it until a completed search settles the request.

An accepted Pilot VM is linked to its credential during local finalization. Its management gateway is `https://admin-vm-<label>.<Region.proxy_domain>`, which `Region.get_vm_gateway_url` builds. A running VM does not prove that Pilot or a site is ready. See [Trial sites](../site/SPEC.md) for site readiness and signup.

Every image receives its selected SSH keys and guest hostname. Ubuntu does not receive a Pilot credential or wait for a site.

## Idle sleep

A trial server sleeps after the idle time on Central Settings, which is 10 minutes by default. Customer traffic wakes it. Zero minutes keeps trial servers awake.

A paid server sleeps only when its owner turns sleep on. See [compute settings](../../../../spec/INTEGRATIONS.md#compute-settings). The resize off a trial plan ends trial sleep. Atlas takes the idle timeout on its own while the server runs, so ending sleep never stops it.

## Errors and permissions

Customer status uses one response shape: `action`, `status`, `resource_id`, `title`, and an optional structured `error`. Errors include a stable code, message, remediation, and retry indication. Network loss after mutation is an unknown outcome. A failed read never means the VM was deleted.

The action keeps the full traceback of its latest regional or unexpected local failure, without local variables, in its `diagnostic` field. The same traceback also goes to Error Log, which Frappe clears after its retention period. The action keeps the customer-safe error envelope apart from the diagnostic. Customer responses state what happened, the effect on the request, and the next safe action. They never include service names, configuration values, or operator diagnostics.

The request digest, Pilot credential, and diagnostic use permission level 1 for System Manager. This boundary is required because a Central User can read an authorized Resource Action through the standard document API even when that user has no Desk access.

Creation requires `server:create`. Start, stop, and restart require `server:power`. Resize requires `server:resize`. Termination requires `server:terminate`. A terminate with `take_snapshot` also requires `server:snapshot`, and it destroys the server only after its final snapshot is Available. See [VM snapshots](../vm_snapshot/SPEC.md#terminate-with-a-snapshot). Customer status reads require `server:view` for the owning Team. Customers cannot insert or edit Resource Action documents directly. Query conditions and document permissions enforce the same Team boundary.

A scoped not-found response records the server as terminated, applies the billing cancellation hook, and revokes that server's Pilot credentials. A response for a different VM or tenant is rejected without recording anything.

## Console and limits

The console selects region, offering, exact build, and compatible plan. It keeps no copy of the request: `central.api.servers.registry` returns the team's unfinished creations, and the form picks up the one this user started. A page reload, a second tab and a lost reply all reach the same record instead of starting another. Switching Teams clears the visible action and ignores late responses from the previous Team.

Resize uses the same action flow. `central.api.servers.resize_server` validates the target and inserts the action. The integration grows a disk online when CPU and memory stay the same. When CPU or memory changes, it stops the VM and sends the full CPU, memory, and disk target. A sleeping VM is started first on both paths. The sleep times stay. Deep sleep and coma go off first when the new size is past the offload limit, and all sleep goes off on a resize off a trial plan. The integration starts the VM, records the observed shape, and then asks billing to reprice. A billing failure leaves the action at Sent, so recovery can finish the local change without repeating a confirmed remote resize.

## Console resize selection

The resize dialog separates CPU and memory from storage. Keep my disk uses the current disk with the selected CPU and memory. A smaller compute preset is allowed because the disk stays the same. Increase storage too uses the preset's disk or the custom storage control. Presets with less disk than the current server are disabled in this mode. Changing to this mode clears an incompatible selection. Custom storage starts at the current disk size and cannot shrink it.

Every preset card shows its effective storage and price. A retained disk beyond the preset allowance adds the extra storage at the current disk rate. A missing required rate or a price above the spending limit prevents submission. The final summary shows the target CPU, memory, storage, price, and power effect. CPU or memory changes require a restart on a running server. A storage increase alone does not. A stopped server starts after a resize. Central validates the target before it queues the action. A failure to load resize options shows an error and a Retry button. Submission stays unavailable until the options load.

The catalog returns `included_transfer_gb` from Central Settings. Every server includes the same monthly transfer. The console shows the value once below the plans and uses it as the network limit on the server overview. The console does not read a plan's Transfer row. Central does not meter or bill transfer.

The catalog returns `spend_limit_enforced` with the available budget. Staging trials are exempt from the spending limit. The console preserves this exemption when it checks the price including retained storage.

## Validation

The focused suites are `test_resource_actions`, `test_resource_action_migration`, `test_atlas_sync`, `test_server_observation`, `test_server_resize`, `test_pilot_credential_delivery`, `test_atlas_errors`, and the billing create, trial, and resize tests.
