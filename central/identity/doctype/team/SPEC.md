# Team

## Network identity

Each Team has one permanent numeric tenant ID for Atlas network isolation. The Team name remains the customer-facing label.

## Allocation

Central assigns the ID when it inserts a Team. It replaces any caller-supplied value. IDs range from 1 to 4294967295. Zero belongs to infrastructure.

The Framework naming series `TENANT-ID` serializes allocation in the Team transaction. A rolled-back allocation can be reused. A committed allocation is never decremented, including after Team deletion.

Schema setup creates the series before concurrent customer requests. It advances past preserved IDs without lowering the existing counter. Gaps are valid.

The field uses Int with length 20 to store the full range. The controller adds the database uniqueness constraint after legacy zero values are filled.

## Changes and access

The tenant ID is read-only in Desk. Saving a Team cannot change its tenant ID, including as an operator. Renaming the Team label preserves it.

Existing Team permissions still apply to reads and writes. A tenant ID does not grant authority. Regional callers must resolve authorization through Central IAM.

## Migration

Pause Team creation and resource mutations during the migration. Run the registered `backfill_team_tenant_ids` patch after model sync.

The patch checks preserved IDs for range and duplicates before assigning missing IDs. It retains Team names, memberships, and billing references.

If an unassigned Team owns a non-terminated Virtual Machine or Site, the patch stops with a readable error. Verify regional ownership and restore the mapping before retrying. Do not infer ownership from a display name.

The patch can run again without changing assigned IDs. It calls the controller schema hook to install the uniqueness constraint after the backfill.

For a fresh installation, schema setup creates the empty series and the uniqueness constraint. No backfill is needed.

## Validation

Run `central.tests.test_team_tenant_id` through Pilot. Tests cover caller input, immutability, database uniqueness, full-range storage, concurrent allocation, counter preservation, and migration checks.

Run the existing IAM tests to check that Team capability rules still apply. No capability or permission bypass is added by tenant allocation.

Run `central.tests.test_team_lifecycle` for status changes, archive, suspension and impersonation.

## Status

A Team is `Active`, `Suspended` or `Archived`. IAM resolves grants only for an `Active` team, so members of a suspended or archived team lose access at once. Only a System Manager can change the status in Desk. A team member cannot change it by saving the Team. The only exception is `Team.archive`. The lifecycle actions live in `TeamLifecycle` (`lifecycle.py`), which `Team` inherits.

## Archive

The owner archives a team from the console (Settings > Team > Archive). A System Manager uses **Archive Team** on the Team form. Both call `central.api.teams.archive_team`, which needs `team:delete`. Central does not delete a team for a customer. It keeps every record for billing and audit.

`central.identity.doctype.team.archive.get_archive_checks` lists what must be true first. `central.api.teams.get_team_archive_checks` returns the same list to the console, with the credit balances that archiving forfeits. The console shows each failed check with a link to the page that fixes it, and warns about the credit.

| Check | Passes when | Console link |
|---|---|---|
| `servers` | Every Virtual Machine of the team is `Terminated`. | Servers |
| `snapshots` | No enabled snapshot Subscription remains. | Snapshots |
| `buckets` | No enabled bucket or service Subscription remains. | Object storage |
| `add_ons` | No other enabled Subscription without a server remains, such as a public address. | Billing |
| `invoices` | No Billable Invoice is `Open` or `Overdue`, and no `Draft` remains from a closed month. | Invoices |
| `final_bill` | The current month's Draft has no charges, or the team has an active Payment Method to collect them. | Billing |

When the checks pass, archiving does these steps in order:

1. It stops the team's AI keys at Grove. Each live key gets a cap of 0, so it spends nothing. Every one is then revoked, in one call. A Grove failure stops the archive, and the team stays Active.
2. It revokes pending invitations.
3. It sets the status to `Archived` and adds a comment that names the user.
4. It sends the `team_archived` email to the owner.

The month-end run collects the current month's Draft with the card on file. To restore a team, a System Manager uses **Restore Team** on the Team form (`central.api.teams.restore_team`). Restoring does not bring back revoked AI keys. The Team list shows Active in green, Suspended in orange and Archived in gray.

## Suspension

A System Manager suspends a team with **Suspend Team** on the Team form, for abuse, fraud or a legal hold, and must enter a reason. Suspension blocks Billing too, because paying does not lift it. Unpaid invoices go through dunning, which leaves the team Active so the owner can pay. `central.api.teams.suspend_team` calls `Team.suspend`, which does these steps in order:

1. It stops every Running server of the team that has a regional identity, through the usual server stop command.
2. It suspends the team at Grove, so its AI keys stop working. Unlike archive, this can be undone.
3. It rotates the key of each bucket through Cargo, which has no way to pause a key. The old key stops working at once. Only staff can read the new one while the team is suspended. It also queues a new key for the backup bucket of each live server. That key stays in Cargo.
4. It sets the status to `Suspended` and adds a comment with the operator and the reason.
5. It sends the `team_suspended` email to the owner. The email does not include the reason.

