---
title: Resize, stop, and terminate
description: Start, stop, restart, rename, resize, protect, and terminate a server.
sidebar_position: 11
---

This page shows how to change the power state, size, and name of a server, and how to delete it. You find these actions in the **Actions** menu and on the **Settings** tab of the server.

:::note
These actions need the **Owner**, **Admin**, or **Developer** role. The console shows only the actions that are valid for the current status of the server.
:::

## The Actions menu

Open the server. Click **Actions** in the header.

<picture>
  <source srcset="../media/dark/servers/actions.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/servers/actions.webp" alt="The erp-production server page with the Actions menu open. It lists Open Pilot, Web console, Stop, Restart, Take snapshot, Rename, and Copy server ID.">
</picture>

| Action | Effect |
| --- | --- |
| **Open Pilot** | Signs you in to Pilot on a Frappe server. |
| **Web console** | Opens a root shell or a serial console. See [Connect with SSH](/servers/access#sign-in-without-a-key). |
| **Start** | Starts a server that is `Stopped`, `Paused`, or `Broken`. |
| **Stop** | Turns off a running server. |
| **Restart** | Restarts a running server. |
| **Take snapshot** | Copies the disk. See [Snapshots](/servers/snapshots). |
| **Rename** | Changes the name of the server. |
| **Copy server ID** | Copies the server ID, for a support request. |

## Stop, start, or restart

1. Click **Actions**, then **Stop** or **Restart**.
2. Click **Stop** or **Restart** to confirm.

Sites on the server are unavailable while it is stopped and during a restart. To start the server, click **Actions**, then **Start**. Start needs no confirmation.

## Resize a server

A resize changes the vCPU, memory, and disk of the server.

<picture>
  <source srcset="../media/dark/servers/settings.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/servers/settings.webp" alt="The Settings tab of erp-production, with Resize server and Terminate server.">
</picture>

1. Open the server. Click **Settings**. Under **Resize server**, click **Resize**.
2. Under **Storage**, select **Keep current** to keep the disk size, or select **Increase storage**.
3. Select a plan, or select **Custom**. You cannot select a grey plan. Point to it, or tap it, to see [how to get it](/servers/create#if-the-server-is-not-created).
4. Click **Resize**.

The status shows `Resizing` until the change is done. A CPU or memory change restarts the server. A larger disk does not.

:::caution
You cannot decrease the disk size later. If the server has an older rate, the dialog shows **Resizing will change your rate**. The new plan uses current prices, and you cannot get the old rate back.
:::

## Turn on termination protection

Termination protection stops anyone from terminating the server by mistake.

1. Open the server.
2. Click the lock button next to **Actions**. Its tooltip is **Turn on termination protection**.

To turn it off, click the lock button again. If the region does not confirm the change, the console shows **Termination protection wasn't changed** and the setting stays as it was.

## Change the kernel

A server boots the Linux kernel that you select. A change restarts the server.

1. Open the server. Click **Settings**. Under **Kernel**, click **Change**.
2. Select a kernel. The dialog shows the steps to install its kernel modules.
3. Run the steps on the server, then select **I installed the kernel modules on the server**.
4. Click **Change and restart**. The button stays disabled until you select the checkbox.

:::caution
Installing the kernel modules is required, not optional. Without them, the firewall on the server (`ufw`) does not start, and ports that it blocks can be reached from the internet. Docker, WireGuard, and eBPF tools also fail. Nothing on the server tells you that the firewall is off.
:::

Sometimes the dialog cannot name the modules before the restart. Then it shows the steps to run after the restart, and the checkbox reads **I will run these steps right after the restart**. The firewall stays off until you run them. It does not turn on again by itself. These steps also restart `ufw`.

## Terminate a server

Terminate deletes the server and all data on its disk. The site addresses and custom domains that point to the server stop working. You cannot undo this.

1. Open the server. Click **Settings**. Under **Terminate server**, click **Terminate**.
2. Read the list of addresses that will stop working.
3. To keep a copy of the disk, select **Take a final snapshot first**.
4. Type the server name to confirm.
5. Click **Yes, terminate**.

<picture>
  <source srcset="../media/dark/servers/terminate.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/servers/terminate.webp" alt="The Terminate server dialog for erp-staging. It lists erp-staging.bom.frappe.cloud as a site that will become unavailable, offers a final snapshot, and asks you to type the server name.">
</picture>

If termination protection is on, the dialog tells you to turn it off first. A final snapshot follows the [snapshot prices](/servers/snapshots#cost).

## Download backups after termination

When the plan of a Frappe server includes backup storage, the offsite backups of its sites stay after you terminate the server.

1. Go to **Servers**. Click the **Terminated** tab.
2. Click the server. Click the **Backups** tab.
3. Open `sites/<site>/backups`. The backups are in folders by date and time.
4. Download the database and the files of a backup.

<picture>
  <source srcset="../media/dark/servers/terminated-backups.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/servers/terminated-backups.webp" alt="The Backups tab of the terminated server erp-legacy. The folder sites, erp-legacy.bom.frappe.cloud, backups, 20261216, 020014 holds the database, files, private files, and site config of one backup, each with a download button.">
</picture>

To restore the site on another server, upload the files there. See [Restore a site from another source](/pilot/backups#restore-a-site-from-another-source). You can also delete backups that you no longer need. You need the Owner, Admin, or Developer role.

If the plan had no backup storage, the tab shows **No offsite backups**.

## See also

- [Servers](/servers/overview)
- [Monitor usage](/servers/usage)
- [Snapshots](/servers/snapshots)
- [Credits and spend limits](/billing/limits)
