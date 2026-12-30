# Products

## Purpose

A Product is an app that customers can sign up for from its own page, such as Raven. The page links to `/dashboard/signup?product=<product key>`. Central shows the product's branding on every signup page and starts the trial on an image that has the app installed. A signup without `?product=` is a plain trial and does not change.

The Signups module holds Product, so it can move into its own app later.

## Configuration

System Managers and Product Operators create and edit products in Desk. Only a System Manager deletes one. See [Access](#access).

| Field | Rule |
|---|---|
| Product Key | Lowercase letters, numbers and hyphens. It is the record name and cannot change after creation. |
| Title | The product name. The signup pages use it as the logo's alternative text. |
| Enabled | A disabled product refuses new signups. Its existing sites keep running. |
| Logo | Shown with rounded corners next to the heading on the signup, login, verification, site name and setup pages. |
| Subtitle | Optional. Shown under the heading on the signup and login pages. |
| Setup Messages | Optional. One line each, such as `Setting up channels…`. The waiting page shows them one at a time, in a loop, while the product starts. Without them, the page shows general lines. |
| Signup App | The app module name, such as `raven`. Cargo tags the image that has this app installed with `app=<signup app>`. |
| Frappe Version | The Frappe branch of the trial image, `develop`, `version-<number>` or `version-<number>-hotfix`, such as `version-16-hotfix`. The default is `develop`. Cargo tags each image with the branch it was built on as `frappe_version=<branch>`. |
| Landing Route | Optional. Where the owner lands after signing in to a trial site, such as `/raven`, so the app runs its own setup. Empty opens Desk, which shows Frappe's setup wizard. |
| Connector Route | Optional. The page on the site that sends a user who signed in from an AI app back to that app, such as `/api/method/crm.api.connector.return_to_connector`. Empty turns off connector sign in. See [AI connector sign in](#ai-connector-sign-in). |
| Connector Hosts | The hosts a connector sign in can return to, one on each line, such as `connect.example.com`. |
| Trial Days | Days a trial site of this product runs from when Central records its site. 0 uses Central Settings, Trial Days. See [Trials](../../SPEC.md#trials). |
| One Trial Ending Email | Off sends `trial_expiring` Trial Notice Days before the trial ends and again on the last day. On skips the last-day email when the first one went out. |
| Trial Deletion Days | Days a stopped trial site is kept before its server is terminated. 0 uses Central Settings, Trial Deletion Days. |
| Use Product Branding in Emails | Off uses Frappe Cloud's logo and name in emails. On uses the product's Logo and Title. See [Emails](#emails). |
| Email Notes | Extra plain text or HTML for each lifecycle email about a site of this product. See [Emails](#emails). |
| Reply-To Address | The address that gets replies to emails about a site of this product, such as an inbox that the sales CRM reads. Empty keeps the sender address. See [Emails](#emails). |
| Hide Plan Specs | Hides the vCPU, memory and disk line under each plan on a site of this product. See [Plans](#plans). |
| Plan Notes | A short tag for each plan, which the site's plan list shows on a site of this product. See [Plans](#plans). |
| AI Credit Note | Optional. One sentence that the in-app billing shows under the AI credit bar on a site of this product, such as `Used for AI replies and ticket summaries.` See [Plans](#plans). |

Example: Product Key `raven`, Title `Raven`, Signup App `raven`, Frappe Version `version-16`. The signup link is `/dashboard/signup?product=raven`.

## Operation

`GET central.api.signups.get_product(product)` returns the title, logo, subtitle and setup messages of an enabled product, or nothing. Guests can call it, limited to 60 calls per minute for each IP address.

The console keeps `?product=` through signup, sign-in, email verification and the onboarding pages. The site name page sends it to `central.api.sites.create_trial_site(subdomain, request_key, product, team)`. The product is required, because only a product signup gets a free trial. Central refuses an unknown or disabled product before it asks the region for an image. See [Trial sites](../../../infrastructure/doctype/site/SPEC.md#configuration) for how the image is chosen.

A person who can edit a saved product has these Desk actions:

| Action | Effect |
|---|---|
| **Open Signup Page** | Opens `/dashboard/signup?product=<product key>`. It shows only on an enabled product. |
| **Preview Trial Images** | Lists the trial images of a region that have the signup app installed on the product's Frappe version, with the app version. Use it to check that Cargo built an image before you share the signup link. A System Manager sees it, and a Product Operator who is also a Staff Viewer. |
| **Emails > Preview Email** | Shows the signup code email or a lifecycle email as a customer of this product sees it, with sample dates. It uses the unsaved changes on the form, so you can check a note before you save. |
| **Emails > Send Test Email** | Sends the same email to your own address, with "[Test]" in the subject. |
| **View > Sites**, **View > Trial Sites Report** | Open the product's sites and the trial report. Only a System Manager sees them. |

The **Signups** workspace in Desk links Product and the Trial Sites report.

The trial request saves a `site` part in the Resource Action payload with the product. The Site copies the product when the region creates it. See [Trial sites](../../../infrastructure/doctype/site/SPEC.md#what-the-record-holds).

A returning customer can start another product on the selected Team. Product signup links remain accessible after the customer has claimed a site. Onboarding reads only the selected product's site or creation. A claimed site opens the existing resource list with its address in the search field. An unfinished creation resumes its wait. A terminated site does not prevent a new signup. The browser stores a separate request key for each user, Team, and product.

Another product signup reuses the Team's billing profile and credit balance. It grants no additional welcome credit and does not extend its expiry.

An accepted invitation lets the member use the selected Team's balance when their role permits site creation. It grants no additional welcome credits. Membership does not consume the member's welcome-credit eligibility as an owner. If the member creates their own first Team, that Team can receive the [welcome credit](../../SPEC.md#welcome-credit).

## AI connector sign in

An AI app such as ChatGPT or Claude can send a user to Central to sign in to their site of this product. The link adds `return_to`, the AI app's address: `/dashboard/login?product=crm&return_to=https://connect.example.com/connect/return`. The console keeps `return_to` through sign in, signup, verification and the onboarding pages, like `?product=`. It sends it to `claim_site`, or to `login_site` for a site that is already claimed or an open trial.

| Site | What `login_url` is |
|---|---|
| A trial site of the user's team, where the owner signs in as themselves | The one-time login, on the Connector Route instead of the Landing Route, with `return_to` added: `https://<site><connector route>?sid=<sid>&return_to=<return_to>`. The site sends the user back to `return_to` with its address. |
| Any other site, where the login would be Administrator | `return_to` with `site=<site address>` and no session. The AI app gets no Administrator session. The user signs in on the site with their own account. |

Central refuses `return_to` with "This app cannot sign in to your site." when the product has no Connector Route, when it is not https, or when its host is not in Connector Hosts.

A Product needs a Cargo image of type Apps for its signup app, on its Frappe version, in the region. Without one, the signup stops with "No trial image is available right now."

To move a product to another Frappe version:

1. Add the branch to Cargo Settings, Frappe Branches, and add the app to Signup Apps. Cargo then builds an Apps image of the app's newest stable release that runs on that branch.
2. On the Product, use **Preview Trial Images** for each trial region, after you set Frappe Version and save. Central cannot read the branches that Cargo builds, so this is the only check.
3. Revert Frappe Version if a region shows no image.

New trials use the new version. Existing sites stay on the version they started on. The app version is not set on the Product. Cargo builds only the newest stable release for each branch and retires older images, so a pinned version would soon have no image.

A customer can add another product's app to an open trial site. Pilot installs the release of that app that runs on the site's Frappe version, which can differ from the other product's Frappe Version.

## Access

A System Manager gives a Frappe team member the **Product Operator** role. The role covers every product. The person must be a System User to open Desk.

| Role | Product | Other DocTypes |
|---|---|---|
| System Manager | Create, read, edit, delete every product | Everything |
| Product Operator | Create, read and edit every product, and use Open Signup Page, Preview Email and Send Test Email. Read, but not change, Connector Route and Connector Hosts | Files, to upload the logo. Affiliate, to read. The Signups workspace shows them Product only. |
| Staff Viewer | Read every product. With Product Operator, also use Preview Trial Images | See [Staff Desk Access](../../../../spec/IAM.md#staff-desk-access). |

A Product Operator does not get Region, Image Offering, Site, Team or billing records, the Trial Sites report, or Preview Trial Images. Each of them reaches across every team, and only a System Manager may do that. To check an image, a Product Operator asks a System Manager. Those records belong to customer teams, and only a System Manager reads them across teams.

## Emails

Central sends the signup code and the [trial lifecycle emails](../../SPEC.md#operation). A product changes them in four ways.

**Branding.** With **Use Product Branding in Emails** on, the email header shows the product's Logo and Title instead of Frappe Cloud's. The code email also names the product, such as "123456 is your Raven signup code". The lifecycle emails of the product's sites use the same header. The logo must be a public file, because an email client loads it without a session. The footer still says that the person is a member of a Frappe Cloud team.

**Getting started.** With a **Getting Started URL**, the `site_ready` and `trial_unopened` emails show a **Get started** button that opens the site, and a **Documentation** button to that page. Use the product's own guide or docs page, so the product team can change it without a change in Central. The address must start with `https://`. The `site_ready` subject also names the product, such as "Your Raven site is ready".

**Action links.** Email actions use the destinations below. Email previews use a sample site URL. In-app actions use the console routes.

| Email | Action destination |
|---|---|
| `site_ready`, `trial_unopened`, `trial_tips`, `trial_check_in` | The created site's public URL and the product's Landing Route. A plain signup opens the site's root URL. |
| `trial_expiring` | The server's Upgrade dialog (`/servers/<server>?action=resize`). |
| `trial_ended`, `trial_deletion_soon` | The trial ended page (`/trial-ended`). |
| `trial_converted` | Frappe Cloud's billing page. |
| `trial_deleted` | No action link. |

**Email Notes.** Each row adds content under the standard text of one email, only for sites of this product. Use it for product advice, such as what to do first. Central keeps the standard text, the dates and the button, so a note cannot change the trial terms.

**Tips and check-in emails.** Central sends `trial_tips` and `trial_check_in` only for a product with a note for them. Set **Send on Day** on the note: the number of days after the trial starts. Example: with Trial Days 7 and Trial Notice Days 2, the warnings start on day 5, so use day 2 for the tips email and day 4 for the check-in email. A day on or after the first warning sends nothing. Use the tips email to show the product's main features, and the check-in email to offer help.

**Replies.** With a **Reply-To Address**, every email about a site of this product sets that address as Reply-To. A customer who replies to a trial email then reaches the product team, for example an inbox that the CRM reads to create a lead. The sender stays notifications@frappecloud.com. **Send Test Email** uses the same Reply-To.

| Email | Example note for Raven |
|---|---|
| `site_ready` | Create a channel and invite your team. |
| `trial_unopened` | Raven gives your team channels, threads and direct messages. |
| `trial_tips` | Connect Raven to your other apps with webhooks and bots. |
| `trial_check_in` | Reply to this email if you need help to move your team to Raven. |
| `trial_expiring` | Your channels and message history stay when you add a payment method. |
| `trial_converted` | Get the Raven mobile app from the App Store or Google Play. |
| `trial_deletion_soon` | Export a channel from its menu before the site is deleted. |
| `trial_ended` | Add a payment method to start your Raven site again. |

Each note has a **Format**:

| Format | Field | What Central sends |
|---|---|---|
| Standard (default) | Note | Plain text in Frappe Cloud's paragraph style. Separate paragraphs with a blank line. Central escapes it, so HTML shows as text. |
| HTML | Note (HTML) | Your own markup, for example `<p>Create a channel.</p><ul><li>Invite your team.</li></ul>`. When you save, Central sanitizes it with `sanitize_html`: it removes scripts, styles, forms, event handlers and unsafe links, and keeps paragraphs, lists, links, images and inline styles. The email stylesheet styles `p`, `ul`, `ol`, `li` and `a` like the standard text. |

On save, Central keeps only the field of the chosen format and refuses a note with no content in that field. **Preview Email** shows either format with the form's unsaved changes, sanitized as it would be saved. It does not change the form. Add at most one note for each email. Central escapes the product title and every other value in an email, because a Product Operator or a Pilot writes them.

## Plans

A plan keeps one title and one price everywhere: in the site's plan list, on the Cloud dashboard and on the invoice. A product cannot rename a plan. It can add a **Plan Note** that tells its users who the plan suits. The site's plan list shows it as a tag next to the plan title, so keep it to a few words.

Each row names a Plan and a few words of plain text. Add at most one note for each plan. The site's plan list, `billing_api.get_plan_options`, returns each plan with a `note`: the note of the server's product for that plan, or `null`. The server's product is the product of its sites. A server with no product site, or with sites of more than one product, gets no notes.

| Plan | Example note for Raven |
|---|---|
| Standard | Up to 50 users |
| Pro | Up to 200 users |

A plan without a note still shows in the list, with its title and specs.

With **Hide Plan Specs** on, `get_plan_options` and `get_billing_summary` return an empty `subtitle` on a site of this product, so the site's plan list and billing card show the title, the note and the price only. `get_billing_summary` still returns `specs`, because the usage meters read them. The Cloud dashboard and invoices still show the specs. Add a note to each plan that the product shows, because the title and price then tell the plans apart.

**AI Credit Note** tells the users of the product what its AI credit pays for. `get_billing_summary` returns it as `ai_credits.note` when the server has an AI credit, or `null` when the server has no product or the product has no note. The in-app billing shows a general line in place of `null`.

## Signup funnel

Central sends one Pulse event at each signup step with `frappe.utils.telemetry.capture`. A trial event goes through `central.signups.funnel.capture_trial_event`. It names the customer's Team, so events of one team can be joined, and it is queued only after the step commits, so a step that rolls back sends nothing. Each event goes to a Redis queue and is sent to Pulse later, so it adds no network call to the step. Events are sent only when Central has a Pulse key and telemetry is on. Every event names the user by email, not by user ID, because `signup_code_sent` happens before the account exists. Pulse stores the user as a salted hash, so use Central records, not Pulse, to look up one customer.

| Event | Sent when | Properties |
|---|---|---|
| `signup_code_sent` | A new email asks for a code | `product` |
| `signup_verified` | A new email verifies its code and gets an account | `product` |
| `trial_requested` | Central saves a new trial request. A repeated request with the same key sends nothing. | `product`, `region`, and the Team's [signup attribution](#signup-attribution): `utm_source`, `utm_medium`, `utm_campaign`, `utm_content`, `referrer`, `landing_product`, `affiliate` |
| `trial_failed` | The trial's create Resource Action fails or times out | `product`, `status`, `error_code` |
| `trial_ready` | Central first records that the site answers. See [Readiness](../../../infrastructure/doctype/site/SPEC.md#readiness). | `product`, `seconds_to_ready` |
| `trial_claimed` | The customer first opens the site | `product` |
| `trial_converted` | A payment method converts the trial | `product`, `days_in_trial` |
| `trial_ended` | The trial reaches its end date without a payment method | `product` |
| `trial_deleted` | The ended trial's server is terminated | `product` |

A product app sends its own activation events from the trial site. Central puts `fc_team` in the site config of every Pilot server, so those events name the same Team and join this funnel. See [Integrations](../../../../spec/INTEGRATIONS.md).

A signed-in `verify_code` answer also carries the new session's CSRF token. In a product signup, the console then goes on to the site name page without a page load.

`signup_code_sent` and `signup_verified` happen before the customer has a Team, so Pulse files them under Central's own team. `send_code` and `verify_code` take an optional `product` only to label these events. An unknown product is dropped.

When a new email asks for a code, Central also looks up the request's country in a background job, so the team created after verification reads its billing country from the cache instead of waiting on the lookup.

## Signup attribution

A team created at signup keeps how its owner first found Frappe Cloud. The browser remembers the first public page a guest opens: `utm_source`, `utm_medium`, `utm_campaign` and `product` from its address, and the referring page when it is another site. It sends them with `central.api.sites.create_trial_team`. Central writes them in the same insert as the team, in the collapsed **Signup Attribution** section of Team. Nothing changes them later.

| Team field | Source |
|---|---|
| UTM Source, UTM Medium, UTM Campaign | The first page's query, trimmed to 140 characters |
| Landing Product | The first page's `product`, when that product exists |
| Referrer | The page that linked to the first page, trimmed to 1,000 characters |
| Affiliate | The [affiliate](../../SPEC.md#affiliates) whose link the owner clicked, from the `central_affiliate` cookie |
| UTM Content | The post that held the affiliate link, an `http` or `https` URL of at most 500 characters |

An affiliate click replaces the UTM values the browser remembered, and the product when its link names one. A bad or unknown value is dropped and the team is still created. Join these fields with invoices to measure revenue by campaign. `trial_requested` carries the same fields, so Pulse can split the trial funnel by campaign.
