---
title: Team settings
description: Change the team name and logo, switch between teams, create a team, or archive a team.
sidebar_position: 3
console: /settings/team
---

Change the team name and logo, switch between teams, create a team, or archive a team. Team settings are on the **Team** tab of the settings dialog.

## Open team settings

Go to **Team**. Click the pencil icon next to the team name. The settings dialog opens on the **Team** tab.

<picture>
  <source srcset="../media/dark/team/settings.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/team/settings.webp" alt="The Team tab of the settings dialog with the logo, the team name, and the Archive team section">
</picture>

:::note
You need the Owner or Admin role to change the name or the logo. Only the Owner can archive the team.
:::

## Rename the team

1. Open team settings.
2. Change the **Team name**.
3. Click **Save**, or press Enter.

The new name shows in the team switcher and on the **Team** page for every member.

## Find the team ID

The **Team ID**, such as `TEAM-00012`, shows next to the logo, under the team name. You cannot change it. Click it to copy it. Support uses this ID to find your team, and the support portal shows it after the team name.

## Change the logo

1. Open team settings.
2. Click the logo.
3. Click **Upload a logo** and select an image. To remove the logo, click **Remove logo**.

Without a logo, the team shows the first letter of its name.

## Let Compass make changes

Compass, the console assistant, can change servers and snapshots for you. It asks you to approve each change before it runs it.

Changes by Compass are off by default. Only the team Owner can turn them on. Open team settings and click **Let Compass make changes**.

Turn the switch off at any time. Compass then stops making changes for every member of the team.

When the switch is on, Compass can start, stop, restart, rename, or resize a server. It can also take a snapshot, keep a snapshot, and turn automatic snapshots on or off.

Compass cannot create or delete a server, change payment details, change firewall rulesets, or change SSH keys. It cannot resize a server on a trial or change the disk size, so it refuses a plan with a different disk size. Do those tasks in the console.

Before each change, Compass shows an approval card. The card names the action, the server and the team. For a resize, the card also shows the new plan and its price. Compass makes the change only after you click Approve.

## Switch teams

You can belong to more than one team. Each team has its own servers, members, and billing.

1. Click the team name at the top of the sidebar.
2. Click the team to open.

The console reloads on that team. When you belong to more than 6 teams, the list has a search box.

## Create a team

1. Click the team name at the top of the sidebar.
2. Click **Create team**.
3. Type a **Team name**.
4. Click **Create team**.

<picture>
  <source srcset="../media/dark/team/create.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/team/create.webp" alt="The Create a team dialog with a Team name field">
</picture>

You are the Owner of the team you create. The new team has its own billing, so add billing details before you create servers in it. See [Payment methods](/billing/payment-methods).

## Archive the team

Archive a team when you no longer use it. Every member loses access. Invoices and records are kept.

Before you can archive, the dialog checks that:

- All servers are terminated.
- No paid snapshots remain.
- No bucket subscriptions or other paid add-ons are billing.
- No invoices are unpaid.
- This month's charges can be collected, so the team has a payment method if it owes money.

<picture>
  <source srcset="../media/dark/team/archive.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/team/archive.webp" alt="The Archive team dialog with a checklist: 12 servers not terminated and 2 bucket subscriptions still billing">
</picture>

Each failed check has a button that opens the page where you fix it.

1. Open team settings.
2. Under **Archive team**, click **Archive**.
3. Fix each failed check.
4. Type the team name to confirm.
5. Click **Archive team**.

:::caution
Archiving forfeits any credit left in the team's wallet. The dialog shows the amount. To use an archived team again, contact support.
:::

## See also

- [Members and invitations](/team/members)
- [Roles and permissions](/team/roles)
- [How billing works](/billing/overview)
- [Resize, stop, and terminate](/servers/lifecycle)
