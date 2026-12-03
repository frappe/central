# Team Mail Tenant

## Purpose

A Team Mail Tenant is the mail of one Team in one mail region. It links the Team to a Mail Tenant on [Mailroom](https://github.com/frappe/mailroom), which runs the mail servers, and holds the secret that Central uses to act as that tenant. Mailroom holds the domains, the accounts, and their credentials. Central stores none of them. See [Mailroom mail service](../../../../spec/INTEGRATIONS.md#mailroom-mail-service) for the calls.

A mail region is a region of Mailroom. It is not a Central Region, and the two sets can differ. Central does not store the mail regions. It reads them from Mailroom, which lists each mail region that has an enabled, active cluster. A Mail Tenant belongs to one mail region, so a Team has one Team Mail Tenant for each mail region where it turns mail on. The record holds the code of the mail region and the title that Mailroom gave it.

## Configuration

| Record | Field | Use |
|---|---|---|
| Mail Settings | **Mailroom URL**, **API Key**, **API Secret** | The Mailroom site and the key of a Mailroom user that has only the **Mailroom Client** role. **Test Connection** shows the user and the mail regions that Mailroom serves. |
| Mail Settings | **Max Accounts**, **Disk per Account (GB)** | The limits that a new Mail Tenant starts with. The default values are 100 and 5. A value of 0 is no limit. |
| Mail Settings | **Max Daily Send Limit** | The highest daily send limit that a Team can select. The default value is 1,000. A value of 0 is no ceiling. |
| Team Mail Tenant | **Max Daily Send Limit** | The ceiling of this one Team. A value of 0 uses the ceiling in Mail Settings. |
| Central Settings | **Enable Email Delivery Service** | Shows **Mail** in the console. |

A Team can turn mail on only in a mail region that Mailroom lists. To offer or to stop a mail region, change its clusters in Mailroom. Central shows the change in 10 minutes at most.

## Access

`mail:view` reads the tenants of the Team and what they hold. `mail:manage` turns mail on and off and changes domains, accounts, aliases, send limits, app passwords, and API keys. The Owner and Admin system roles have `mail:manage`. All 5 system roles have `mail:view`. A Developer does not have `mail:manage`, because an app password or an API key reads the mail of its account.

The DocType is open to System Manager only, because it holds a secret. The console routes in `central/services/api/mail.py` check the capability, and then read the record on a system path. A team with a server on a free trial cannot turn mail on.

## States

```text
Pending -> Active <-> Suspended
   |         |
   +---------+--> Archived
```

| State | Meaning |
|---|---|
| Pending | Central saved the record, and Mailroom did not confirm the tenant. **Last Error** shows the reason. |
| Active | Mailroom holds the tenant. The Team can use it. |
| Suspended | The Team is suspended. Mailroom turned the domains of the tenant off, so the mail server does not take mail for them. The data stays. |
| Archived | The Team turned mail off. Mailroom closed the tenant and deletes its data. The record stays for the operator, without the secret. |

A Team has at most one tenant that is not Archived in each mail region.

## Operation

Turn mail on: Central saves a Pending record and commits it, then asks Mailroom for a tenant with the record name as the reference. When Mailroom answers, the record gets the tenant ID, the secret, the mail host, and the JMAP URL, and becomes Active. If the call fails, the record stays Pending. The same request, or **Retry Setup** in Desk, repeats the call. Mailroom returns the same tenant for the same reference, so a repeat is safe.

Send limits: Central creates each tenant with `custom_send_limits`, so the Team selects the daily send limit of each account and the limit that a new account starts with. Mailroom holds both. A tenant that Mailroom does not let set send limits shows no limit controls in the console. An operator turns this on with **Tenant May Set Send Limits** on the Mail Tenant in Mailroom.

Send limit ceiling: the Team pays after it sends, so Central limits the daily send limit that a Team can select. The ceiling is **Max Daily Send Limit** on the record, or the one in Mail Settings when the record has 0. The console shows only the limits up to the ceiling, and Central refuses a higher limit. To let one Team select a higher limit, set **Max Daily Send Limit** on its record. An account that already has a higher limit keeps it until someone changes it.

Storage limits: the Team selects the storage limit of each account and the limit that a new account starts with. Mailroom holds both. Central creates each tenant with the limits from Mail Settings: **Max Accounts** as the number of accounts, **Max Accounts** multiplied by **Disk per Account (GB)** as the **Total Disk Quota**, and **Disk per Account (GB)** as the storage limit of a new account. The accounts and groups share the total: the console makes the storage limit of an account mandatory and shows the largest limit that the account can have. A new account takes the default storage limit. When a tenant has no default, the console asks for one before it creates an account. Central does not store these limits. To change them for one Team, edit its Mail Tenant in Mailroom. A change in Mail Settings applies to new tenants only.

Turn mail off: Central refuses while the tenant is Suspended, and while it holds a domain, so one request cannot delete mailboxes. With no domains, Central archives the tenant at Mailroom with its data and sets the record to Archived. An archived reference cannot be used again, so mail turned on again in that region is a new tenant.

Suspend and resume: `Team.suspend` suspends each Active tenant of the Team at Mailroom, and `Team.unsuspend` resumes each Suspended tenant. If Mailroom or its mail server fails, the action fails with the error and the tenant keeps its status. Repeat the action.

Archive a team: a Team with a tenant that is not Archived fails the archive check **mail**. Turn mail off in each mail region first.

Desk actions on the record:

| Action | When | Result |
|---|---|---|
| **Retry Setup** | Pending | Repeats the Mailroom call. |
| **Suspend**, **Resume** | Active, Suspended | Suspends or resumes this one tenant at Mailroom. |
| **Rotate Secret** | Active, Suspended | Gets a new secret from Mailroom and saves it. The old secret stops at once. |
| **Archive** | Not Archived | Closes the tenant at Mailroom with its data. This cannot be undone. For a Pending record, Central asks Mailroom for the tenant of the record name, and closes it there when Mailroom holds one. |

## Validation

Tests are in `central/services/tests/test_mail.py`. They put a fake Mailroom at the HTTP boundary and cover the setup and its retry, a mail region that Mailroom does not serve, turning mail off, Team suspension, the capability on each route, the limits that Central sends for a new tenant, the send limits that Central passes to Mailroom, the send limit ceiling, the tenant of another Team, and the error text that a customer reads.
