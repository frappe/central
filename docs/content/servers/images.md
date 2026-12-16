---
title: Images
description: What an image is, which images you can choose, and how Frappe Cloud builds them.
sidebar_position: 2
---

An image is the disk that a new server starts from. It decides what is installed on the server when it boots. You select an image when you [create a server](/servers/create).

## Choose an image

| Image | The server starts with | Use it for |
| --- | --- | --- |
| **Frappe** | Ubuntu 24.04, [Pilot](/pilot/overview), and a bench. Some builds also have a site. | Frappe apps such as ERPNext, Helpdesk, and Raven. |
| **Apps** | Ubuntu and one service, such as Redis or MariaDB, set up at first boot. | A database, a cache, or monitoring, ready to use. See [Apps](/apps/overview). |
| **Ubuntu** | A clean Ubuntu installation. | Anything else: a CI runner, an API, or a tool your team uses. |

Each image has builds. A build is one version of the image, such as **Version 16** with the date it was built. The **New server** page selects the newest build for you. Select an older build only when you need that exact version.

You can also start a server from a [snapshot](/servers/snapshots) of an Ubuntu server. Under **Image**, click **Snapshot**.

## Frappe image builds

A Frappe build has one of three types. Each type starts from the one before it.

| Type | Adds | The server header shows |
| --- | --- | --- |
| Base | Ubuntu 24.04, Pilot, and one bench with the Frappe framework at a fixed version. | **Open Pilot** |
| Site | One site with no apps. | **Visit site** |
| Apps | An app and the apps it needs, installed on the site. | **Visit site** |

After the server starts, you manage it in Pilot. You can [create more sites](/pilot/sites) and [install more apps](/pilot/apps) on the same server.

## Why a new server is ready in minutes

Cargo, the image service of the region, builds each image ahead of time. See [How Frappe Cloud works](/get-started/how-it-works#cargo-images-and-storage). A Frappe image already has Pilot, the bench, and the apps of its build. Cargo checks that the site answers requests before it publishes the image. A new server does not install anything at first boot.

An Ubuntu image has only what a server needs to start. The server reads its network settings and your [SSH keys](/servers/access) when it boots.

An app image has the service installed but holds no password. The server creates its passwords at first boot. See [First boot](/apps/overview#first-boot).

## Images and regions

An image belongs to one region. A server starts only from an image in its own region. The **New server** page shows the builds of the region that you select.

## See also

- [Create a server](/servers/create)
- [Apps](/apps/overview)
- [How Frappe Cloud works](/get-started/how-it-works)
- [What Pilot is](/pilot/overview)
- [Snapshots](/servers/snapshots)
