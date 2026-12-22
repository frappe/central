---
title: Mail
description: Turn on mail in a mail region, add a domain, create accounts, and connect a mail client or an app.
sidebar_position: 3
published: false
---

Mail gives your team mailboxes on your own domains. A person reads and sends mail with any mail client. An app reads and sends mail through the JMAP API.

Go to **Services**, then click **Mail**.

:::note
Reading this page needs the **Owner**, **Admin**, **Developer**, **Viewer**, or **Billing** role. Every change needs the **Owner** or the **Admin** role, because an app password or an API key reads the mail of its account. A team with a server on a free trial cannot turn on Mail.
:::

## Turn on Mail

Mail is turned on for one mail region at a time. Each mail region has its own domains, accounts, and mail servers. A mail region is separate from the regions of your servers, and the two lists can differ.

1. Go to **Services > Mail**. Click **Enable for team**.
2. Select the **Mail region**. The mail stays in this mail region. You cannot move it later.
3. Click **Turn on mail**.

To use a second mail region, click **Add region**. Use the tabs at the top of the page to move between mail regions. A domain belongs to one mail region only.

If the setup does not finish, the page shows **Mail setup did not finish**. Nothing is lost. Click **Finish setup**.

## Add a domain

You must be able to change the DNS records of the domain.

1. Click the **Domains** tab. Click **Add domain**.
2. Type the **Domain**, such as `example.com`. Click **Continue**.
3. The dialog shows one TXT record. Add this record at your DNS provider. It proves that you own the domain.
4. Click **I added the record**. A new record can take a few minutes to appear. If the console cannot find the record, wait and click again.

The page of the domain opens. The domain shows **Waiting for DNS** and does not take mail yet.

## Publish the DNS records

The page of the domain lists the records under **DNS records**, in two groups.

| Group | Use |
| --- | --- |
| **Required** | These records let other mail servers trust mail from your domain. The domain takes mail only when all of them are found. |
| **Optional** | These records receive mail, report on its delivery, and help mail apps find the servers. |

Each group shows how many of its records are found. The required group is open. Click the name of an optional group to see its records.

1. Add each record at your DNS provider. Use the copy button on a row to copy its name or its value. An MX record shows its priority, and an SRV record shows its priority, weight, and port.
2. Click **Check now**. Each record shows **Found** or **Not found**.

The console also checks the records every hour. When the required records are found, the domain shows **Active**.

## Create an account

An account is one mailbox, such as `jane@example.com`. You can create an account only on a domain that is **Active**.

1. Click the **Accounts** tab. Click **Create account**.
2. Type the **Address** and select the **Domain**.
3. Type the **Name**, such as the person who uses the account. The console shows it with the address. A mail client sets the sender name of the mail that it sends.
4. Click **Create account**. The page of the account opens.

