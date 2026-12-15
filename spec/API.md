# Central API

## Purpose

This document describes the customer API of Central and how to read it.
The OpenAPI 3.1 document is generated from the code. No hand edit survives a regeneration.

## What is documented

The public API is opt in. An endpoint is public only when it carries the `@public_api` decorator from `central/utils/guards.py`, placed right under `@frappe.whitelist`. An API key can call only these endpoints, and the document lists only these endpoints. `API_GROUPS` in `central/api/openapi.py` gives each module the group name and description the reference shows. To publish an endpoint, add `@public_api` and regenerate the document. The generator fails when a marked function is not a logged-in endpoint that answers JSON, and `test_openapi` fails when a marked function is missing from the document.

The public API is what a script needs to run a team's infrastructure: servers, images, snapshots, firewall rulesets, SSH keys and activity, plus `identity.my_teams` and `identity.my_capabilities`. A key cannot resize a server that is still on a trial, because that also needs `billing:manage`.

Each function becomes one path, `/api/method/central.api.<module>.<function>`, with an operationId of `<module>.<function>`.
The operation takes the function signature as query parameters when the function allows GET, and as a JSON request body otherwise.

## Request and response models

Each POST operation takes a named request model, `<Function>Request`, built from the function signature. Each operation returns a named response model in `message`. A response model is a pydantic class that extends `ResponseModel` from `central/api/models/base.py`, and it lives in a module of `central/api/models/` for its domain. The function's return hint names its model, for example `def list_team_members(team: str) -> list[TeamMember]`, and the function returns instances of it. `ActionStatus` and `AppRequirements` come from `central/server_models.py`. A change to a model is an API change, so review it as one.

The model checks the answer when the endpoint builds it. A wrong type, a missing key or an unknown key raises an error in the endpoint, so a bad answer never reaches a client. Frappe sends the model through its `__json__` method. A key with a default that the endpoint did not set stays out of the answer. A model for data that a third party sends, such as Cargo, ignores unknown keys instead of refusing them. The OpenAPI schema of each model comes from pydantic, so the document and the check use one definition.
The document declares one security scheme: the `Authorization` header with `token <api key>:<api secret>`, sent with `Frappe-Authorization-Source: API Key`. A key acts on one team, within its permissions and its user's role. See [API Keys](IAM.md#api-keys).

Every operation declares the responses `200`, `401`, and `403`. Every description ends with `Read-only.` or `Changes data.`, so a reader knows whether a call changes data before running it.

`central/www/central/api.py` serves the Scalar reference at `/central/api`. The page loads the document from `/assets/central/openapi.json`. A signed-in client can read the same document from `central.api.openapi.document`. The committed file at `central/public/openapi.json` is for download and for drift checking, not for the page.

## What is excluded

These endpoints have no `@public_api`:

| Endpoints | Why |
| --- | --- |
| Trial signup and onboarding: every endpoint in `central.api.sites`, `servers.keep_trial_site` and `teams.set_onboarding_step` | The console's signup flow. Their arguments follow its pages. |
| `identity.set_profile_photo` and `teams.set_team_logo` | They take the address of a file that the console uploaded first. |
| Every endpoint in `central.api.support` | Support tickets are opened from the console. |
| Every endpoint in `central.api.teams`, and `identity.my_profile`, `my_invitations` and `update_profile` | Members, roles, invitations and the profile stay in the console, so a leaked key cannot widen its own reach. |
| `servers.open_console` | A key never holds `server:console`. |
| `servers.change_kernel`, `get_kernel_state`, `set_rescue_mode`, `get_rescue_state`, `server_hostnames` and `public_ipv4_pricing`, `snapshots.snapshot_pricing`, `ssh_keys.retry_team_ssh_key_sync` | Recovery tools and console prompts. |
| Every endpoint in `central.api.wireguard`, and `servers.set_server_wireguard_access` | A leaked key must not add a device to a team's private network. Scopes never grant `server:wireguard`. |
| `servers.create_composed_server` | `servers.create_server` is the one public way to create a server, from a preset plan. |
| `servers.retry_action` | A failed action is retried from the console. |
| `servers.get_idle_sleep`, `servers.set_idle_sleep` and `servers.refresh_servers` | Sleep is for internal teams only, and refresh is a manual reconcile. |
| Staff actions: impersonate, suspend, unsuspend and restore a team | Their own checks refuse customers. |
| Guest endpoints: pilot, oidc, jwks, sso, signups, auth, state_delivery, email_oauth, grove and pricing | No token identifies the caller. |

## Customer docs

The customer docs in `docs/content/developers/` explain how to use the API. `yarn api` in `docs/` copies `central/public/openapi.json` into the site, and `docs/content/public/api/index.html` renders it at `https://frappe.github.io/central/api/`.

## Regenerate

Run the bench python, `../../env/bin/python scripts/generate_openapi.py` from the app directory, after you change a documented function or a docstring. The script rewrites `central/public/openapi.json` and prints the path and the operation count.

## Validation

Run `central.tests.test_openapi` and `central.tests.test_response_models`. `test_response_models` fails when any whitelisted endpoint in the app, public or not, hints a bare `dict`, `list[dict]`, `Any` or no return type. `test_openapi` fails when an operation returns a bare `dict` instead of a named model, when the committed document is stale, when a path comes from a guest endpoint, when an operation lacks a summary, a description or a unique operationId, when an operation lacks the three responses, when a description does not end with its data change note, or when the document holds fewer than 60 operations.