**Unsuspend Team** (`central.api.teams.unsuspend_team`) sets the status back to `Active`, lifts the suspension at Grove, adds a comment and sends the `team_unsuspended` email. The servers stay stopped, and the owner starts them from the console. Within 10 minutes after a server runs again, Central sends it a new key for its backup bucket. The owner rotates each bucket key in the console to get a key they can read.

`my_teams` lists a suspended team with its `status`, and the team switcher marks it Suspended. When the active team is suspended, the console shows a notice with a link to support instead of its pages. The console selects an active team first when it picks one for the user.

Billing suspension is separate. Dunning marks a Subscription as `Suspended`. It does not change the Team status.

## Impersonation

A System Manager or a Support Operator uses **Impersonate Team Owner** on the Team form to see the console as the customer sees it. The operator must enter a reason. `central.api.teams.impersonate_team_owner` adds a comment on the team with the operator and the reason, and returns `/dashboard/servers?view_as=<team>`. By default it sends the `team_impersonated` notification email to the owner, and the comment records it. The operator can clear **Email the owner** to send no email, for example during an abuse review. The email does not include the reason. The console keeps `view_as` for the browser tab only, passes it to `my_teams`, and shows a banner with an **Exit** button. `my_teams` adds the team only for a System Manager, or for a Support Operator with an open support session on it. When an operator opens a server that is not on their own team, the console page shows **Open as <team>**. `central.api.servers.get_server_owner` finds the team, and the button opens the same dialog and calls `impersonate_team_owner`.

| Operator | Access in the console | Exit |
|---|---|---|
| System Manager | The operator bypass. Every action of the owner is available, and changes apply to the team. | Goes back to the team in Desk. |
| Support Operator | A two-hour `Support Session` with read-only capabilities. The team must be `Active`. | Ends the session, then goes back to the team in Desk. |

[Support Sessions](../../../../spec/IAM.md#support-sessions) describes the session and its grant. A Support Operator also sees **Billing Summary** and **Sync to Helpdesk** on the Team form. Credit, invoice cut, charge waiver, suspend, archive, and restore stay System Manager actions.

## Credit adjustment

A System Manager uses **Adjust Credit** on the Team form to correct a wallet, for example to give goodwill credit or to take back credit given by mistake. The operator selects **Credit** or **Debit**, enters the amount in the team's billing currency, which the dialog shows, and enters a reason. A team without a billing currency cannot be adjusted. `central.billing.api.admin.teams.adjust_team_credits` books one Credit Ledger Entry with the reference type `Admin` and the reason as its note. This credit does not expire and does not count as the welcome credit. A debit larger than the wallet balance fails. For promotional credit that expires, use **Grant Credit**, described in [the signups specification](../../../signups/SPEC.md). To take the charges of an outage off the bill, use **Waive Charges**, described below.

## Invoice cut

A System Manager uses **Cut Invoice Now** on the Team form to bill the team before the month ends, for example before an address change or an account closing. The operator enters a reason. The cut bills the days of this month that no invoice bills or forgives yet, up to the end of today, and collects at once: wallet credits pay first, then the saved payment method is charged today. A cut is charged on the day it opens, also a cut that is held and opens later. The month-end invoice bills the rest of the month. A cut never breaks a commitment: the month-end invoice judges the whole month and makes up a discount the cut missed. The cut refuses, and makes no invoice, when the invoice would be held: missing billing details, customer records not in the accounting system yet, or a GSTIN not checked yet. It also refuses when the credits do not pay all of the cut and the team has no payment method. Each message tells the operator what the customer must do. [The billing architecture](../../../billing/ARCHITECTURE.md) describes the cut and what a cancel of a cut does.

## Charge waiver

A System Manager uses **Waive Charges** on the Team form when a service of the team was down. It opens a new Billing Waiver for the team. The operator selects the subscriptions, the first and the last waived day, and a reason. Both days are included. The invoices do not bill the plan price or the usage of those subscriptions on those days. An invoice shows the waiver when the waiver takes a charge off it: a day with a plan, or a day with usage. For each service, the invoice shows each run of consecutive days on which the waiver took a charge off it, with the plan price waived for those days and the reason. When the waiver is saved, the team's unpaid invoices that bill one of those days are issued again without them. This includes a later invoice that billed usage that arrived late for one of those days. A paid invoice that bills one of those days refuses the waiver: the message names the invoice and tells the operator which days to leave out and to use **Refund Part** on it for the rest. A saved waiver cannot change. **Cancel Waiver** on the waiver cancels it and issues again each unpaid invoice that applied it, so the new invoices bill those days. This includes a later invoice that left out usage that arrived late for one of those days. A paid invoice that applied the waiver refuses the cancel. A waiver and an invoice of the team are not made at the same time: one waits until the other is saved. [The billing architecture](../../../billing/ARCHITECTURE.md) describes the incident waiver.
