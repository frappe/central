# Signups

## Purpose

The Signups module holds what a new customer gets: the [Product](doctype/product/SPEC.md) they sign up for, the free trial, the welcome credit, the record of consent and affiliate referrals. Operators start with the [Trials operator guide](../../spec/TRIALS_OPERATOR_GUIDE.md).

## Welcome credit

Grant Welcome Credits is off by default, so no team gets a welcome credit: a product signup gets a free trial site instead, and every other server needs a payment method. When an operator turns it on, a Team gets the welcome credit when its first payment method becomes active, not at signup. The credit is granted once for each owner across all of the owner's Teams. It is also granted once for each card or UPI ID, so a person with two emails and one card gets one credit. The payment method keeps the gateway's identity for the instrument in Instrument Fingerprint: the Stripe card fingerprint or the Razorpay UPI ID. Razorpay gives no card fingerprint, so a Razorpay card is identified by its network, issuer, last four digits and expiry. The welcome credit's Credit Ledger Entry keeps the same value in a unique column, so two owners who add the same card at the same time also get one credit.

A Team that had a free trial gets no welcome credit, because the trial site is its free start. A card still converts its trial site. `is_welcome_credit_due` holds this rule.

| Billing Settings field | Value on a new install |
|---|---|
| Grant Welcome Credits | Off |
| Welcome Credit Amounts | 10 USD, 1000 INR |
| Validity (Days) | 60 |

A new install seeds these values once. Change them on an existing site in Billing Settings. A currency with no amount gets no credit. A staging trial team (Billing Settings, Provision Teams as Trial) still gets its credit at signup, because it runs servers on credit before it has a payment method.

### Operator credit

A System Manager can grant credit from the **Grant Credit** action on a Team, for example 100 USD to a beta user. The operator sets the amount in the Team's billing currency, the validity in days and a note. The credit is available at once. It counts as the owner's welcome credit, so the Team gets no welcome credit later.

## Trials

A trial site is a site from a Product's signup flow, for a Team that has no active payment method and has never paid. A direct Central signup has no free trial: it lands in the console, adds a payment method and buys its servers. Only a signup link with `?product=` opens the onboarding pages, and `create_trial_site` needs a product. It runs free for a set number of days. The trial state is on the Site, in the **Trial** section.

A Team has paid when it has a Subscription, or an Invoice that is not Draft or Cancelled. Such a Team gets no free trial, also when its payment method has expired or failed. So a Team with unpaid invoices cannot open free servers. A Team with an active payment method gets no free trial either. When such a Team follows a signup link, the signup page does not ask for a site name. It says that the Team buys its servers and links to the New Server page.

### Configuration

