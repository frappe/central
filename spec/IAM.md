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
- `System Manager` is the only authorization bypass. `Staff Viewer` is the Desk role for Frappe employees. It grants no capability. `Support Operator` is the Desk role for support staff. It gets read-only capabilities on one team only during a support session. See [Staff Desk Access](#staff-desk-access) and [Support Sessions](#support-sessions).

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

A member gives only what they hold. A custom role, a new role grant on a member, a reactivated grant, and a new invitation are refused when the role carries a capability that the member who saves it does not hold team-wide. `iam.check_can_grant` makes this check. Operators are not limited.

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
| Frappe employees who use only the console | Role profile `Frappe Employee - Console`: `Central User`, `Frappe Staff` | None. Console access to their own teams. |
| Frappe employees who read data | Role profile `Frappe Employee - Desk`: `Central User`, `Staff Viewer`, `Insights User` | Read only: Team, Site, Virtual Machine, Product, Email OAuth Provider, and the billing and server records the product dashboards read, of every team. Console access to their own teams. |
| Frappe employees who run products and mail | Role profile `Frappe Operator`: the roles of `Frappe Employee - Desk`, `Product Operator`, `Mail Operator` | The same reads. Create and edit Product, and Preview Trial Images. Read Affiliate. Run the mail records. See [Mail Operator](#mail-operator). |
| Support staff | Role profile `Frappe Support`: `Central User`, `Support Operator` | Read only: Team, Site, and Virtual Machine of every team, with Team members. Activity Event and Billing Lookup of a team with an open support session. Read-only console access to that team. See [Support Sessions](#support-sessions). |
| Product owners | Role `Product Operator` | Read, write, and create on Product. |
| Customers | Role `Central User`, without desk access | None. They use the console. |

- `Staff Viewer` has read permission at permission level 0 on Team, Site, and Virtual Machine. On Team it also reads permission level 1, which holds `affiliate`, `utm_content`, `is_staging_trial`, and `is_staff_team`. It has no write, create, delete, report, export, print, or share permission on them.
- `Staff Viewer` has read permission at permission level 0 on Billing Profile, Payment Method, Subscription, Subscription Change, Invoice, Customer Month, Credit Ledger Entry, Credit Wallet, AI Trial Key, Monthly Exchange Rate, Resource Action, Site Domain, and VM Snapshot. The Insights product dashboards read these DocTypes. Other billing DocTypes stay for `System Manager` only.
- Customer identity fields of these DocTypes are at permission level 1, and only `System Manager` reads them: Billing Profile `legal_name`, `email`, `phone`, `address_line1`, `address_line2`, `city`, `pincode`, and `gstin`, Invoice `customer_gstin` and `pdf_url`, Payment Method `display_label`, `expiry_month`, `expiry_year`, and `instrument_fingerprint`, Credit Ledger Entry `instrument_fingerprint` and `receipt_url`, and Resource Action `request_payload`.
- `Staff Viewer` has read permission on Product. `Product Operator` creates and edits a product, and only `System Manager` deletes one. `connector_route` and `connector_hosts` are at permission level 1. Only `System Manager` changes them, because they decide where a connector sign-in returns.
- `Staff Viewer` has read permission on Email OAuth Provider. The client secret is a Password field, so a `Staff Viewer` cannot read it. Only `System Manager` changes a provider, because it decides where a mailbox sign-in sends its code.
- `Staff Viewer` with `Product Operator` can use Preview Trial Images on a Product. It has select permission on Region, so it can pick a region in a Link field. It cannot open a Region record.
- Customer data fields are at permission level 2: Team `owner_user`, `members`, `utm_source`, `utm_medium`, `utm_campaign`, and `referrer`, and Virtual Machine `firewall_rules` and `ssh_keys`. `System Manager` and `Central User` read them. `Staff Viewer` alone does not.
- The `has_permission` and `permission_query_conditions` rules of Team, Site, Virtual Machine, Resource Action, Site Domain, VM Snapshot, and the billing records let a `Staff Viewer` read every record. All other permission types follow the normal rules, so a `Staff Viewer` cannot change these records.
- `iam.can` and the API guards do not know `Staff Viewer`. A `Staff Viewer` that is not a team member gets no console access to other teams.
- Each staff role profile holds `Central User`, so a staff member keeps console access to their own teams. `Central User` reads the customer data fields, so a staff member on the profile reads them on every team.
- `staff_access.ensure_staff_role_profiles` creates each missing staff role profile after migrate. It does not change an existing profile, so a change in Desk stays. A role that the site does not have, such as `Insights User` without Insights, is left out.
- A user can have more than one role profile. For example, a support person who also reads billing records has `Frappe Support` and `Frappe Employee - Desk`.
- A role profile replaces all other roles of its users. Do not give a role profile to a user that needs roles that code adds, such as the Atlas roles from Warpgate access.
- `Support Operator` has the same reads on Team, Site, and Virtual Machine as `Staff Viewer`, through the same `iam.is_staff_read` rule. It also reads Team permission level 2, so it sees the members of every team, because a permission level applies to all records of a DocType. It does not read Virtual Machine permission level 2.
- `Support Operator` has no access to Product, Email OAuth Provider, or billing records. It passes the same row rules, but it has no read permission on these DocTypes.
- `Central User` has no export permission on a DocType that `Staff Viewer` reads for every team, because Frappe adds the rights of both roles together. The console does not use Desk export.

### Mail Operator

| DocType | Permission |
|---|---|
| FrappeMail Service | Read and write. `mailroom_url`, `tenant_id`, `tenant_secret`, `domain`, and `smtp_server` are at permission level 1, and only `System Manager` changes them. They decide which host gets the tenant secret and the mail of the servers. |
| Team Mail Tenant | Read, and the actions **Retry Setup**, **Suspend**, and **Resume**. Only `System Manager` uses **Rotate Secret** and **Archive**. |
| User Mail Account | Read, and the action **Remove Mailbox**. |

- Desk sends the whole document with an action. The mail actions therefore read the saved record again, so a changed value in the request has no effect.
- `Mail Operator` has no permission on Mail Settings and Email Account.

### Adding a DocType for staff

- To add a DocType for staff, add a `Staff Viewer` read permission to the DocType and add the `Staff Viewer` rule to its permission functions.

## Support Sessions

A support session lets a `Support Operator` see one customer team in the console as the team sees it, for a limited time, without the operator bypass. A session never signs in to a site. To sign in to a customer's site, support needs a [Support Access](#support-access).

| Step | Where | Result |
|---|---|---|
| Open | **Impersonate Team Owner** on the Team form, or the console link in a note on a Helpdesk ticket, `central.api.teams.impersonate_team_owner` | `Team.get_impersonation_url` inserts a `Support Session` for the operator. It ends the operator's open session on the same team first. The team must be `Active`. The reason, the owner email, the comment, and the `team.impersonated` Activity Event are the same as for a System Manager. |
| Access | `iam.resolve_user_grants` | Each open session adds one team-wide grant with the source `support`. It holds every capability that ends in `:view` and `support:manage`. It holds no write capability. |
| Console | `my_teams(view_as)` | It adds the team with `is_read_only` set, and `support_servers`: the servers of the team's open Support Access for this operator. The banner names those servers, whose site, Pilot and terminal the operator can open. Without them, it says that the operator cannot change anything. |
| End | **Exit** on the console banner, `central.api.teams.end_support_session`, or **End Session** on the Support Session form | It sets `ended_at`. The grant stops at once. |
| Expire | `expires_at`, two hours after the start | An expired session grants nothing. No job is necessary. |

- A session is open when `ended_at` is empty, `expires_at` is in the future, the operator holds the `Support Operator` role, and the team is `Active`. `iam.get_support_session_teams` reads this. It is cached for each request, and `SupportSession.start` and `end` clear the cache.
- The grant goes through `iam.can`, `iam.get_allowed_servers`, and the permission rules. The operator bypass checks in `permissions.py` do not know support sessions.
- `iam.has_team_console_access` lets a session pass the membership gates: `require_team_member`, `require_support_team_member`, and the notification feed. Actions that need a real membership, such as leave team or transfer ownership, still fail.
- `support:manage` lets the operator see and raise tickets for the team, to test the support flow.
- When Central opens a ticket, a background job adds an agent note to it with the link `/dashboard/servers?view_as=<team>&ticket=<ticket>`. The ticket number exists only after Helpdesk creates the ticket, so the link is not in the description. When `my_teams` does not return the team, the console calls `impersonate_team_owner` once with the reason `Investigating ticket <ticket>` and no owner email, then loads again. A link without a numeric `ticket` gives the reason `Opened from a support link`. When the call is refused, the console drops `view_as`. Only a link does this, so a team that is still missing after the reload is dropped and not tried again.
- A System Manager that opens a team gets no session. It keeps the operator bypass and can change the team.
- Only `SupportSession.start` creates a session. No role can create or change one in Desk. A System Manager reads every session. A `Support Operator` reads only their own sessions.

## Support opens a server

A person outside the server's team who opens its Pilot does it for support. `VirtualMachine.open_bench` owns these steps, for the console and for **Open Bench as Administrator** in Desk. A member opens the server directly, and Central adds the `server.bench_opened` Activity Event.

| | System Manager | Support Operator |
|---|---|---|
| Access | The operator bypass | An open [Support Access](#support-access) and an open [support session](#support-sessions) |
| Reason | Required | Required |
| Email to the team | Sent, unless **Email the team** is clear | Always sent |

- Central adds a comment on the server with the person, the reason, and whether the team got an email. Without the email, the comment also holds the IP address. Only staff see it.
- The `support_opened_server` email goes to members who hold `server:console` on the server. It does not name the person or give the reason. Members cannot turn it off. Central sends at most one email for each server in 60 minutes.
- With the email, Central also adds the `server.support_opened_bench` Activity Event, which names the person and the IP address. Without the email, it adds no event, and the login token does not name the person. The audit log in Pilot then shows the sign-in and its IP address, without a name.
- The console suggests the reason from **Impersonate Team Owner** or from the `ticket` in the link. If there is none, it suggests the ticket of the Support Access.

## Support Access

A `Support Access` is a customer's permission for support to access one server: every site on it, Pilot, and a root terminal. The optional site only gives the one-click Administrator login. It always belongs to a Helpdesk ticket. Central reads the ticket itself, so a Helpdesk script can ask for access but cannot invent the customer's answer. Only the **Helpdesk Caller** user in Central Settings can call the consent endpoint. That user, a `System Manager` or a `Support Operator` can call the request endpoint. `Staff Viewer` alone cannot, so an employee cannot make Central email a customer. The Helpdesk calls are in [Integrations](INTEGRATIONS.md#how-does-support-get-access-to-a-customer-server).

| Step | Where | Result |
|---|---|---|
| Consent on the ticket | `central.api.support.record_site_access_consent(ticket)` | The ticket must say **Allow Site Access: Yes**, its `owner` must be its `raised_by`, and the raiser must be an approver. Nobody may have changed **Allow Site Access**, **Server Name**, or **Site Name** after the ticket was created: Central reads the ticket's `Version` rows in Helpdesk, and refuses when it cannot read them. Central creates the access for the ticket's server, and for its site when Central knows that site, as `Accepted` for 7 days. It ends the server's other open access as `Revoked` and its open request as `Expired`, then emails the raiser a link to revoke it. A ticket gives access once. A second call returns the access the ticket already has, in any state and for any server. |
| Allow on the console form | `central.api.support.create_ticket(..., server, site, allow_support_access=True)` | The caller must be an approver of the picked server. The site is optional. Central creates the ticket with the server in **Server Name** and the site in **Site Name**, then creates the access as `Accepted` for 7 days for that ticket. It does not set the ticket's **Allow Site Access** field. |
| Request | `central.api.support.request_site_access(ticket, reason, agent)` | The ticket's raiser must be an Active member of the server's team. Central creates a `Pending` access for the ticket's server and emails a signed link to each approver among the raiser and the team owner. It also adds a `support_access_requested` notification in the console for members who hold `server:console` on that server. It returns the server's open request or access when one exists, so a server never has two. |
| Answer | `/support-access?access=<name>&email=<email>&_signature=<hmac>`, `central.api.support.answer_site_access` | The person the link was sent to allows or declines a `Pending` request, or ends an `Accepted` access. To allow, that person must be signed in to Central as the link's email, because anyone who has the link could otherwise allow it. A Guest sees **Sign in to allow**, which opens `/dashboard/login` and returns to the same link. Decline and end need only the link. Central checks the approver rule again when the person answers. The person who allowed the access can always end it. |
| Sign in | **Log in as Administrator** on the Support Access form, `SupportAccess.open_site` | A `System Manager` or a `Support Operator` gets a one-time Administrator login while the access is `Accepted`, has a site, and is not past `access_allowed_till`. |
| See and answer in the console | `central.api.support.list_support_access(team)`, `central.api.support.answer_support_access(name, answer)` | **Your tickets** shows **Support can access this server until <date>** on the ticket that gave the access. The **Access** tab of the server shows each `Pending` request with **Allow** and **Decline**, and each open access with **Revoke**. A member reads the requests and access of each server where they hold `server:view`, team-wide or through a scoped grant. Each button calls `SupportAccess.answer`, so only an approver, or the person who allowed the access, can answer. |
| End | **Revoke** on the form, the emailed link, the console, or the hourly `expire_support_access` job | `Revoked` or `Expired`. A `Pending` request expires after 7 days. |
| Console | `iam.get_support_access_grant` | While the access is `Accepted` and not past `access_allowed_till`, a `Support Operator` with their own open support session on the team holds `server:console` on the ticket's server, in a grant with the source `support_access`. Without that session, the operator holds nothing, also through the API. In the console, the operator opens every site on that server, Pilot, and a root terminal on the server. The grant needs the server to stay on that team and to stay out of `Terminated`. It names no other server and no team-wide capability. |

- An approver is an Active member of the server's team who holds `server:console` on that server, because support opens every site, Pilot and the terminal. `iam.is_support_access_approver` holds this rule. The Helpdesk portal reads it for each server through `get_portal_resources`.
- Any `Support Operator` can sign in while the access is active. The access is not bound to one agent, because the ticket can move between agents.
- Each allow and revoke adds an Activity Event on the server: `server.support_access_allowed` and `server.support_access_revoked`. A sign in adds `site.support_signed_in` on the site, with the IP address. So does every Administrator login by a person outside the team, such as **Open as Administrator** on the Site form. Members who hold `server:view` on the server see the server events, and members who hold it on the site see the sign in. Each sign in also adds a comment on the access.
- After an answer, a background job adds a comment for the agents on the ticket. This also tells the agents about access allowed on the console form. Central never writes the ticket's **Allow Site Access** field, so that field always holds the customer's own answer. A failed comment leaves a comment on the access.
- Helpdesk lets an agent edit **Allow Site Access**, **Server Name** and **Site Name**. Helpdesk records each edit in a `Version` row, so Central accepts only a ticket where all three fields still hold the values the customer gave. For an edited ticket, support uses the request instead.
- An older ticket that has no **Server Name** field uses **Site Name** to find the server. A site that Central does not manage gives no server. A site in the ticket that Central does not manage is ignored, so the access still covers the server but has no Administrator login.
- No data backfill is necessary. Every existing `Support Access` already stores its server. Existing rows keep their site for the login.
- Only `SupportAccess` creates or changes an access. A `System Manager` and a `Support Operator` read every access in Desk. A member reads the access of each server where they hold `server:view`, team-wide or through a scoped grant, which the console lists. Nobody else reads it.

## User And Invitation Flow

Sign-in and signup use the same emailed 6-digit code. There is no password. Staff also need an [authenticator code](#two-factor-authentication).

| Step | Endpoint | Behavior |
|---|---|---|
| Send | `central.api.auth.send_code(email, full_name=None)` | Sends a code to every email. An existing account gets a sign-in code. A new email gets a code to create an account. A disabled account gets the same response and no code. Its owner gets an email that says the account is disabled. `Administrator` and `Guest` are answered as disabled accounts, so a mailbox alone never opens them. |
| Verify | `central.api.auth.verify_code(email, code, full_name=None)` | Signs in an existing account. Creates a new account with the name from the send or the verify step. A new email without a name returns `needs_name` and keeps the code valid. A user who needs two-factor gets `two_factor` and no session. |
| Verify two-factor | `central.api.auth.verify_two_factor(token, code)` | Signs in the user of the `two_factor` token with a code from the authenticator app. |

- The signup page sends the name with the email. The sign-in page sends only the email, so a new email gives its name after the code.
- `central.identity.email_code.EmailCode` owns the code. It holds one cache entry per email, checks and spends a code under a lock, and expires it ten minutes after the last send or incorrect attempt.
- An email permits five incorrect codes in total, including after a new code is sent. After that, send and verify refuse until the entry expires.
- Each incorrect emailed code and each incorrect authenticator code adds a `Failed` login to the Activity Log, with the user or the email and the IP address. The record never holds the code.
- The `Success` record of a sign-in through Central ends with its method: `emailed code`, `emailed code and authenticator code`, `invitation link`, or `Frappe Cloud v1 link`. A record without a method comes from a Frappe sign-in page.
- Central limits code sends to five per email and 20 per IP in ten minutes, and verifies to ten per email and 20 per IP. New accounts also follow System Settings, Max Signups Allowed Per Hour.
- Central refuses a new signup from a disposable email domain or its subdomain before it sends a code. The list comes from the `disposable-email-domains` package and from Central Settings, **Blocked Email Domains**. Central also refuses a domain whose MX hosts are on, or under, a host in **Blocked Mail Servers**. This catches a new temporary domain that the package does not list yet. A failed MX lookup does not stop the signup. Central Settings, Block Disposable Emails, turns all of this off. An existing account on such a domain still signs in.
- Website Settings, Disable Signup, does not apply. It turns off Frappe's own signup page, not Central's.

### Two-Factor Authentication

`central.identity.two_factor.needs_two_factor` decides this for the emailed code and for the signup link from Frappe Cloud v1. A user needs an authenticator code when System Settings, **Enable Two Factor Auth**, is on and one of these is true:

1. The account is a staff account: a user who is not a Website User, or who has a role besides `Central User`, `All` and `Guest`.
2. One of the user's roles has **Two Factor Authentication** on.

Frappe's `/login` page reads only the roles, so turn on two-factor for each new staff role. System Settings, **Bypass Two Factor Auth for users who login from restricted IP Address**, applies only to that page for a staff account.

| Role | Two-factor | Set by |
|---|---|---|
| `Staff Viewer`, `Support Operator`, `Product Operator`, `Mail Operator`, `Atlas Host Access`, `Atlas Warpgate Admin`, `Frappe Staff` | On | `central/fixtures/role.json`, on each migrate |
| `System Manager` | On | `users.ensure_system_manager_two_factor`, after each migrate |
| Any other role | Set on the Role in Desk | An operator |
| `Central User`, `All` | Off. Customers sign in with the emailed code only. | An operator must keep `All` off, because every customer has it. |

- `Frappe Staff` grants no permission. It marks a colleague who has no other staff role, so that the account needs two-factor.
- **Staff Team** on the Team makes two-factor mandatory for each Active member. Only a System Manager can change it. A member without a role that has two-factor on gets `Frappe Staff`: when the team is marked, when the member joins, and when a save of the User takes away the last such role. A person who leaves the team keeps the role until an operator removes it.
- When an operator turns on **Enable Two Factor Auth**, Frappe also turns it on for the role `All`. Turn that role off again at once.
- `central.identity.two_factor.TwoFactorChallenge` owns the step. A challenge starts after the emailed code, signs in once, and expires ten minutes after the start or the last incorrect code. The user has no session until the authenticator code is correct.
- A person can correct a wrong code on the same screen. The number of incorrect codes in Central Settings, **Code Attempts** (default 5), ends the challenge, and the person starts again with a new emailed code.
- The first sign-in shows a QR code. Each new setup makes a new secret and keeps it in the cache for ten minutes. The first correct code finishes the setup and saves the secret, so a setup that someone opened and left never works later.
- When a setup finishes on either page, Central emails the person the time and the IP address.
- The secret is the one that Frappe's `/login` page uses, so one setup covers both pages.
- Incorrect codes count as failed logins of the user. System Settings, **Allow Consecutive Login Attempts** and **Allow Login After Fail**, set the lock.
- To reset a lost device, a System Manager opens the User in Desk and selects **Password > Reset OTP Secret**. The next sign-in shows a new QR code.
- When a staff account gets a new password or its authenticator is reset, `central.identity.staff_credentials` revokes its OAuth tokens, turns off its API keys, and removes the Frappe API key of the User. The same occurs when a customer account becomes staff, because its credentials never needed an authenticator code. A staff account is one that `api_access.is_staff_account` names. An operator can turn a Central API key on again. An integration that uses the Frappe API key needs a new one. A customer keeps their tokens and keys.
- Frappe has no hook for `frappe.twofactor.reset_otp_secret`, so Central overrides that method and calls it. A password set with `bench set-password` runs no hook, so revoke the credentials by hand.
- A signup link from Frappe Cloud v1 does not sign in a user who needs two-factor. It opens the sign-in page.
- When a save makes a user staff, or gives a user a role with two-factor on, `api_access.end_sessions_on_staff_access` ends the user's other sessions. A user who becomes staff also loses the current session, so the next sign-in asks for a code. To turn on two-factor for a role ends no session of the users who already have the role.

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
- A person joins a Team only by accepting an invitation. A direct edit of Team `members` cannot add a new user. An ownership transfer and role changes on existing members still work, and operators are not limited.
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

Central sends the invitation email directly, not through notification preferences, because the invitee is not a member yet. The email names the inviter, the Team, and the role. It links to `/dashboard/join/<token>`. The token is a random value, and it is the only key the join page reads. The Team Invitation keeps only its SHA-256 hash in `token_hash`, so a person who can read the invitation cannot read the link. The email is the only copy of the token.

| Visitor | Join page action |
|---|---|
| Signed in as the invited email | Accept or decline. |
| Signed in as another user | Switch account. |
| Guest with an existing account | Sign in with the email code, then return to the join page. |
| Guest without an account | Enter a full name. Central creates the account, joins the Team, and signs the user in. |

The emailed token verifies the address, so a new invitee does not need a second email code. A token never signs in to an existing account.

## Account Deletion

### Purpose

A user deletes their own account from **Settings > Profile**. Central uses Frappe's **Personal Data Deletion Request**, and adds its own steps through `extend_doctype_class` in `central/identity/account_deletion.py`.

### The request names the user by email

The request stores the user's email, in lower case. A user ID can differ from the email, so Central never uses the email as a user ID:

| Step | Reads |
| --- | --- |
| `delete_account`, `cancel_account_deletion`, `get_account_deletion` | the session user's email (`get_email_address`) to find and create the request |
| `before_insert`, `trigger_data_deletion` | the user ID from the email (`get_user_by_email`) for the teams the user owns and belongs to |

### Operation

```text
delete_account(email)          the typed email must be the user's own
        |
        v
Personal Data Deletion Request  before_insert: refuse a second open request, and refuse while a team the user owns fails a check
        |  the user confirms by the emailed link
        v
Pending Approval
        |  Frappe's hourly process_data_deletion_request, after Website Settings > Auto Account Deletion hours
        v
trigger_data_deletion           check again, archive the teams the user owns, leave the others, then Frappe redacts
```

`user_data_fields` in `hooks.py` adds the Team Invitation email to Frappe's redaction. Invoices and payments are kept.

### Failure

`trigger_data_deletion` never raises, so one request cannot stop the hourly job for the other requests. A request that cannot go on is put **On Hold**, with the reason as a comment on the request:

| Comment | Cause | What to do |
| --- | --- | --- |
| On hold: no user has this email any more. | The user was deleted or their email changed. | Nothing. The user starts again if needed. |
| On hold: a team the user owns has open items again. | A check failed again, such as a new server. | The user does the item and starts again. |
| On hold: closing the user's teams failed. See the Error Log. | Archiving or leaving a team raised an error. Central rolls back the partial work. | Read the Error Log entry, whose reference is the request. Fix the cause, then ask the user to start again. |

`cancel_account_deletion` also puts every open request of the user On Hold.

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
| `enabled` | An operator clears it to stop a key at once. A password or authenticator reset clears it for [staff](#two-factor-authentication). The user's Revoke deletes the key. |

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

The controller checks the scopes, the team and the expiry limit, so a key inserted through `/api/resource` gets the same rules as one made in Settings. Only the create rate limit is on the route. A key never holds `server:console`, so it cannot open an Administrator session on a bench. A key never holds `server:wireguard`, so it cannot add a device to the team's private network. A key reaches only `@public_api` endpoints ([API](API.md)); `api_key.authenticate` refuses every other method, and resolves only paths under `central.api.`. `identity.my_teams` lists only the key's team. Team members, roles, invitations, billing, the console's own flows and the key endpoints stay out, so a leaked key cannot widen itself or create another key.

A key stops existing when its user stops being an Active member of its team. `Team.on_update` calls `remove_departed_api_keys`, which deletes the keys of every user who was removed, left, or was suspended. An archived team loses all its keys, and deleting a team deletes them. A suspended team keeps its keys, but they can do nothing, because a suspended team holds no grants.

In maintenance mode Central serves reads from a read-only transaction. A key still works there, but `last_used_at` is not updated.

## Connected Apps

A request that an OAuth bearer token signs acts as its user until the token expires or the user revokes the app. Such a request cannot create a credential that keeps working after that. `iam.refuse_credential_for_oauth_request` refuses it with `PermissionError`, whatever the user's role is. The code that owns each credential calls it:

| Credential | Where it is refused |
| --- | --- |
| Central API key | `APIKey.before_insert`, so `/api/resource` is covered |
| WireGuard device | `WireGuardDevice.before_insert`, so `/api/resource` is covered |
| Object storage key, on a new bucket | `TeamService.before_insert` |
| Object storage key, on rotation | `central.services.api.storage.rotate_credentials`. `Team.suspend` also replaces keys, but returns none, so it is allowed. |
| AI key | `central.services.ai.create_key` |
| Mail app password and mail API key | `central.services.api.mail.create_credential` |

A team SSH key is not refused. Frappe sets `frappe.session.data.oauth_client` on each request that a bearer token signs, and `iam.is_oauth_request` reads it. Call the check in every new operation that creates a lasting credential. A console sign-in, with or without the two-factor step, has no OAuth client in its session.

## Customer API Access

### Purpose

Customers and guests call only Central's own API methods. Team access is decided in `central.*` methods, so the generic Frappe API is not open to them. A Website User or a Guest cannot use `/api/resource`, `/api/v2/document`, `run_doc_method`, `frappe.client.*` or `frappe.desk.*`.

### Operation

`central.identity.api_access.validate_request` runs in `auth_hooks`, after `api_key.authenticate`. It applies these steps in order:

1. A System User passes. Desk users, staff and integration users are System Users.
2. A CORS preflight (`OPTIONS`) passes.
3. A Website User or a Guest cannot open the Frappe print pages `/printview` and `/printpreview`. These pages show any document that the user can read, and the console does not use them.
4. A request whose path is not under `/api/` passes. Pages, assets and files are not under `/api/`.
5. A Website User or a Guest can call a method under `central.` through `/api/method/<name>`, `/api/v1/method/<name>` or `/api/v2/method/<name>`.
6. A Website User or a Guest can call a Frappe method in `CUSTOMER_FRAPPE_METHODS`.
7. Central refuses the print pages and every other `/api/` request with `PermissionError` (HTTP 403). It writes a warning with the HTTP method, path, user and user type to the `central.api_access` log, in `logs/central.api_access.log`.

The Frappe methods that customers and guests can call:

| Method | Caller |
| --- | --- |
| `login`, `logout`, `ping` | Sign-in pages, the console, uptime checks. |
| `upload_file` | The console file uploader, for a team logo or a profile photo. |
| `frappe.translate.get_boot_translations` | The console and Central pages, for translations. |
| `frappe.realtime.get_user_info`, `frappe.realtime.has_permission` | The Socket.IO server. Central overrides `has_permission`. |
| `frappe.www.login.send_login_link`, `frappe.www.login.login_via_key` | Sign in with an email link. |
| `frappe.core.doctype.user.user.reset_password`, `update_password`, `test_password_strength` | Password reset. |
| `frappe.email.queue.unsubscribe` | The unsubscribe link in Central's emails. |
| `frappe.website.doctype.personal_data_deletion_request.personal_data_deletion_request.confirm_deletion` | The link in the account deletion email. |
| `frappe.integrations.oauth2.authorize`, `approve`, `get_token`, `revoke_token`, `openid_profile` | Tools that sign in through Central, such as Warpgate, Beacon and `frappectl`. |
| `frappe.integrations.oauth2.register_client` | `frappectl`, which registers itself. See [Apps that register themselves](#apps-that-register-themselves). |

### Apps that register themselves

An app can register itself as an OAuth Client only when each of its redirect URIs is on the person's own computer: `127.0.0.1`, `::1` or `localhost`. `central.oidc.validate_registered_client` refuses any other address when the client is created. For example, `frappectl` registers `http://127.0.0.1:9876/callback`. An operator creates every other OAuth Client in Desk, with any address. Frappe also has a switch for this, OAuth Settings, **Enable Dynamic Client Registration**.

### Adding a method

Put a new endpoint for customers under `central.api`, and give its `@frappe.whitelist` the argument `allow_website_user=True`. Central sets `enforce_website_user_check` in `hooks.py`, so Frappe refuses a Website User on a Central method without this argument. The endpoint must check the team and capability itself, with `can()` or a guard from `central/utils/guards.py`. Add a Frappe method to `CUSTOMER_FRAPPE_METHODS` only when a customer page or an email link calls it, Central has no method of its own for it, and Frappe opens it to Website Users with `allow_guest` or `allow_website_user`. Add a test for it in `central/tests/test_api_access.py`.

### Configuration

Set `api_allowlist_report_only` to a true value in the site config to log refused requests and let them through. Use it for a first deploy, read the `central.api_access` log, then remove the key.

```bash
pilot frappe --site central.localhost set-config api_allowlist_report_only 1 --parse
```

## Console Login

Console login sends a six-digit code to an enabled user's email. The request response does not disclose whether the account exists. Central limits sends to 20 per IP in ten minutes, and per email to Codes per Email on the Limits tab of Central Settings (default 5). A pending code expires after System Settings, Login with email link expiry (default 10 minutes), counted from the last send or incorrect attempt. It permits Code Attempts incorrect attempts (default 5). Verification consumes the code before it creates a session. The console login form uses only this email code flow.

## Deferred Scope

- Resource groups
- Partner access. [Frappe Connect](CONNECT.md) holds the planned design.
- Bench authorization
- Billing enforcement
- Delegated custom-role administration
