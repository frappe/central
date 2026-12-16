---
title: How Frappe Cloud works
description: Frappe Cloud gives your team servers of its own. Learn what runs inside a server and how addresses and billing work.
sidebar_position: 2
---

Frappe Cloud gives your team servers. A server is a virtual machine that belongs to your team only. You choose what runs inside it.

```mermaid
flowchart TD
  Console[Console: teams, roles, billing] --> Region[Region: Mumbai]
  Region --> Server[Your server]
  Region --> Cargo[Cargo: images and storage]
  Cargo -. image .-> Server
  Server --> Pilot[Pilot]
  Pilot --> Bench[Bench]
  Bench --> SiteA[Site: erp.bom.frappe.cloud]
  Bench --> SiteB[Site: hr.bom.frappe.cloud]
```

## Servers instead of containers

Frappe Cloud Classic ran your bench as a container on a server that other teams also used. Frappe Cloud gives you a server directly. There is one thing to create and one thing to pay for.

| | Frappe Cloud Classic | Frappe Cloud |
| --- | --- | --- |
| What you get | A bench in a container | A server |
| Who else runs on it | Benches of other teams | No other team |
| What you choose | A bench group, then a shared or dedicated server | A region, an image, and a plan |
| Shell access | Your bench only | Root access over SSH |
| What runs inside | Frappe benches only | Frappe with Pilot, an app such as Redis, or plain Ubuntu |

To move a site, see [Migrate from Frappe Cloud Classic](/migrate/classic).

## What runs inside a server

You choose an image when you [create a server](/servers/create).

| Image | Starts with | Use it for |
| --- | --- | --- |
| **Frappe** | Ubuntu 24.04 with [Pilot](/pilot/overview), a bench, and optionally a site | Frappe apps such as ERPNext, Helpdesk, and Raven |
| **Apps** | Ubuntu 24.04 with one service, such as Redis or MariaDB | A database, a cache, or monitoring. See [Apps](/apps/overview). |
| **Ubuntu** | A clean Ubuntu installation | Any other workload, such as a CI runner |

## Cargo: images and storage

Cargo is the image and storage service in each region. It does two jobs for you:

- It builds the **Frappe** and **Apps** images ahead of time. A new server starts from a ready image, so it is ready in minutes. See [Images](/servers/images).
- It stores files in [Object Storage](/services/object-storage), including the offsite backups of your sites.

You do not manage Cargo. You see its work when you pick an image or open a bucket.

## Pilot, benches, and sites

Pilot manages the Frappe workload inside a Frappe server. You open it from the server page, and the console signs you in.

- A **bench** holds the app code and runs the web and background processes.
- A **site** is one Frappe installation with its own database, files, and domain. A bench can run many sites.
- An **app** is code that you install on a site, such as ERPNext.

Benches on the same server share its CPU, memory, and disk. To keep two workloads apart, put them on different servers. See [What Pilot is](/pilot/overview).

## Regions and addresses

Each server runs in one [region](/servers/regions). Each region has a short code, such as `bom` for Mumbai.

The region code is part of every address. In `erp.bom.frappe.cloud`, `erp` is the name you choose and `bom` is the region. Frappe Cloud serves these addresses over HTTPS, so you do not need a certificate for them.

You can also point your own domain, such as `erp.example.com`, to a site. Pilot gets a certificate for it. See [Domains and SSL](/pilot/domains).

## Your team and your bill

Each member sees only the servers of the teams that they belong to. A [role](/team/roles) decides what a member can do.

Each server has a plan with a monthly price. Your team gets [one invoice](/billing/overview) a month for all its servers and services.

## See also

- [Quick start](/get-started/quick-start)
- [Servers](/servers/overview)
- [What Pilot is](/pilot/overview)
- [Roles and permissions](/team/roles)
