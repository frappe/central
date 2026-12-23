---
title: Contact support
description: Search help articles, send a ticket to support from the console, and follow your open tickets.
sidebar_position: 1
console: /support
---

The support dialog in the console searches help articles and the tickets of your team, and sends a ticket to Frappe Cloud support. Every member of a team can use it.

## Open the support dialog

Click your name at the bottom of the sidebar. Click **Help**, then **Contact support**.

You can also click **Contact support** in the **Actions** menu of a server. The dialog then knows the server and its site, and adds them to the ticket.

<picture>
  <source srcset="../media/dark/help/support-search.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/help/support-search.webp" alt="The Get help dialog. The search box holds the text site is slow after update. Below are two help articles and one ticket of the team.">
</picture>

## Search for an answer

1. In **Get help**, type what is wrong. Use 3 characters or more.
2. Read the results. **Help articles** open in a new tab. **Your team's tickets** shows tickets on the same subject.

If no result helps, click **Still need help?** or **Contact support**. The dialog keeps your text and puts it in the ticket.

If a server or a site is down, click **Report an outage**. The form opens with the correct topic and issue.

## Send a ticket

<picture>
  <source srcset="../media/dark/help/support-ticket.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/help/support-ticket.webp" alt="The support dialog opened from the erp-production server. Still need help is clicked. The form shows the topic Server and the server. The issue Slow performance or high load is selected, details are typed, and the pointer moves to Send to support.">
</picture>

1. Select a **Topic**: **Server**, **Site & app**, **Billing & plans**, or **Account & team**.
2. Select the **Issue**.
3. For a server or a site problem, select the **Server** and the **Site**. Leave them empty if the problem is not about one server. The dialog fills these fields when you open it from a server.
4. In **Details for support**, write what you did, what you expected, and the error that you saw.
5. Click **Send to support**.

The dialog shows **Your tickets** with the new ticket in the list.

Support sees these issues first:

| Topic | Issue |
| --- | --- |
| **Server** | Unreachable or down |
| **Site & app** | Site setup or provisioning failed |
| **Billing & plans** | Payment method or failed charge |

You can send 10 tickets in an hour. The form has no field for files.

## Follow your tickets

Open the support dialog. Click **Your tickets**.

<picture>
  <source srcset="../media/dark/help/support-tickets.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/help/support-tickets.webp" alt="The Your tickets dialog. Three open tickets show their subject, number, age, and status. One ticket shows that a teammate raised it.">
</picture>

The list shows the open tickets of your team, newest first. It holds at most 50 tickets. A ticket leaves the list when support resolves it.

Click a ticket that you raised to open it and reply. You can see the tickets of your teammates, but you cannot open them.

## Allow support access

Support can access a server only when you allow it. You can allow it in two ways:

- When you contact support about a server, select **Allow support to access this server for 7 days**. You see this option when you can allow support access to the server.
- When support asks for access, you get an email and a notification. Open the **Access** tab of the server. Click **Allow**, then click **Allow** again to confirm. To refuse, click **Decline**.

## End support access

When you allow support access, support can open the server for 7 days: every site on it, Pilot, and a root terminal. If you picked a site, support can also sign in to that site as Administrator. The ticket in **Your tickets** shows **Support can access this server until &lt;date&gt;**. The **Access** tab of the server shows the server and the same date.

To end the access before that date, open the **Access** tab of the server, click **Revoke**, then click **Revoke** again to confirm. You see **Revoke** when you can allow support access to the server, or when you allowed this access yourself.

## See also

- [Troubleshooting](/help/troubleshooting)
- [Server activity](/servers/activity)
- [Members and invitations](/team/members)