A new account starts with the storage limit and the daily send limit from **Defaults for new accounts** on the **Settings** tab, and it receives mail. To change them for this account, see [Change an account](#change-an-account).

An account has no password. A mail client signs in with an [app password](#connect-a-mail-client), and an app signs in with an [API key](#connect-an-app).

## Connect a mail client

1. Click the account. Under **App passwords**, click **Create app password**.
2. Type a **Name**, such as the device that uses it. Select when it **Expires**.
3. Click **Create**. A dialog shows the app password and the servers.

:::caution
The console shows the app password only one time. Copy it before you click **Done**. If you lose it, revoke it and create a new one.
:::

Type these values in the mail client. The **Settings** tab of the Mail page shows the servers again, under **Mail client settings**.

| Setting | Value |
| --- | --- |
| Username | The address of the account |
| Password | The app password |
| Incoming mail (IMAP) | The server from the dialog, port 993, SSL/TLS |
| Outgoing mail (SMTP) | The server from the dialog, port 465 with SSL/TLS, or port 587 with STARTTLS |
| JMAP | The URL from the dialog, for a mail client that uses JMAP and not IMAP |

Create one app password for each device. You can then revoke one device and keep the others.

## Connect an app

An API key is a Bearer token for the JMAP API of the account.

1. Click the account. Under **API keys**, click **Create API key**.
2. Type a **Name**, such as the app that uses it. Select when it **Expires**.
3. Click **Create**. A dialog shows the API key and a request that you can use to check it.

:::caution
The console shows the API key only one time. Copy it before you click **Done**.
:::

This request gets the JMAP session, which lists the account and the URL of each other call:

```bash
curl -L <JMAP URL>/.well-known/jmap \
  -H "Authorization: Bearer <API key>"
```

## Limit where a credential works

An app password or an API key works from any address unless you limit it.

1. In the dialog that creates it, type the **Allowed IP addresses**, one on each line.
2. Type an IPv4 or IPv6 address, such as `203.0.113.7`, or a network, such as `198.51.100.0/24`. The prefix of a network must be `/8` or longer.
3. Click **Create**.

The list shows the addresses below the name. To change them, revoke the credential and create a new one.

## Revoke an app password or an API key

1. Click the account.
2. On the row of the app password or the API key, click **Revoke**.
3. Click **Revoke** to confirm.

Everything that signs in with it stops working at once.

## Change a domain

Click the domain. The settings are below the DNS records.

| To | Do this |
| --- | --- |
| Receive mail for addresses that no account has | Under **Catch-all address**, type the address of an account and click **Save**. Without a catch-all address, this mail is refused. |
| Deliver `jane+shop@example.com` to `jane@example.com` | Turn on **Plus addressing**. |
| Stop the mail of the domain | Click **Disable domain**. The accounts and their mail are kept. When you enable the domain again, its DNS records are checked again. |
| Delete the domain | Delete its accounts first. Then click **Delete domain**. |

## Change an account

Click the account. Under **Details**, change the **Name**, the **Storage limit (GB)**, or the **Daily send limit**, then click **Save**.

| To | Do this |
| --- | --- |
| Stop an account from receiving mail | Click **Make send only**, then confirm. Mail that is sent to the account bounces. The mail that it has is kept. |
| Let a send-only account receive mail | Click **Turn on receiving**. |
| Stop an account from signing in | Click **Disable account**. Mail sent to it is still delivered, unless the account is send only, and its mail is kept. |
| Delete an account | Click **Delete account**, then confirm. |

:::caution
A deleted account loses all its mail, its app passwords, and its API keys. You cannot undo a delete.
:::

## Add an alias to an account

An alias is one more address for an account, such as `sales@example.com` for `jane@example.com`. Mail that is sent to an alias arrives in the mailbox of the account. An account can have 100 aliases.

1. Click the account. Under **Aliases**, click **Add alias**.
2. Type the **Alias** and select the domain. You can select the domain of the account or a domain that is **Active**.
3. Click **Add alias**.

An address can be an account or an alias only one time. You cannot add an address that is taken.

To remove an alias, click **Remove** next to it, then confirm. Mail that is sent to a removed alias does not arrive in the mailbox.

An alias that shows **Off** was turned off through the Mailroom API. It receives no mail. To use the address again, remove the alias and add it again.

## Limit the mail that an account sends

The daily send limit of an account is the largest number of recipients that the account can send to in one day. A message to 5 recipients counts as 5. The day starts at 00:00 UTC. When the account is at its limit, the mail server refuses more recipients until the next day. You can select a limit up to the highest limit of the mail region. This limit is low for a new mail region and increases automatically in the first year. Contact support if you need a higher limit.

| To | Do this |
| --- | --- |
| Set the limit of one account | Click the account. Under **Details**, select the **Daily send limit** and click **Save**. The change applies immediately. The mail that the account sent earlier on that day does not count toward the new limit. |
| Set the limit that a new account starts with | Click the **Settings** tab. Under **Defaults for new accounts**, select the **Daily send limit** and click **Save**. The accounts that you have keep their limit. |

The **Accounts** tab shows the number of recipients that each account sent to today and its limit.

## Limit the mail that an account stores

The storage limit of an account is the largest quantity of mail, in GB, that the account can store.

| To | Do this |
| --- | --- |
| Set the limit of one account | Click the account. Under **Details**, type the **Storage limit (GB)** and click **Save**. |
| Set the limit that a new account starts with | Click the **Settings** tab. Under **Defaults for new accounts**, type the **Storage limit (GB)** and click **Save**. Leave it empty for none. The accounts that you have keep their limit. |

A mail region can have a fixed quantity of storage that its accounts share. Then:

- Each account must have a storage limit. Set the limit that a new account starts with before you create an account.
- The limits of all accounts together cannot be more than the storage of the mail region. The **Storage limit (GB)** field shows the largest limit that the account can have.
- The **Settings** tab shows the storage that the accounts share and the storage that is given to them.

To give an account more storage when none is free, make the limit of a different account smaller first.

## See the mail of a mail region

The top of the Mail page shows the last 30 days of the mail region: the number of messages that it sent and received, the number that failed to send, and the number of received messages that the spam filter marked as spam. It also shows the number of domains, the storage in use, and the number of accounts against the limit of the mail region.

The **Activity** tab shows the same counts for each day. A day is a day in UTC.

| Chart | Shows |
| --- | --- |
| **Sent and received** | The messages that the mail region sent and received on each day. |
| **Failed to send** | The recipients that a message could not reach. |
| **Received as spam** | The received messages that the spam filter marked as spam. |

Sent mail is counted for each recipient at the time the mail region accepts the message. A message to 3 recipients counts as 3. The daily send limit of an account uses the same count. A recipient that a message cannot reach is counted in **Failed to send** on the day the delivery fails. Mail to a group is counted one time, for the group. A message that a member sends from a group address is counted for the group, and it uses the daily send limit of the member.

The **Settings** tab shows the same usage against the limits of the mail region. The limits of a new mail region are low: the number of domains and accounts, the storage, and the highest daily send limit. They increase automatically in the first year. Contact support if you need a higher limit.

## Turn off Mail

You turn off Mail for one mail region at a time. You cannot undo this. Mail that you turn on again in the same mail region starts empty.

1. Delete each domain of the mail region. Delete the accounts of a domain before the domain.
2. Click the **Settings** tab. Under **Turn off mail**, click **Turn off mail**.
3. Click **Turn off mail** to confirm.

You must turn off Mail in each mail region before you can archive the team.

## See also

- [Roles and permissions](/team/roles)
