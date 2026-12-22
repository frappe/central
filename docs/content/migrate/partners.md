---
title: Migrate a customer's site as a partner
description: Create a separate team for each customer, then move the customer's site from Frappe Cloud Classic to that team.
sidebar_position: 2
---

This guide shows how a partner moves a customer's site from Frappe Cloud Classic to Frappe Cloud. Create one team for each customer, and create the server in that team.

:::caution
You cannot move a server to another team. If you create it in the wrong team, you must create another server and migrate the site again.
:::

## Why each customer needs a team

A team is like a separate office. It has its own members, bills, and private network.

| | One team for all customers | One team for each customer |
| --- | --- | --- |
| **Ownership** | Your team owns every server. | The customer owns their servers. |
| **Access** | A member with a role on **All resources** gets that role on the servers of every customer. | A member gets access to the servers of one customer. |
| **Billing** | All servers are on one invoice. | Each customer gets their own invoice. |
| **Private network** | Servers in the same region can connect to each other. | Servers of different customers cannot connect to each other. |

The private network matters for security. If an attacker gets into one server, they can try to connect to the other servers of the same team. Frappe Cloud blocks private traffic between teams.

Sites on the same server share that server. Do not put the sites of two customers on one server.

## 1. Set up the customer's team

Ask the customer to do these steps:

1. Sign in to the console and [create a team](/team/settings#create-a-team).
2. Add their billing details and a [payment method](/billing/payment-methods).
3. [Invite you](/team/members#invite-members) with the **Developer** role on **All resources**.

The **Developer** role lets you create servers and open Pilot. It does not let you see billing or manage members.

If the customer cannot create the team, create it for them. Then [give it to the customer](#4-give-the-team-to-the-customer) after the migration.

## 2. Get access to the Classic site

A member of the Classic team that owns the site must approve the migration. Do one of these:

- Ask the customer to add you to their team on Frappe Cloud Classic.
- Ask the customer to be available when you connect to the site. Send them the approval link and the pass code. The request expires after 10 minutes.

## 3. Migrate the site

1. [Switch to the customer's team](/team/settings#switch-teams) in the console.
2. Follow [Migrate from Frappe Cloud Classic](/migrate/classic).

Frappe Cloud Classic bills the old site until the customer archives it.

## 4. Give the team to the customer

Do this only if you created the team.

1. [Invite the customer](/team/members#invite-members) to the team. Wait until they accept.
2. [Transfer ownership](/team/roles#transfer-ownership) to the customer. You become an Admin.
3. Ask the customer to add their own payment method and check the billing details.
4. If you added your own payment method, remove it.

## Partner codes and billing

Partner codes and **Paid by Partner** are still in development. They will be available soon. The customer can then add your partner code to the same team.

Until then, a partner code from Frappe Cloud Classic does not apply on Frappe Cloud. The customer's team pays its own invoices, without a partner discount.

## What next

- **[Migrate from Frappe Cloud Classic](/migrate/classic)**: move the site, its files, and its domain.
- **[Members and invitations](/team/members)**: add the customer's staff to the team.
- **[Roles and permissions](/team/roles)**: see what each role can do.
- **[Payment methods](/billing/payment-methods)**: see how the team pays its invoices.
