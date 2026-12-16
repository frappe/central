---
title: Regions
description: Where your servers run, and how region codes appear in addresses.
sidebar_position: 3
---

A region is a data center location where Frappe Cloud runs servers. Each server runs in one region. You select the region when you [create a server](/servers/create), and you cannot move a server to another region.

## What a region gives your servers

| Item | What it means for your server |
| --- | --- |
| Disk | The server gets a disk made from the [image](/servers/images) that you select. |
| Isolation | Each server is a separate virtual machine. No other team runs inside it. |
| Private network | Your servers in the region reach each other over a private IPv6 network. |
| Web traffic | A regional proxy sends requests for your sites and domains to the right server. |
| Snapshots | The region stores the [snapshots](/servers/snapshots) of your servers. |

Regions do not share servers, disks, or networks.

## Available regions

| Region | Code | Provider |
| --- | --- | --- |
| Mumbai, India | `bom` | Frappe |

The **New server** page lists the regions that accept new servers. You can select a region in the list or on the map.

## Region codes

Each region has a short code, such as `bom` for Mumbai.

The addresses of sites and servers include the region code after the first label:

| Address | Example |
| --- | --- |
| Site | `erp.bom.frappe.cloud` |
| Pilot on a Frappe server | `admin-vm-00006.bom.frappe.cloud` |

## Resources in a region

These resources belong to one region:

- **Private addresses.** A server can reach your other servers in the same region at their private IPv6 addresses. See [Networking and firewall](/servers/networking).
- **Snapshots.** You can restore a snapshot only to a new server in the same region. See [Snapshots](/servers/snapshots).
- **Prices.** Plan, public IPv4, and snapshot prices are set for each region.

## If a region is not available

| Message | Meaning |
| --- | --- |
| **Unreachable** under the region name | The console cannot reach the region now. |
| **This region is at capacity** | The region cannot fit a new server now. Select another region, or try again later. |
| **No regions are accepting new servers right now** | Try again later, or contact support. |

## See also

- [Servers](/servers/overview)
- [Create a server](/servers/create)
- [Networking and firewall](/servers/networking)