| Field | Where | Meaning |
|---|---|---|
| Trial Days | Central Settings (Trials tab), and Product | Days a trial site runs from when Central records it. A Product with 0 uses Central Settings. |
| Trial Deletion Days | Central Settings (Trials tab), and Product | Days an ended trial site stays closed before its server is terminated. A Product with 0 uses Central Settings. |
| Trial Notice Days | Central Settings (Trials tab) | Days before the end date, and before the deletion date, that the warning email goes out. |
| Trial Backup Retention Days | Central Settings (Trials tab) | Days Central keeps the data of a trial that it deleted on its deletion date. 0 uses 90. See [Data after deletion](#data-after-deletion). |

Example: Central Settings has Trial Days 7 and Trial Deletion Days 7. Product `raven` has Trial Days 14. A Raven trial runs 14 days, closes, and is terminated 7 days later.

### Operation

Central records the site when the region first reports its machine with an address, a few minutes after the request. The trial starts then. It does not wait for the customer to open the site, so a trial that the customer leaves also ends.

A free-trial server also boots with a Grove key from the pool [AI Settings](../services/doctype/ai_settings/SPEC.md) keeps for its product, or with one Central mints for the creation when that pool is empty, so the site's apps can call AI before the team has AI of its own.

| Trial State | When | What Central does |
|---|---|---|
| Active | Central records the site and its creation request is a free trial | Sets Trial Ends On. When the Team added a payment method before Central recorded the site, the site converts at once. |
| Converted | Central records the site and its creation request is not a free trial | Nothing. The site is not a trial. |
| Ended | Trial Ends On is reached | Closes the site and sets Trial Deletes On. The server keeps running. See [Closed site](#closed-site). |
| Deleted | The server is Terminated: on Trial Deletes On, or when the customer terminates it earlier | On Trial Deletes On, asks for a normal terminate action each day until the server is Terminated. A server with termination protection on is kept, and Trial Error says why. Sets the state when the server is Terminated, so the owner can start a new trial at once. |

The `Trial` class in `central/signups/trial.py` owns these states. Every change goes through `Trial.move_to`, which refuses a change that its transition table does not allow. Two daily jobs run the trials. Their times are in system time (Asia/Kolkata).

| Job | Time | What it does |
|---|---|---|
| `central.signups.trial.run_trials` | 00:00 | Moves each site: converts a paid trial, ends a trial on Trial Ends On, closes the site, keeps the backup and deletes the trial on Trial Deletes On. It sends no email itself. The close job that it queues sends `trial_ended`, and the delete sends `trial_deleted`. |
| `central.signups.trial.send_trial_emails` | 14:00, and 15:00 | Sends each Active or Ended trial the email that is due today: `trial_unopened`, `trial_tips`, `trial_check_in`, `trial_expiring` or `trial_deletion_soon`. At 14:00 most customers are in their working day. First it converts a trial whose team added a payment method since midnight, so that team gets no warning. A trial that converted earlier in the day gets no email. The 15:00 run retries a trial whose step failed at 14:00. It sends nothing twice, because each email goes once. |

Each email goes once, and Trial Last Notice records the last one. Both jobs send their emails in background jobs of 50, so a busy run does not fill the job queue. An email that fails to send leaves an Error Log titled "Trial email failed" and does not stop the others.

| Event | Sent by | Sent |
|---|---|---|
| `trial_unopened` | `send_trial_emails`, 14:00 | Once, from the day after the site is ready, when nobody has opened it. Not sent when a warning, a tips or a check-in email is due. |
| `trial_tips` | `send_trial_emails`, 14:00 | Once, on the Send on Day of the product's note, counted from the day the trial starts. Only for a product with a note for it. Not sent when a warning or a check-in email is due. |
| `trial_check_in` | `send_trial_emails`, 14:00 | Once, on the Send on Day of the product's note. Only for a product with a note for it. Not sent when a warning is due. |
| `trial_expiring` | `send_trial_emails`, 14:00 | Trial Notice Days before Trial Ends On, and again on the last day unless the Product has One Trial Ending Email on. |
| `trial_ended` | The close job, after `run_trials` at 00:00 or **End Trial Now** | When the close job has closed the site, not when the trial ends |
| `trial_deletion_soon` | `send_trial_emails`, 14:00 | Trial Notice Days before Trial Deletes On, and only after `trial_ended` went out. So it never comes before `trial_ended`, and never twice. When the site never closes, it is not sent. |
| `trial_deleted` | `run_trials`, 00:00 | When the server is terminated. Its button opens the signup page of the same product. With a kept backup, it says until when the backup is kept, and the email adds a second button, **View backups**, to the Backups tab of the terminated server (`/servers/<server>/backups`). |
| `trial_converted` | The conversion, at once | When a payment method converts the trial |
| `ai_key_handover_failed` | The AI key handover job, at once | When the converted trial's AI key could not be handed to the team and is revoked. Its button opens the LLM page, where the team creates its own. |

The `trial_expiring` email links to the server's Upgrade dialog (`/servers/<server>?action=resize`). The `trial_ended` and `trial_deletion_soon` emails link to the trial ended page (`/trial-ended`). See [Trial ended page](#trial-ended-page). They also say how to download the site's data and how to contact support. That dialog saves a plan and adds a payment method. For an Ended trial, the plan saved there is the choice to keep the site. See [Billing and conversion](#billing-and-conversion).

A Product can add its own paragraph to each email and show its own logo and name. See [Product emails](doctype/product/SPEC.md#emails). These events are in the **Trial** notification category. A user can turn the email or the in-app notice for this category off in their notification settings. Each event goes to the Team members who hold `billing:view`.

### Closed site

When a trial ends, Central closes its site at the regional proxy and keeps the server. The close does not call Pilot, so it does not wake the server. Central does three things:

1. It routes each site label of the Site (`Site Domain`, Route Type Site) to the URL of Central's page `/site-unavailable?state=closed&site=<address>` (`SiteDomain.get_site_address`). The regional proxy then redirects every request of the site address to that page with `302`. The page says that the admin can keep the site or download its data, and links to Frappe Cloud and to support.
2. It routes the `site-` address that the region routes from its label to the same page (`SiteDomain.apply_site_host_route`). The proxy reads this route before it routes the label to the server. `remove_server_routes` removes it when the server is terminated.
3. It removes the proxy route of each custom domain of the Site. The proxy passes the TLS of a custom domain through to the server, so it cannot redirect it. A request to the custom domain of a closed site gets no answer.

No request reaches the server, so it stays asleep. To open a site, Central also removes `maintenance_mode` and `allow_reads_during_maintenance` from its site config, because a trial that closed before Central closed sites at the proxy has them set.

The server is not stopped. It sleeps when idle, as every trial server does, so it costs the same as a stopped server. Operators keep SSH, the console and Pilot, and Central can take a backup of the site. See [Data download](#data-download).

| Step | What Central does |
|---|---|
| Trial ends | Queues the close job. It sets Trial Site Closed, routes the site addresses to the closed page, removes the custom domain routes and sends `trial_ended`. On failure it sets Trial Error, and the daily job closes the site again. A failed route stays on its Site Domain, and `retry_failed` sends it again. |
| Trial converts | The conversion job removes both keys, clears Trial Site Closed and routes the site addresses and custom domains to the server again, before the server moves to its paid plan. On failure it sets Trial Error, and the daily job tries again. |
| Operator extends an ended trial | Queues a job that removes both keys, clears Trial Site Closed and routes the site addresses and custom domains to the server again. The daily job tries again while the field is set. |
| Trial Deletes On | Terminates the server, as for every trial. |

When the server of an Ended trial is stopped, not asleep, it serves nothing and traffic does not wake it. To open such a site again, Central starts the server first, because Pilot answers only on a running server. When an Ended trial with a stopped server is extended before it is closed, Central starts its server.

A free trial server is burstable when its plan sets Trial Baseline vCPUs. It can always use that baseline and can burst to the plan's Burst vCPUs, or else to the plan's vCPU, averaged over the plan's Burst Window. The region places the server by its baseline, so trials take less host capacity. A Trial Baseline vCPUs of 0 gives a trial server the same CPU as a paid server on the plan. The setting applies only to new trial servers.

A free trial server sleeps after Trial Idle Shutdown. When Trial Deep Sleep After Idle is set, the region also moves the saved memory of the sleeping server to object storage after that time. When Trial Coma After Idle is set, it then moves the disk too. Both times count from the last request. Only a server with at most 4 GiB memory and 50 GiB disk gets them. A server wakes more slowly from deep sleep, and most slowly from coma. These settings apply only to new trial servers. Conversion turns all three off.

### Data after deletion

When Central closes an ended trial's site, the job `keep_backup` gives the server its backup bucket, as a paid plan with storage does (`create_bundled_bucket`, then Pilot's `s3` setting). Then it asks Pilot for a backup of the site and sets Backup Taken On on the Site. Pilot uploads the backup to the bucket itself, in the layout the Backups tab reads, so no backup file passes through Central. Pilot's scheduled backups also go to the bucket until the server is terminated. A failure sets Trial Error on the Site and leaves an Error Log titled "Trial backup keep failed" that links to the Site. The daily job tries again while the trial is Ended. When a retry finds a backup in the bucket, for example after Pilot finished the upload of a request that timed out, it counts that backup as kept. A trial that ended before 2026-12-13 gets no kept backup, so the servers of the trials that were already closed do not all wake at once. To stop new backups, an operator sets Pause Trial Backups in Central Settings. Trials then close and delete as before, without a kept backup. When the operator clears it, the next daily run keeps the backup of every closed trial that has none. When Central deletes a trial on schedule and the bucket holds no backup, it leaves an Error Log titled "Trial backup missing" that links to the Site, and deletes the empty bucket on the next daily run.

When Central terminates an ended trial's server on Trial Deletes On and Pilot uploaded a backup to the bucket, Central sets Backup Deletes On on the Site to today plus Trial Backup Retention Days (90 when the value is 0). Until that day:

- A team member with `server:snapshot` downloads the backup in the console: **Servers**, the **Terminated** tab, the server, then its **Backups** tab.
- For **Trial Deleted Page Days** (Central Settings, 0 uses 7), the site labels stay on the regional proxy and redirect to Central's page `/site-unavailable?state=deleted&site=<address>`. No other team can take the name in that time. Then `release_held_routes` removes the labels, so the proxy keeps no entry for old sites. See [Site Domain](../infrastructure/doctype/site_domain/SPEC.md#operation).

On Backup Deletes On, the daily job `delete_expired_backups` empties and deletes the bucket and clears Backup Taken On. When the customer deletes the site before Trial Deletes On, Backup Deletes On is today: the address is free at once, and the next daily run deletes the backup. A bucket that holds no backup is deleted on the next daily run. A trial without a kept backup holds nothing, and its address is free at once. When the trial converts, Central deletes the trial backup and takes the bucket out of Pilot's settings, before the paid plan attaches its own bucket.

### Limits

| Request | What Central checks |
|---|---|
| A trial site from the signup flow, Team that has no payment method and has never paid | The Team's owner has fewer open trial sites (Active or Ended), pending trial site creations, and provisioned trial servers whose site Central has not recorded yet, across all the owner's Teams, than Central Settings, Trial Servers Limit. A new Team gives no new trials. No credit is needed. Otherwise Central refuses with `TRIAL_IN_PROGRESS`, which names the open trial. |
| Any other server | A Team with an overdue invoice, or a subscription that is Past Due or Suspended, is refused with `PAYMENT_OVERDUE`. Otherwise credit covers the server's monthly rate, or the billing profile is complete and the Team has an active payment method, or the Team pays by Manual Checkout and has already paid one invoice by gateway. Otherwise Central refuses with `PAYMENT_METHOD_REQUIRED`. With Central Settings, Require Payment Method for Servers off, a complete billing profile is enough. |
| Other added spend | A Team that is refused with `PAYMENT_OVERDUE` for a server cannot attach a public IPv4 address, take a snapshot, keep a daily snapshot, turn on AI, create an AI key, raise an AI key cap, create a bucket, or raise a bucket quota. It can still detach an address and lower a cap or a quota. |
| Start an Ended trial's server | Refused. The Team chooses a plan and adds a payment method in the Upgrade dialog, which converts the trial and starts the server. |
| Resize a trial server | Not done. A trial server has no subscription. On an open trial, `central.api.servers.resize_server` (which also needs `billing:manage`) and `billing_api.change_plan` keep the plan in Conversion Plan on the Site and resize nothing. The plan must be one of the trial's plan choices. `get_composed_config` returns `trial` and `trial_plans`. |

### Signup with an open trial

`central.api.sites.get_open_trial(team)` returns the owner's oldest open trial across all the owner's Teams, or null. The signup page reads it before it asks for a site name, so it can offer that site instead. It returns `site`, `server`, `address`, `url`, `product`, `product_title`, `product_logo`, `state`, `ends_on` and `deletes_on`. While the first site is still being set up, it returns only `state` (Setting up) and the product fields. A caller who cannot view the trial's Team gets the same fields only, so a site of another Team is not named. It needs `server:create`.

`central.api.sites.site_domain(team, product)` returns the zone a new site is named in and `suggested_subdomain`, a free name that the site name page fills in: the email domain without its suffix for a work email, or the first name for a free mail provider (`FREE_MAIL_PROVIDERS`), else the first numbered variant that is free, or null. A site name must have at least one letter, so a phone number is refused.

| Open trial | What the customer can do |
|---|---|
| Active | Open the site, and install another product's app there. |
| Ended | Keep the site, or terminate its server. A terminated trial is Deleted at once, so a new trial can start. |

### Another product's app on the open trial site

`TrialAppInstall` in `central/signups/app_install.py` adds a product's app to the owner's Active trial site, so one free site runs both products. The enabled Product gives the app (Signup App), the title, the logo, the Setup Messages and the landing page.

| Step | API | What happens |
|---|---|---|
| Start | `install_trial_app(product, team)` | Central reads the site's apps from Pilot. When the site has the app, it returns `success` and no task. Otherwise Pilot queues the install, and Central adds a comment on the Site with the Pilot task. |
| Progress | `get_trial_app_install(site, task_id, product, team)`, a POST every 3 seconds | Returns `status` (queued, running, success, failed, or unreachable when the site did not answer this time), `queue_position` and `started_at`. |
| Open | `login_site(name, product, return_to)` | Signs in on the Product's Landing Route, or on its Connector Route for an [AI connector sign in](doctype/product/SPEC.md#ai-connector-sign-in). |

| Failure | Customer sees | Operator sees |
|---|---|---|
| The site does not answer at start | "Your site did not answer. Wait a minute, then try again." | Error Log "Trial app install failed" |
| The site does not answer for 2 minutes of polls | "Your site stopped answering. Try again in a few minutes." | Nothing new. Pilot keeps the task. |
| The Pilot task fails | "CRM could not be installed on your site." with Try again and Open my site | Error Log and a comment on the Site with Pilot's reason |

### Server access

An open trial (Active or Ended) gives the customer the site, not the server. A free trial whose site Central has not recorded yet is locked too, because its creation request says it is a free trial. `VirtualMachine.require_server_access` refuses these routes with a permission error until the trial converts:

| Route | Entry point |
|---|---|
| Set the server's SSH keys | `VirtualMachine.set_ssh_keys` |
| Web console, SSH or TTY | `central.integrations.servers.get_console_url` |
| Pilot sign-in, also "Open server" in the site | `VirtualMachine.get_bench_login_url` |
| Snapshot, also the final snapshot on terminate | `central.api.snapshots.take_snapshot`, `submit_command` |
| Termination protection | `VirtualMachine.set_termination_protection` |
| GitHub connect for the server's Pilot | `GitHubConnectionAttempt.bind` |

A System Manager keeps access. A Team SSH Key sync skips a locked server, so its keys never reach it. The daily automatic snapshot skips a locked server too. A trial server starts with no SSH keys. Site sign-in (`claim_site`, `login_site`) stays open. The console registry returns `is_access_locked` on each server, so the console hides these actions.

`central.api.pilot.get_server_access` returns `is_locked` for the server of the calling Pilot credential. It is for Pilot, which must refuse the site's config edits and config downloads while the server is locked. A credential whose server is not linked yet reads as locked.

A team with a locked server also gets no LLM and no object storage, because both cost money. `central.signups.access.require_service_access` refuses `enable_ai` and `create_bucket`, the only ways in. The console shows the refusal message. A System Manager keeps access.

### Console

`central.billing.api.dashboard.account.get_billing_profile` returns `payment_method_required` and `welcome_credit` (`amount`, `currency`, `validity_days`, or null when the owner already had it). It also returns `open_trial`: the team's own oldest open trial (`state`, `server`, `site`, `deletes_on`, `product`, `product_title`, `plan`), or null. `server` and `site` are null for a caller without `server:view`. The Servers page, the Billing page and the onboarding payment step show it: an Active trial converts when the payment method is added. For an Ended trial, **Upgrade from trial** opens the Upgrade dialog, and **Download my data** opens the data download dialog. An internal Team never needs a payment method. When a payment method is required, the New Server page shows a payment row. **Add** on that row, or **Create server** without a payment method, opens the billing details dialog when they are missing, then the payment method dialog, on the same page. The welcome credit offer needs a billing currency, and the currency comes from the country (India pays in INR, every other country in USD). So the onboarding payment step asks for the billing country first and saves it to the billing profile. It fills India when the browser time zone is in India. It then names the welcome credit in that currency, says that adding a payment method does not charge it, and opens the same two dialogs, with the country already filled. On Billing, the main action for a new team is **Add card**. **Add credit** on the Wallet row tops up the prepaid wallet.

### Billing and conversion

A trial server has no subscription, so a trial creates no invoice. Central decides once, when the signup sends its creation request, whether the site is a free trial. It stores the answer in Free Trial on the Resource Action. Every later step reads that value and does not check the payment method again, so a card added or removed during creation does not change it. The daily backfill of missing subscriptions skips these servers too.

When a payment method of the Team becomes active, every trial of the Team that waits for payment becomes Converted (`Trial.is_waiting_for_payment`): each Active trial, and each Ended trial whose Conversion Plan is set. The end of a trial clears its Conversion Plan, so on an Ended trial it is set only when a member with `billing:manage` chose a plan after the end, in the Upgrade dialog or the in-app billing panel. That choice keeps the site. An Ended trial with no plan chosen stays Ended and closed, so a card added for one product does not open and bill a site the customer left. When the Team already has an active payment method, choosing the plan converts the trial at once. Its deletion date applies until then.

Central converts the trials one at a time, oldest first. Each one must fit the Team's spending limit: the trust-tier cap minus the monthly rate of its running subscriptions and of its converted trials whose servers are not terminated and have no subscription yet. The check runs under a lock on the Team, so two conversions cannot use the same part of the limit. A trial whose plan does not fit stays Active or Ended, with the reason in Trial Error, and the console says that the plan is above the spending limit. The daily job goes through open trials oldest first and converts it once the limit is raised.

A site becomes Converted in these steps:

1. Central records Trial Cost: the server's plan's monthly rate, divided by 30, for each day since Central recorded the site.
2. A running or sleeping server gets its subscription now. A stopped server gets it when it starts. A server on a trial plan gets it when it runs its paid plan, so the trial plan is never billed. Until then, `get_composed_config` returns `starting`, and the console resize dialog says the server is moving to its paid plan and checks again.
3. A background job moves a server on a trial plan to its paid plan with a normal resize, which also turns idle sleep and CPU burst off and starts the server. The resize has no subscription to re-lock, so the server opens its subscription on the paid plan when the resize is done. Before either step, the job opens a site that the trial closed. The job runs on the short queue with a 25-minute timeout, so the nightly close and backup jobs on the long queue do not hold a paid site closed. For a server on any other plan, the job turns idle sleep off in Atlas, gives the server the CPU burst of a paid server on its plan, and starts the server when it is Stopped. When the team pays while the trial's close job runs, the close job queues this job again, so the site does not stay closed. When a resize of the server is pending, the job writes a Trial Error and stops, because both jobs change the server's power. The daily job sends the conversion again.

A plan marked Available on Trial is a trial plan. Only a free trial site starts on one, and every paid plan list leaves it out (`get_server_plans`). A trial on a trial plan converts onto a paid plan: the Site's Conversion Plan, which the customer picks in the in-app billing panel or the console Upgrade dialog, or else the cheapest plan in the trial's plan choices (`Trial.get_conversion_plan`). The plan choices are the paid plans that the team may resize to, no smaller than the trial plan, cheapest first (`Trial.get_plan_choices`). A plan marked Console Only is never a plan choice, and the in-app billing panel in Pilot does not list it. A trial on any other plan converts on it.

A trial is priced at the catalog rate of the plan it converts to, in the team's currency and the server's region, which is the rate its subscription charges. The rate reserved on the creation request is not its price: the customer accepted no quote at signup, the currency at signup is a guess before the billing profile exists, and a subscription keeps its opening rate. The spending-limit check, the rate held for a starting server, Trial Cost and the Upgrade dialog all use this one rate (`Trial.get_monthly_rate`).

The plan menus of a trial server (the plan choices, console resize and in-app Change plan) leave out every plan with less vCPU or memory than the plan the trial was created on, because the product site needs at least that much (`get_trial_plan_floor`).

A Deleted trial is not converted, because its server is gone. Its Trial Cost runs to Trial Ends On.

### Upgrade dialog

The console's Upgrade dialog on a trial server is titled **Upgrade from free trial**, also while the converted server moves to its paid plan and right after. It lists the trial's plan choices with their monthly rates, with the Conversion Plan or the cheapest one selected. **Add payment method**, **Upgrade from trial** and, for a held trial, **Use this plan** save the selected plan. With an active payment method, saving the plan converts the trial. **Upgrade from trial** shows on an Ended trial when the Team has an active payment method. After the payment method is added, the dialog checks the trial again every 5 seconds for 2 minutes. The trial converts when the payment method becomes active, also when the customer has closed the dialog. While the server moves to its paid plan, the dialog says so. When the move is done, it says that the site is open again and offers **Open my site**, which signs the customer in to the site.

### Trial ended page

`/dashboard/trial-ended` is the console page for the active team's Ended trial. The closed site page (**Go to Frappe Cloud**) and the `trial_ended` and `trial_deletion_soon` emails link to it. It has no sidebar and shows only the deletion date and two actions:

| Action | Who can use it | What it does |
|---|---|---|
| **Upgrade from trial** | `billing:manage` (Owner, Admin, Billing) | Opens the Upgrade dialog. When the dialog closes after the conversion, the page says that the site is open again and offers **Open my site**. |
| **Download your data** | `trial:download` (Owner, Admin) | Opens the data download dialog. See [Data download](#data-download). |

A member without the capability sees who can do the action. A team without an Ended trial sees a link to the console.

### In-app status

`central.billing.api.billing_api.get_billing_summary` returns `trial` for the site on the calling server: `state` (Active or Ended), `can_keep` (Ended, the Team has an active payment method, and the caller has `billing:manage`), `held` (the trial waits for payment and the Team has an active payment method, so the spending limit holds it), `ends_on`, `days_left`, `deletes_on` and `plan`. `plan` is the plan the site converts to: `name`, `title`, `monthly_rate` (the plan's catalog rate in the team's currency and the server's region, which the subscription charges) and `currency`, or null when the site has no creation request. `trial` is null when the site has no open trial. The in-app billing panel also reads these values:

| Value | Meaning |
|---|---|
| `plan_change` in `get_billing_summary` | The pending resize of the server, such as the move to the paid plan. `plan` is the plan title. `progress_url` is the waiting page. It is null when no resize is pending. |
| `get_plan_options` on an open trial | The trial's plan choices, cheapest first. `selected` is the plan that the site converts to. |
| `change_plan` on an open trial | Keeps the chosen plan in Conversion Plan. It resizes nothing. | On a server with several sites, the caller passes `site`, the Site's name. Without it, Central refuses the call.

### Data download

A member with `server:snapshot` can download the data of an Ended trial's site from the console. Central takes the backup as the bench, so the trial lock in Pilot does not refuse it. The customer cannot take one with a site token.

| Route in `central.api.sites` | What it does |
|---|---|
| `backup_trial_site(name)` | Queues a job that asks Pilot for a backup of the site with its files. A sleeping server wakes for it. A stopped server is started first. When the server has its backup bucket and Pilot holds an old key of it, the job first replaces the key (`BackupKey.repair`), because Pilot can then neither upload nor list a backup. The job keeps the Pilot task for one hour, so `get_trial_site_backup` can say when it failed. A failure is an Error Log on the Site. |
| `get_trial_site_backup(name)` | `failed`: whether the backup last asked for failed, at Central or in Pilot. `backup`: the newest backup (`timestamp`, `created_at` and `files` with `file_id`, `kind`, `size_bytes`, `is_offsite`), or null. A server that is still waking up gives null. |
| `download_trial_site_backup(name, timestamp, file_id)` | Streams one file of the newest backup through Central. A file on the server's disk comes from Pilot. A file with `is_offsite` comes from the server's backup bucket, where Pilot puts each backup after `keep_backup`. Central sends the Range and If-Range headers of a resumed download on when Range asks for one byte range, and answers with the 206, ETag and Last-Modified of the source, so a browser can resume a large file after a dropped connection. It also turns nginx buffering off, because nginx buffers at most 1 GB of a response. For the site config file, it always reads the whole file, and it sends the file under its own name with only `encryption_key` and `backup_encryption_key`, so `bench restore` and a restore from files accept it. |

The backup offers the database, the public files, the private files and the config. A restore needs `encryption_key` to read the site's encrypted passwords, such as email account passwords and API secrets, and `backup_encryption_key` to open an encrypted backup. The config holds only these keys. The full site config file also holds the server's database credentials, which Pilot keeps from a trial, and the keys that close the site, which would close a restored site too. A backup on the server's disk is deleted with the server on Trial Deletes On. A backup in the bucket stays, see [Data after deletion](#data-after-deletion). The console dialog asks for the backup, checks every 5 seconds for up to 10 minutes, and then shows a download button for each file. It stops at once when the backup fails.

### Desk

On a Site with an open trial, a System Manager has a **Trial** menu: **Extend Trial** adds days and opens an Ended trial's site again, with the AI key it still holds, **End Trial Now** ends an Active trial today and closes its site (its AI key stays until its days pass or the server is terminated), and **Retry Trial Step** runs today's step again after a Trial Error. After 14:00 it also sends today's trial email, when that is the step that failed. On a Converted site, it sends the conversion job again. Each action leaves a comment on the Site. A trial that converts hands its AI key to the team at Grove in the background, best effort: three attempts, then the AI Trial Key record and the Site say it failed, the key is revoked and the team creates its own. The **Trial Sites** report counts trial sites and their cost by product, month and state.

### Failure

When a close, an open, a terminate, or the conversion job fails, Central writes the reason in Trial Error on the Site and an Error Log, and the daily job tries again the next day. The daily job includes Converted sites that have a Trial Error or Trial Site Closed. While a trial is Ended and its site is not closed, the daily job sends the close again. When `send_trial_emails` fails for a trial, it writes its reason in Trial Error only when the field is empty, so a reason from `run_trials` stays. The Error Log always has the failure.

### Operator alerts

`central.signups.alerts.alert_failed_signups` runs every hour. When a signup site creation became Failed or Timed Out in the last hour, it sends one message that lists them, through the operator alert channel in Billing Settings (Raven, or email as a fallback). A signup should never fail, so one failure is enough. The check adds nothing to the signup path.

## Consent

The sign-in, signup, code and join-team pages show this notice: "By continuing, you agree to our Terms and Privacy Policy, and to receive periodic emails with updates." "Terms" opens the Frappe Cloud Terms of Service and "Privacy Policy" opens the Privacy Policy, both on docs.frappe.io. `TermsNotice.vue` holds the text and the links, so its git history shows the wording on each date.

Central writes a Consent Log record each time a user accepts the notice. A record cannot change, and only a System Manager can read it.

| Field | Value |
|---|---|
| User, Email | The user who continued |
| Consented At | The server time |
| Source | `Email Code` or `Invitation` for a new account from the console, `Frappe Cloud v1` for a press handover, `Sign In` for an existing user |
| Terms Version, Privacy Version | The versions in Central Settings at that time |
| IP Address, User Agent | From the request. Empty for `Frappe Cloud v1`, because the v1 server makes that request. |

### When Central writes a record

- `create_user` writes one for each new account. All three signup paths use it.
- A sign-in writes one when the user has no record for the current versions. So an existing user accepts new versions at the next sign-in.

### Configuration

| Central Settings field | Value |
|---|---|
| Terms Version | The content hash of the Terms of Service page in the docs.frappe.io Legal wiki |
| Privacy Version | The content hash of the Privacy Policy page in the same wiki |
| Updates Email Group | The Email Group that a user joins when they accept the notice. Leave it empty to add nobody. |

A missing version never stops a signup. While a version is empty, a new account still gets a record, with the empty version. A sign-in writes no record.

To publish new Terms or a new Privacy Policy, merge the change in the wiki, then put the page's new content hash in Central Settings. No code change is necessary. The first command lists the recent content hashes of the Terms page. The Privacy Policy page key is `7ba4981d1637`. Use the newest hash whose revision has `is_working` 0. A revision with `is_working` 1 is an unmerged draft.

```bash
frappectl -s docs.frappe.io doc list "Wiki Revision Item" -f doc_key=7c0ed2dac1f7 \
  --fields content_blob,revision --order-by 'creation desc' --limit 5
frappectl -s docs.frappe.io doc get "Wiki Revision" <revision>
```

The updates group does not add an email that has a global Email Unsubscribe or that is already in the group. An unsubscribe link in an email to the group marks the member as unsubscribed.

## Signups from Frappe Cloud v1

Frappe Cloud v1 (press) can hand a signup to Central after it has verified the email with its own code. Press decides which signups to hand over, for example ERPNext signups from India. Central creates the user and the trial team, and the browser continues on the product's site onboarding page. The customer does not get a second code.

### Configuration

Set the same random secret in Central Settings, **Press Signup Token**, and in press. When the field is empty, Central refuses every handoff.

### Operation

1. On its account setup step, press sends `POST /api/method/central.api.signups.create_press_signup` with the secret in the `X-Press-Token` header.
2. Central makes the user, or uses the existing enabled user with that email, and returns a `login_url`.
3. Press sends the browser to `login_url`. The link works once, for 2 minutes. It signs the user in and makes the trial team as that user (`create_trial_team`). A new team gets its billing currency from `country`, not from an IP address. The team has Landing Product `product`, UTM Source `frappe-cloud-v1` and Agreed to Partner Consent from `agreed_to_partner_consent`. An existing team keeps its value. The link then opens `/dashboard/onboarding/site?product=<product>`. A used or expired link opens the sign-in page, and the onboarding page makes the team after sign-in.
4. When `aid` is set, Central sends a Pulse alias in the background, so the visitor's browsing on the product website joins the Central team.

| Field | Required | Example |
|---|---|---|
| `email` | Yes | `asha@example.com` |
| `first_name` | Yes | `Asha` |
| `last_name` | No | `Rao` |
| `country` | Yes | `India`, a Country name |
| `product` | Yes | `erpnext`, an enabled Product |
| `phone` | No | `+91-9876543210`, kept in the User's Phone field |
| `aid` | No | `anon_80c8d84d7660c415`, the Pulse anonymous ID |
| `agreed_to_partner_consent` | No | `true` when the user allowed Frappe to share their details with a local partner. Default `false`. |

The response is `{"message": {"user": ..., "login_url": ...}}`.

| Failure | Response |
|---|---|
| Missing or wrong token, or an empty setting | `AuthenticationError` (HTTP 401) |
| Invalid email or country, empty first name, unknown or disabled product | `ValidationError` with a message the customer can read |
| Disabled user | `ValidationError`: "This account is disabled. Contact support to restore access." |
| A failed Pulse alias | Nothing for the customer. An Error Log "Pulse alias for press signup failed". |

## CRM lead sync

Central tells the sales team's Frappe CRM about new customers: product trial sites, direct sites that a customer buys with no product, and servers with no site. Each becomes a CRM Lead. When it starts to pay, Central marks the lead's CRM Deal Won, or the CRM Lead Converted when it has no deal. `central.signups.crm_leads.sync_crm_leads` does this every 5 minutes, and `central.integrations.crm.CRMClient` sends signed calls to the Bridge app on the CRM site. Central has no API key for CRM, and CRM cannot call Central.

### Configuration

| Central Settings field | Meaning |
|---|---|
| Create CRM Leads | Turns the sync on. When it is off, the job does nothing. |
| Products | All Products to send every new site and every new server with no site, or ERPNext Only to send only `erpnext` sites as leads. A record already sent still gets its paid update. |
| CRM URL | The CRM site, such as `https://crm.frappe.io`. |

Central signs each call with the Bridge key in [Central SSO Settings](../central/doctype/central_sso_settings/SPEC.md). When Create CRM Leads is on and the URL is empty, the job fails before it reads a site, and the Scheduled Job Log shows the failure.

### Operation

Each run handles up to 100 records for each step, oldest first: sites, then servers with no site. The outcome goes on the Site or the Virtual Machine, and a record with an outcome is not sent again. A server with a site is sent through its Site.

1. Lead. A Site with no CRM Lead, created in the last 14 days and after 2026-12-10, goes to the Bridge action `leads.create_from_cloud`. The action answers with an existing lead of the same email, such as a Frappe Cloud v1 lead. CRM Lead keeps the CRM Lead name. It keeps Skipped for a team that already pays (Converted with no trial end date), a staging team, or an owner email at `frappe.io`, `frappecloud.com` or `erpnext.com`. A direct site or a server also keeps Skipped when its team's first Subscription is older than the server: the team was already a customer. The Subscription of a server whose creation failed does not count.
2. Paid. A Site that pays, with a CRM Lead and no CRM Paid Update gets the CRM Deal of its CRM Lead. CRM Paid Update keeps Won when Central set the deal Won, or Lead Converted when Central set the CRM Lead Converted. The Bridge action `deals.mark_paid` does this. It also wins the open deal of a Frappe Cloud v1 lead. A trial site pays when it is Converted. A direct site, or a server with no site, pays when its server has an enabled Subscription. The plan is the title of the server's enabled Subscription plan, or of the Site's Conversion Plan.

The lead's `app` is the v1 product name, such as `Frappe HR` for `hrms`, so CRM views and emails match v1. A product with no v1 name, a direct site, and a server go in as `Frappe Cloud`. Central sends the name of the Site or the Virtual Machine as the `site`, because CRM finds a repeated signup by it and a server title is not unique. The paid call also sends the team, its owner's email, and the monthly amount: the price of the team's enabled Subscriptions, in USD at the **USD to INR Rate for Reports** of Billing Settings.

### Failure

When a call fails, the Site's CRM Lead or CRM Paid Update keeps Error, and an Error Log with the title "CRM Lead Creation from Central Error" or "CRM Paid Update from Central Error" refers to the Site or the Virtual Machine. The record's CRM Diagnostic keeps that title and the traceback, so the reason stays on the record after Frappe clears the Error Log. Only a System Manager reads it. When CRM is down or busy, the record keeps no outcome, so the next sync sends it again. Three such calls in a row end the run, and the Scheduled Job Log shows the failure. `central.signups.crm_leads.retry_failed_crm_calls` runs daily and clears each Error with its CRM Diagnostic, so the next sync sends the record again. A lead older than the 14 days keeps its Error. A repeated lead is safe, because CRM knows its site.

## Affiliates

An affiliate is a user who shares a link to Frappe Cloud. A user joins with the switch in Settings, and gets an Affiliate with the ID `AFF-.#####` and a random Code that never changes. The link is `/r/<code>`. An operator stops an Affiliate in Desk by setting its Status to Disabled: the link counts no clicks, and the user cannot turn it on or off. The operator lifts it by setting Paused, and the user turns the link on again. An Affiliate cannot be deleted.

| Record | Field | Meaning |
|---|---|---|
| Affiliate | User, Code, Status | Status is Active, Paused or Disabled. The user's switch sets Active or Paused. Only an operator sets Disabled. |
| Team | Affiliate, UTM Content | The Affiliate who referred the Team, and the post that held the link. A System Manager and a Staff Viewer see them. |
| Central Settings | Affiliate Cookie Days | How many days a click counts. 0, which is the value when nobody set it, uses 30. |
| Central Settings | Enable Affiliates | Off by default. An operator turns it on in Desk to launch the program. When off, the console hides the Affiliate settings tab, sidebar item and page, and Central refuses the affiliate APIs. A link still opens signup, but Central saves no click and gives no new Team an Affiliate. Teams keep the Affiliate they already have. |

The sources that Make a link offers, such as Frappe Forum, are a fixed list in `dashboard/src/composables/useAffiliate.ts`. The source ID, such as `frappe-forum`, goes in the link as `utm_source` and must never change, because old signups keep it. Central accepts any `utm_source`, so an affiliate can also type their own.

### Click and referral

1. `/r/<code>` reads `product` and the `utm_*` values, and ignores every other parameter. It keeps `utm_content` only as an `http` or `https` URL of at most 500 characters.
2. When the visitor is a person, not a bot, the Affiliate is Active, and the IP address made 60 or fewer clicks in the last hour, Central saves the click in the `central_affiliate` cookie for Affiliate Cookie Days. The last click wins. Every click redirects to signup.
3. When a user creates their first Team, Central reads the cookie again. The Team gets the Affiliate, the product of the link as its Landing Product, and the UTM values of the click, unless the click is older than Affiliate Cookie Days, the Affiliate is not Active, or the user is the Affiliate's own User. Central deletes the cookie once the Team is saved.

The Affiliate is credited once, when the Team is created. A later Team of the same user gets no referral.

### Performance

The Affiliate page shows counts for the signed-in user's own Affiliate, never team names, for a period and a product. Central computes them each time from the Teams and stores no count.

| Count | Rule |
|---|---|
| Signed up | Teams that link to the Affiliate |
| Started | The Team has a Site |
| Added a card | The Team has an Active Payment Method |
| Paying | The Team has a Paid, Billable Invoice with an amount above 0 |
| Still paying | A paying Team that paid in the last 35 days |

Each step counts the later steps too. A Team counts under the product of its first trial Site, else its Landing Product, else Frappe Cloud.
