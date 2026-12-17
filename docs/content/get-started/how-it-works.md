---
title: How Frappe Cloud works
description: Frappe Cloud gives your team virtual machines. Learn what Central, Atlas, Cargo, and Pilot do, and what happens when you create a server.
sidebar_position: 2
---

Frappe Cloud gives your team virtual machines (VMs). The console calls a VM a server. No other team runs on your VM.

<picture>
  <source srcset="../media/dark/get-started/how-it-works.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/get-started/how-it-works.webp" alt="Your team signs in to Central. Central asks Atlas in the Mumbai region to create a VM, and asks Cargo for buckets. Cargo builds the images that Atlas boots, and keeps the backups of a VM. Inside a Frappe VM, Pilot runs a bench with the sites erp.bom.frappe.cloud and hr.bom.frappe.cloud. Visitors reach a site at its address.">
</picture>

## What each part does

Each region is one Atlas, with one Cargo beside it. Central manages all regions.

| Part | Where it runs | What it does |
| --- | --- | --- |
| [**Central**](https://github.com/frappe/central) | One for all regions | The console: teams, roles, plans, and billing. |
| [**Atlas**](https://github.com/frappe/atlas) | One in each region | Runs your VMs, their network, and the HTTPS proxy. |
| [**Cargo**](https://github.com/frappe/cargo) | One in each region | Builds images. Stores [buckets](/services/object-storage) and offsite backups. |
| [**Pilot**](https://github.com/frappe/pilot) | Inside each Frappe VM | Runs your benches, sites, and apps. See [What Pilot is](/pilot/overview). |

All four are open source.

## When you create a server

<picture>
  <source srcset="../media/dark/get-started/create-server.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/get-started/create-server.webp" alt="A sequence between Central, Atlas, and your VM. 1: Central checks your role, the plan, and the spending limit. 2: Central asks Atlas to create the VM with the image, size, and SSH keys. 3: Atlas boots the VM on a host from an image that Cargo built. 4: Atlas reports the VM as created, and Central starts billing. 5: Atlas reports the VM as running, and Central shows Running. 6: On a Frappe image, Pilot connects to Central, and Open Pilot works.">
</picture>

## VMs instead of containers

Frappe Cloud Classic ran your bench as a container on a server that other teams also used. Frappe Cloud gives you a VM. There is one thing to create and one thing to pay for.

| | Frappe Cloud Classic | Frappe Cloud |
| --- | --- | --- |
| What you get | A bench in a container | A VM |
| Who else runs on it | Benches of other teams | No other team |
| What you choose | A bench group, then a shared or dedicated server | A region, an image, and a plan |
| Shell access | Your bench only | Root access over SSH |
| What runs inside | Frappe benches only | Frappe with Pilot, an app such as Redis, or plain Ubuntu |

To move a site, see [Migrate from Frappe Cloud Classic](/migrate/classic).

## What runs inside a VM

You choose an image when you [create a server](/servers/create).

| Image | Starts with | Use it for |
| --- | --- | --- |
| **Frappe** | Ubuntu 24.04 with [Pilot](/pilot/overview), a bench, and optionally a site | Frappe apps such as ERPNext, Helpdesk, and Raven |
| **Apps** | Ubuntu 24.04 with one service, such as Redis or MariaDB | A database, a cache, or monitoring. See [Apps](/apps/overview). |
| **Ubuntu** | A clean Ubuntu installation | Any other workload, such as a CI runner |

## Benches, sites, and apps

- A **bench** holds the app code and runs the web and background processes.
- A **site** is one Frappe installation with its own database, files, and domain. A bench can run many sites.
- An **app** is code that you install on a site, such as ERPNext.

Benches on the same VM share its CPU, memory, and disk. To keep two workloads apart, put them on different servers.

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
