# Trials Operator Guide

This guide is for the person who runs free trials and welcome credit from Desk. For the full behavior, read [Signups](../central/signups/SPEC.md).

## How a trial works

1. A customer signs up and gets a trial site. The site is free. It sleeps when nobody uses it.
2. The trial ends after **Trial Days**. Central closes the site: the site refuses every request, and its address redirects to Central's page with a link to Frappe Cloud. The server is not stopped. It sleeps when idle.
3. **Trial Deletion Days** later, Central deletes the server and its data.
4. Central emails the team before the end, at the end, before deletion and at deletion. See [When Central sends trial emails](#when-central-sends-trial-emails).
5. If the team adds a payment method before the end, the trial becomes a paid site. After the end, the team chooses a plan and adds a payment method in the console, and the site opens again. Billing starts.
6. Until deletion, the team can download the site's data from the console: the database, the public files, the private files and the config, which holds only the encryption keys.

### When Central sends trial emails

Times are India time.

| Email | Time |
|---|---|
| Site not opened yet (`trial_unopened`) | 14:00 |
| Product tips (`trial_tips`) | 14:00 |
| Product check-in (`trial_check_in`) | 14:00 |
| Trial ends soon (`trial_expiring`) | 14:00 |
| Site will be deleted soon (`trial_deletion_soon`) | 14:00 |
| Trial ended (`trial_ended`) | When the site closes: after midnight, or at once after **End Trial Now** |
| Trial deleted (`trial_deleted`) | After midnight, when the server is deleted |
| Trial converted (`trial_converted`) | At once, when the team adds a payment method |

A team that pays before 14:00 gets no warning that day. When the email step fails for a trial at 14:00, Central tries that trial again at 15:00.

A team without a payment method can only have free trial sites. To create any other server, it must add a payment method.

## Before launch: check these settings

| Where | Field | Value |
|---|---|---|
| Billing Settings | Grant Welcome Credits | Off. A product signup gets a free trial site, not credit. |
| Billing Settings | Welcome Credit Amounts | Used only when Grant Welcome Credits is on |
| Billing Settings | Validity (Days) | 60 |
| Billing Settings | Provision Teams as Trial | Off. This is for staging only. |
| Plan | Available on Trial | On for each active plan that signup may select. The cheapest eligible marked plan is selected, unless the Product sets a Trial Plan. Its disk must fit the trial image. A marked plan is a trial plan: no paid server is created on it or resized to it, and the customer never sees its price. |
| Plan | Console Only | On for a plan that only direct signups in the console may buy, such as a launch offer. A trial site never converts onto it, and the in-app billing panel in Pilot does not list it. |
| Central Settings, Trials tab | Trial Days | 7 |
| Central Settings, Trials tab | Trial Deletion Days | 7 |
| Central Settings, Trials tab | Trial Notice Days | 2 |
| Central Settings, Trials tab | Trial Servers Limit | 1, counted across all teams of one owner |
| Central Settings, Limits tab | Require Payment Method for Servers | On |
| Central Settings, Trials tab | Trial Idle Shutdown (Minutes) | 10 |
| Central Settings, Trials tab | Trial Deep Sleep After Idle (Minutes) | 0, which turns deep sleep off. When set, it must be longer than Trial Idle Shutdown. |
| Central Settings, Trials tab | Trial Coma After Idle (Minutes) | 0, which turns coma off. When set, it must be longer than Trial Deep Sleep After Idle. A server wakes from coma more slowly. |
| Region | FrappeMail Service | Enabled, with its Mailroom tenant set. Keep enough free mailboxes, because an empty pool stops new trials. See [Mailroom mailboxes](INTEGRATIONS.md#mailroom-mailboxes). |
| Plan of a trial server, CPU Burst section | Trial Baseline vCPUs | 0.25. The server bursts to Burst vCPUs, or else to the plan's vCPU. 0 gives a trial server the same CPU as a paid server. |
| Plan of a trial server, CPU Burst section | Burst Window (Minutes) | 15 |
| Region | FrappeMail Service | Enabled. Keep enough free mailboxes, because an empty pool stops new trials. |

A Product can have its own Trial Days and Trial Deletion Days. Leave them at 0 to use Central Settings.

A trial gives the customer the site only. SSH, the web console, Pilot and snapshots open when the trial converts. An operator keeps them. See [Server access](../central/signups/SPEC.md#server-access).

Only a product signup gets a free trial. A direct Central signup adds a card and buys its servers. The entry Trust Tier Level's spending cap must be at least the monthly price of the cheapest paid plan, because a trial on a trial plan converts onto a paid plan. Otherwise a card leaves the trial held instead of converting it.

## Common tasks

| Task | What to do |
|---|---|
| Find trial sites | Open the **Site** list. Filter by **Trial State**. Blue is Active, orange is Ended, green is Converted, gray is Deleted. |
| Give a customer more time | Open the Site. Click **Trial > Extend Trial** and enter the days. An ended trial starts again without its AI key, which was revoked when it ended; the Site says so and the team creates a key in the dashboard. |
| Give a trial more AI spend | Open the **AI Trial Key** record of its server (status Assigned). Click **Raise Cap** and enter the new USD cap; Grove applies it on its next sync, a minute or two. A key that is converting, converted or revoked is not raised here: a converted key is the team's, capped from its dashboard. |
| Give trial AI keys a new secret | Open the **AI Trial Key** record and click **Rotate Key**, or click **Rotate Keys** in the list and select the keys: **Converted keys**, which a team holds since its trial converted, **Remaining keys**, which are the Available and Assigned keys, or both. Only the remaining keys are selected at first. Grove gives each key a new secret, and the old secret stops at the gateways within a minute or two. The key keeps its cap and its spend. **Rotation** shows the step: **Rotating** waits for Grove, **Pushing** waits for the server of the key. One job on the long queue does both steps for a key. A running server takes the new secret at once. Central does not wake a sleeping server and does not start a stopped server. Such a server takes the new secret within some minutes after it next runs, and its AI calls fail until then. **Last Error** shows why a rotation waits. Central tries a failed rotation again every hour. A revoke comes first: a key that is revoked, by hand or after its days, drops its rotation. Central does not rotate a converted key that its team revoked at Grove. |
| Give a product's trials their own AI models | Make a Model Group at Grove in the trial geography. Open **AI Settings > Trials** and name it in the product's **Trial Products** row. Keys minted after that are in it on top of the team's catalog; the keys already in the pool are not. A product with no row, or a pool size of 0, boots its trials without an AI key. |
| End a trial now | Open the Site. Click **Trial > End Trial Now**. The site closes today and its AI key is revoked. |
| Keep the backup of a closed trial now | Open the Site. Click **Trial > Keep Backup Now**. Central queues a job that gives the server its backup bucket and asks Pilot for a backup, which Pilot uploads there. Backup Taken On shows when Central asked. A failure shows in Trial Error. |
| Stop keeping trial backups | Set **Pause Trial Backups** in Central Settings. Closed trials get no backup until you clear it. Then the next daily run keeps the backup of every closed trial that has none. **Keep Backup Now** still works. |
| Keep a deleted trial's backup longer | Open the Site. Click **Trial > Keep Backup Longer** and enter the days. |
| Delete a deleted trial's backup now | Open the Site. Click **Trial > Delete Backup Now** and confirm. Central deletes the bucket and frees the address. |
| Convert a trial without a payment method | Open the Site. Click **Trial > Convert Trial**. Billing starts on the paid plan, and a closed site opens again. The plan must fit the team's spending limit. If it does not, Desk shows why and the trial stays open. |
| A customer converted; where is their AI key | Open the **AI Trial Key** record of their server. **Converted**: the team holds the same key at Grove, titled by the site, and sees it in the dashboard. **Conversion Failed**: Grove refused or could not be reached three times; the key is revoked (the **Revoked** box ticks once Grove has it, retried hourly until then) and the team creates its own key in the dashboard. The record's **Last Error** is what Grove answered; the Error Log named "Trial key converting failed" has the traceback. |
| Fix a failed trial step | The Site shows the error in red at the top. Click **Trial > Retry Trial Step**. After 14:00 it also sends today's trial email. If it fails again, open the Error Log named "Trial step failed". |
| Give a beta user credit | Open the **Team**. Click **Grant Credit**. Enter the amount in the team's currency, the days it is valid, and a note. The team gets no welcome credit after this. |
| Let a team create servers without a card, for a demo | Turn off **Require Payment Method for Servers** in Central Settings. Turn it on again after the demo. |
| See what trials cost | Open the **Trial Sites** report. It shows sites by product, month and state, with their cost. |
| See a team's trials | Open the Team. The **Site** link in Infrastructure lists its sites. |

## What the customer sees

| When | Customer sees |
|---|---|
| New Server page, no payment method | A **No payment method** row in the summary, above **Create server**. It names the welcome credit when it is on. **Add** opens the payment dialog. **Create server** stays on: a click marks the row and opens the same dialog. After the user adds a method, the row shows **Payment method added** and the user clicks **Create server** again. |
| Onboarding, payment step | A **Billing country** field, saved when picked, which sets the currency. Then the welcome credit offer in that currency when it is on, that adding a payment method does not charge it, and an **Add payment method** button. It asks for the other billing details first when they are missing. |
| Trial ending, ended, deletion soon, deleted | An email and a notice in the **Trial** category. Customers can turn the email off for the Trial category, or send it as a digest, in their notification settings. Trial ended, deletion soon and deleted are critical. They are emailed at once, even when the customer picks a digest. When a customer turns the Trial email off, only the team owner still gets them. |
| Site's in-app billing panel | A notice above the plan with the days left and the end date, and one **Upgrade** button. Upgrade shows the paid plans with the cheapest one selected, then the billing details when they are missing, then the payment step. Adding a payment method converts the trial: the server moves to the chosen plan, billing for that plan starts, and full server access opens. |
| Console resize dialog on a trial server | The same plan list, then an **Add payment method** button. |
| Console resize dialog on an ended trial | The deletion date, the plan list and **Add payment method**. When the team already has a card, a member with `billing:manage` sees **Upgrade from trial** instead. The plan chosen here keeps the site: once the payment method is active, the site moves to that plan and opens again, also when the customer closed the dialog. A card added somewhere else does not open an ended trial that has no plan chosen. |
| Servers page or Billing page with an ended trial | A red notice with the deletion date, **Upgrade from trial**, which opens the resize dialog, and **Download my data**, which takes a backup and shows a download button for each file. |
| The site address of an ended trial | Central's "This free trial has ended" page, through a redirect. It says your admin can upgrade from the trial or download its data in Frappe Cloud. **Go to Frappe Cloud** opens the trial ended page, which shows only **Upgrade from trial** and **Download your data**. It also links to support. |
| The site address after Central deleted the trial | Central's "This site was deleted" page, through a redirect, for Trial Deleted Page Days (0 uses 7). No other team can take the name until then. Then the name is free. |
