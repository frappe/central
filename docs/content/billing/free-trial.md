---
title: Free trial
description: What a free trial includes, what happens when it ends, and how to keep your site or download its data.
sidebar_position: 1
---

When you sign up for a Frappe product, such as Raven or CRM, you get a free trial site. The site runs on a server that Frappe Cloud creates for your team. You do not need a payment method to start.

## What a trial includes

- One site with the app of the product.
- A server that sleeps when nobody uses the site. The first request after a sleep wakes it in a few seconds.
- The app of another product on the same site. Sign up for the other product during the trial, and the signup page offers to add its app to your trial site.

If you already have an open trial, the signup page offers that site instead of a new one.

## What needs an upgrade

A trial gives you the site, not the server. Until you upgrade, these are not available:

| Item | See |
| --- | --- |
| SSH and the web console | [Connect with SSH](/servers/access) |
| Pilot | [What Pilot is](/pilot/overview) |
| Snapshots and termination protection | [Snapshots](/servers/snapshots) |
| GitHub connection | [Connect GitHub](/pilot/github) |
| LLM and Object Storage | [LLM](/services/llm), [Object Storage](/services/object-storage) |

## When the trial ends

| Stage | What happens |
| --- | --- |
| Trial runs | The trial starts when the site is ready, also if you do not open it. The console shows the end date. |
| Before the end | You get an email before the trial ends, and again on the last day. |
| Trial ends | The site closes. Visitors see a page that says the site is closed, and nobody can sign in. Your data stays on the server. |
| Before deletion | You get an email before the deletion date. The console shows the date. |
| Deletion date | Frappe Cloud terminates the server. When a backup of the site was kept, you can download it for a limited time. See [After deletion](#after-deletion). |

The emails go to the members with the **Owner**, **Admin**, or **Billing** role. To change how you get them, see [Notifications](/account/notifications).

<picture>
  <source srcset="../media/dark/billing/trial-ended.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/billing/trial-ended.webp" alt="The Servers page with the notice Your free trial has ended. It says the CRM site is closed and when it is deleted, and shows the Keep this site and Download my data buttons.">
</picture>

## Upgrade from trial

To keep the site, choose a plan and add a payment method. You need the **Owner**, **Admin**, or **Billing** role.

1. Go to **Billing**. The trial notice is at the top of the page. After the trial ends, the notice also shows on **Servers**. The trial ended email and the site's address link to a page with only two choices: **Upgrade from trial** and **Download your data**.
2. Click **Upgrade site**. If the trial has ended, click **Upgrade from trial**.
3. Select a plan. The dialog shows the monthly price of each plan.
4. Click **Add payment method** and add a card. If your team already has a payment method, click **Upgrade from trial**.

The trial ends on that day, and billing starts. The server moves to its paid plan and stops sleeping. A closed site opens again in a few minutes. Then click **Open my site**.

:::note
A payment method alone does not open an ended trial. Choose a plan for it in **Upgrade from trial**, so that a card that you add for one product does not bill a site that you left.
:::

If the dialog shows **No plan fits your spending limit**, [contact support](/help/support) to raise the limit. See [Credits and spend limits](/billing/limits).

## Download your data

After the trial ends, you can download a backup of the site. You need the **Owner** or **Admin** role.

1. In the trial notice, click **Download my data**.
2. Click **Take backup**. The server wakes up first, so the backup takes a few minutes.
3. Download each file: **Database**, **Public files**, **Private files**, and **Config**.

<picture>
  <source srcset="../media/dark/billing/trial-download.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/billing/trial-download.webp" alt="The Download your data dialog. The backup is ready, with download buttons for the database, public files, private files, and config, and the date when the site is deleted.">
</picture>

Keep the **Config** file. It holds the encryption keys that a restore needs to read the saved passwords of the site. To restore the site on another server, see [Restore a site from another source](/pilot/backups#restore-a-site-from-another-source).

Download your files before the deletion date. After that date, you can still download the backup that Frappe Cloud keeps, as described in the next section.

## After deletion

When the trial ends, Frappe Cloud keeps a backup of the site. The deletion email says until when you can download it.

1. Go to **Servers**. Click the **Terminated** tab.
2. Click the server. Click the **Backups** tab.
3. Download the database and the files. See [Download backups after termination](/servers/lifecycle#download-backups-after-termination).

You can start a new trial after the server is terminated. To start one sooner, terminate the server of the ended trial yourself. See [Terminate a server](/servers/lifecycle#terminate-a-server).

## Come back after a trial

When you open the signup link of a product again, the signup page checks your account first. It shows the first row that applies.

| Your account | What the signup page shows |
| --- | --- |
| A trial that ended, and its site is not deleted yet | A notice that the trial has ended, such as **Your CRM trial has ended**. Click **Upgrade and keep my site** to choose a plan, or **Delete it and start over** to delete the site and start a new trial. |
| An active trial | For the same product, **You already have a free site**. Click **Open my site**. For another product, the page offers to add its app to your free site, so both apps run on one site. |
| A team with a payment method, or a team that has paid an invoice | **Your team buys its servers**. A free trial is only for a team with no payment method and no past payments. Click **Create a server**. |
| A trial that was deleted | A new trial. The email about the deletion has a button that opens this signup page. |

<picture>
  <source srcset="../media/dark/billing/trial-return.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/billing/trial-return.webp" alt="The signup page for a returning user: Your CRM trial has ended. It says the site is closed and the date to upgrade by, with the buttons Upgrade and keep my site and Delete it and start over.">
</picture>

**Delete it and start over** deletes the site and all its data, and you cannot undo it. To keep a copy, first [download your data](#download-your-data).

When you sign in to the console instead, the trial notice shows on **Servers** and **Billing**. See [Upgrade from trial](#upgrade-from-trial).

## See also

- [How billing works](/billing/overview)
- [Payment methods](/billing/payment-methods)
- [Credits and spend limits](/billing/limits)
- [Resize, stop, and terminate](/servers/lifecycle)
