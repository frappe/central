# Central IAM

## Architecture

```mermaid
flowchart LR
    U[User] --> C[Central]
    C -->|server:* decision| D[Dispatch]
    D -->|signed token, X-Tenant-ID| A1[Atlas region A]
    D -->|signed token, X-Tenant-ID| A2[Atlas region B]
    A1 -->|Tenant boundary only| R1[Region A resources]
    A2 -->|Tenant boundary only| R2[Region B resources]
```

- Central is the global authority for users, Teams, roles, and capabilities. Every `server:*` decision is made here, before any regional call.
- A region never sees a capability. Central signs a short-lived, tenant-scoped token for the call it is about to make; the region checks only that the token's tenant matches the resource's tenant. See [Integrations](INTEGRATIONS.md).
- `System Manager` is the only authorization bypass. `Staff Viewer` is the Desk role for Frappe employees. It grants no capability. See [Staff Desk Access](#staff-desk-access).

## Permission Model

```mermaid
flowchart LR
    T[Team] --> M[Team Member]
    U[User] --> M
    M --> R[Team Role]
    R --> RC[Role Capability]
    RC --> C[Capability]
```

Central owns:

- `Team`
- `Team Member`
- `Team Role`
- `Role Capability`
- `Capability`
- `Team Invitation`

A member receives capabilities through one path:

`Team Member -> Team Role -> Role Capability -> Capability`

There are no per-user capability overrides. A Team owner is an active
`Team Member` with the `Owner` role.

| Role | Intended access |
| --- | --- |
| Owner | All Team capabilities |
| Admin | Day-to-day team, server, and billing operations, excluding team deletion and ownership transfer |
| Developer | Full server operations |
| Viewer | Read-only server access |
| Billing | Billing, add-on services, and read-only server access |

A member can hold several role grants in a Team. Each grant is team-wide or scoped to one server or site. Create a custom Team role when a member needs a combination such as administration and billing.

Server is the atomic unit (capability model v6). Role capabilities live at the team and server level only. Server capabilities are `server:view`, `server:create`, `server:power`, `server:network`, `server:resize`, `server:snapshot`, `server:terminate`, `server:ssh-key`, and `server:console`, plus `cluster:view` for placement. `server:console` also permits signing in to a server's bench or site, because that session is Administrator. There are no site-level (bench-plane) capabilities. See [`CAPABILITIES.md`](../CAPABILITIES.md) for the full taxonomy.

## Resource Scope

A role grant applies to all resources (`resource_type = "*"`) or to one resource. A grant on a server applies to that server. A grant on a site applies to the server that the site runs on, because each site is one machine.

| Question | What counts |
| --- | --- |
| A team-wide action, such as create a server, manage storage, see billing, or manage members | Team-wide grants only |
| One server, such as power, resize, snapshot, terminate, console, or open | A team-wide grant, or a grant scoped to that server |
| A list, such as the fleet, snapshots, or notifications | A grant anywhere in the team, then only the rows of the allowed servers |

- Only `server:view`, `server:power`, `server:resize`, `server:snapshot`, `server:terminate`, and `server:console` can be scoped. A scoped grant drops every other capability of its role.
- A scoped grant must name a server or site of the same Team. The Owner role is always team-wide. A grant whose resource no longer belongs to the Team grants nothing.
- `iam.can(user, team, capability, server=None)` answers the first two questions. Without `server`, it is the team-wide question. Routes that act on one server pass it. `iam.can_on_any_server` answers the list question.
- The permission rules for Virtual Machine, Site, VM Snapshot, Resource Action, and Site Domain filter lists by the allowed servers and check the server on each record.
- Team-scoped billing DocTypes (Invoice, Payment Attempt, Credit Ledger Entry, Top-up Order and the others in `hooks._BILLING_TEAM_RECORDS`) are for operators only in both layers: `billing_record_query_conditions` returns `1 = 0` and `billing_record_has_permission` returns False for everyone else, on their own Team too. Customers read billing through the billing API, which checks `billing:view` or `billing:manage` on the record's Team.
- Pricing a resize reads the plans and the current configuration of one server. Those two billing reads accept `server:resize` on that server in place of `billing:view`.
- A notification that is about a server records it in `Team Notification.server`. A scoped member sees and receives only the notifications for its servers.
- Activity Event is for operators only in both layers. Customers read it through the activity API, which applies `iam.get_capability_gate` to each event's required capability and server.
- The console reads each server's capabilities from the `capabilities` field on its row, so it shows only the actions that the member can do on that server.

## Staff Desk Access

Desk is for Frappe staff. Customers use the console. Desk access uses Frappe roles, role permissions, and permission levels.

| Who | Setup | Desk access |
|---|---|---|
| Frappe Cloud staff | Role `System Manager` | Every DocType. Full operator bypass in Central IAM. |
| Other Frappe employees | Role profile `Frappe Employee`, which holds `Central User` and `Staff Viewer` | Read only: Team, Site, and Virtual Machine of every team. Full access: Product and Email OAuth Provider. Preview Trial Images on a Product. Console access to their own teams. |
| Product owners | Role `Product Operator` | Read, write, and create on Product. |
| Customers | Role `Central User`, without desk access | None. They use the console. |

- `Staff Viewer` has read permission at permission level 0 on Team, Site, and Virtual Machine. On Team it also reads permission level 1, which holds `affiliate`, `utm_content`, and `is_staging_trial`. It has no write, create, delete, report, export, print, or share permission on them.
- `Staff Viewer` has read, write, create, and delete permission on Product and Email OAuth Provider. These DocTypes hold no customer data. The Email OAuth Provider client secret is a Password field, so a `Staff Viewer` can replace it but cannot read it.
- `Staff Viewer` can use Preview Trial Images on a Product. It has select permission on Region, so it can pick a region in a Link field. It cannot open a Region record.
- Customer data fields are at permission level 2: Team `owner_user`, `members`, `utm_source`, `utm_medium`, `utm_campaign`, and `referrer`, and Virtual Machine `firewall_rules` and `ssh_keys`. `System Manager` and `Central User` read them. `Staff Viewer` alone does not.
- The `has_permission` and `permission_query_conditions` rules of Team, Site, and Virtual Machine let a `Staff Viewer` read every record. All other permission types follow the normal rules, so a `Staff Viewer` cannot change these records.
- `iam.can` and the API guards do not know `Staff Viewer`. A `Staff Viewer` that is not a team member gets no console access to other teams.
- The `Frappe Employee` role profile holds `Central User`, so a staff member keeps console access to their own teams. `Central User` reads the customer data fields, so a staff member on the profile reads them on every team.
- `users.ensure_staff_role_profile` creates the `Frappe Employee` role profile after migrate when it does not exist. It does not change an existing profile, so a change in Desk stays.
- A role profile replaces all other roles of its users. Do not give a role profile to a user that needs roles that code adds, such as the Atlas roles from Warpgate access.
- To add a DocType for staff, add a `Staff Viewer` read permission to the DocType and add the `Staff Viewer` rule to its permission functions.

## User And Invitation Flow

Sign-in and signup use the same emailed 6-digit code. There is no password.

| Step | Endpoint | Behavior |
|---|---|---|
| Send | `central.api.auth.send_code(email, full_name=None)` | Sends a code to every email. An existing account gets a sign-in code. A new email gets a code to create an account. A disabled account gets the same response and no code. Its owner gets an email that says the account is disabled. |
| Verify | `central.api.auth.verify_code(email, code, full_name=None)` | Signs in an existing account. Creates a new account with the name from the send or the verify step. A new email without a name returns `needs_name` and keeps the code valid. |

- The signup page sends the name with the email. The sign-in page sends only the email, so a new email gives its name after the code.
- `central.identity.email_code.EmailCode` owns the code. It holds one cache entry per email, checks and spends a code under a lock, and expires it ten minutes after the last send or incorrect attempt.
- An email permits five incorrect codes in total, including after a new code is sent. After that, send and verify refuse until the entry expires.
- Central limits code sends to five per email and 20 per IP in ten minutes, and verifies to ten per email and 20 per IP. New accounts also follow System Settings, Max Signups Allowed Per Hour.
- Central refuses a new signup from a disposable email domain or its subdomain before it sends a code. The list comes from the `disposable-email-domains` package. Central Settings, Block Disposable Emails, turns this off. An existing account on such a domain still signs in.
- Website Settings, Disable Signup, does not apply. It turns off Frappe's own signup page, not Central's.

```mermaid
flowchart TD
    U[User created] --> R[Assign Central User role]
    R --> V{Which signup?}
    V -->|Email code| A[Accept every pending invitation]
    V -->|Invitation link| ONE[Accept only that invitation]
    A --> T{Member of a Team?}
    ONE --> T
    T -->|Yes| C[Console]
    T -->|No| O[Console onboarding: create a Team]
```

- A new user gets the Central User role and no Team. The signup that created the user accepts the invitations, after it signs the user in.
- The email code signup accepts every pending invitation for the email. The invitation link signup accepts only the invitation in the link. The others stay pending until the user answers them.
- A user who is a member of no Team creates one in console onboarding. The trial-site funnel creates the Team itself, named after the user, before it asks for a site name.
- Existing users must explicitly accept invitations.
- Invitations cannot grant the `Owner` role.
- `invite_team_member` invites one person, or up to 10 people in one request with `invitations`, because each invitation sends an email. It invites each row on its own: a refused row returns its error, and the other rows are still invited.
- An invitation stays open for the days set in Central Settings, Invitation Expiry (Days). The default is 14. Resending an invitation starts the count again and issues a new link, so the link in the earlier email stops working.
- One person can send Invitations per Hour invitations (default 50), and can resend an invitation after Invitation Resend Cooldown (default 5 minutes). Both are on the Limits tab of Central Settings. Operators are not limited.

Example: Jane signs up without an invitation and creates Acme in onboarding, so Jane owns Acme. If John later invites Jane to John's Team, Jane accepts and is a member of both Teams. If John invites Jane before she has an account, Jane joins John's Team only and sees no onboarding.

### Team creation and console onboarding

`Team.create_for_current_user` is the path for every Team that a person creates: the console and the trial-site funnel.

| Step | Where | Result |
|---|---|---|
| Trial flag | `Team.before_insert` | `is_staging_trial` follows Billing Settings, Provision Teams as Trial. The caller cannot choose it. The field is permission level 1, so only a System Manager can change it later. |
| Onboarding steps | `Team.before_insert` | One `Team Onboarding Step` row each for `invite`, `billing` and `start`, all `Pending`. A staging trial gets no `billing` row, because its billing profile is filled with placeholders. |
| Billing | `Team.create_for_current_user` | The user's first Team gets a Billing Profile from the request country (India gives INR, any other country gives USD). A later Team gets its billing when its owner completes the billing profile. The welcome credit comes when the Team's first payment method is active. See [Welcome credit](../central/signups/SPEC.md#welcome-credit). |

The console shows the onboarding dialog in two cases:

1. The user is a member of no Team. The dialog asks for a Team name. This step cannot be skipped.
2. The user owns the active Team, and the Team has a `Pending` onboarding step. `my_teams` returns these steps as `onboarding`.

The owner answers each step with `set_onboarding_step` (`Done` or `Skipped`). The dialog has Back, Skip, and the step's own action. Back goes to an earlier step, but not to the Team name step. A step the owner goes back to keeps its recorded answer, unless the owner now completes it. Only the current owner can answer. A Team created before onboarding existed has no rows, so its owner never sees the dialog.

### Invitation email and join link

Central sends the invitation email directly, not through notification preferences, because the invitee is not a member yet. The email names the inviter, the Team, and the role. It links to `/dashboard/join/<token>`. The token is a random value on the Team Invitation, and it is the only key the join page reads.

| Visitor | Join page action |
|---|---|
| Signed in as the invited email | Accept or decline. |
| Signed in as another user | Switch account. |
| Guest with an existing account | Sign in with the email code, then return to the join page. |
| Guest without an account | Enter a full name. Central creates the account, joins the Team, and signs the user in. |

The emailed token verifies the address, so a new invitee does not need a second email code. A token never signs in to an existing account.

## API Keys

### Purpose

A user creates an API key in Settings > API Keys so that a script or an agent can call the API. A key acts as its user on one team, inside the scopes the user chose, until it expires.

### Configuration

| Field | Meaning |
| --- | --- |
| `team` | The only team the key acts on. The user must be an active member. |
| `scopes` | One level per category, from `SCOPES` in `central/identity/doctype/api_key/api_key.py`. Write includes Read. |
| `expires_at` | 1, 7, 30, 90 or 365 days after creation. An expired key is refused. |
| `api_key`, `api_secret` | The token halves. The secret is a Password field and is shown once, at creation. |
| `enabled` | An operator clears it to stop a key at once. The user's Revoke deletes the key. |

### Operation

```text
Authorization: token <api_key>:<api_secret>
Frappe-Authorization-Source: API Key
        |
        v
frappe.auth.validate_api_key_secret   checks the pair against the API Key DocType, sets the user
        |
        v
api_key.authenticate (auth_hooks)     refuses an expired key and a method outside the key list,
        |                             sets frappe.local.api_key
        v
iam.resolve_user_grants               keeps only the key's team and the key's capabilities
```

Frappe checks the token. Central only narrows the request, so `can()`, the list query conditions and `is_active_team_member` all see the key's limits. The result is the intersection of the key's scopes and the user's role. An API key never carries the operator bypass.

The controller checks the scopes, the team and the expiry limit, so a key inserted through `/api/resource` gets the same rules as one made in Settings. Only the create rate limit is on the route. A key never holds `server:console`, so it cannot open an Administrator session on a bench. A key reaches only `KEY_METHODS`: the public API in `PUBLIC_API` ([API](API.md)), without the Teams group and `update_profile`. Team members, roles, invitations, billing, the console's own flows and the key endpoints stay out, so a leaked key cannot widen itself or create another key.

## Console Login

Console login sends a six-digit code to an enabled user's email. The request response does not disclose whether the account exists. Central limits sends to 20 per IP in ten minutes, and per email to Codes per Email on the Limits tab of Central Settings (default 5). A pending code expires after System Settings, Login with email link expiry (default 10 minutes), counted from the last send or incorrect attempt. It permits Code Attempts incorrect attempts (default 5). Verification consumes the code before it creates a session. The console login form uses only this email code flow.

## Deferred Scope

- Resource groups
- Partner access. [Frappe Connect](CONNECT.md) holds the planned design.
- Bench authorization
- Billing enforcement
- Delegated custom-role administration
