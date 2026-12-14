# Frappe Cloud documentation

## Purpose

This folder holds the customer documentation for Frappe Cloud. [Frappe Wiki](https://docs.frappe.io/wiki) on `docs.frappe.io` publishes it at `https://docs.frappe.io/cloud/new`. The wiki space syncs from the `develop` branch, docs folder `docs/content`.

| Path | Holds |
| --- | --- |
| `content/` | Pages. One folder per sidebar group. `index.md` is the home page. A folder has no page of its own, so its `overview.md` comes first. |
| `content/.wiki.yml` | The order of the sidebar groups. GitHub Sync reads only the pages in these folders. |
| `content/media/{light,dark}/` | Screenshots (`.webp`) and recordings (`.mp4` with a `.webp` poster), one file per theme. |
| `content/apps/` | The guides of the apps in [one-click-templates](https://github.com/frappe/one-click-templates). |
| `diagrams/` | The Excalidraw sources of the diagrams. Open a file at excalidraw.com to change it. |
| `capture/` | The demo seed and the scripts that capture media from the real console. |
| `scripts/check.py` | The check that CI runs on each change to `content/`. |

Do not put operator procedures, internal hostnames, or credentials in these pages. The operator handbook is a separate site.

## Publication

A push to `main` that changes `docs/content` starts a sync on `docs.frappe.io`. The sync adds, changes, and deletes pages so that the space matches the folder. The space is read-only in the wiki. Change a page here, or click **Edit** on the published page to open the file on GitHub.

The URL of a page comes from its path. `content/servers/create.md` is at `https://docs.frappe.io/cloud/new/servers/create`. If you rename or move a file, its old URL stops working.

The old site, `frappe.github.io/central`, redirects each page to its URL here. `redirect/404.html` maps the paths, and `.github/workflows/docs-redirect.yml` deploys it to GitHub Pages.

The sync does not set the space settings. A Wiki Manager sets them once, when the space is created:

| Setting | Value |
| --- | --- |
| Route | `cloud/new` |
| Repository, branch, and docs folder | `frappe/central`, `main`, `docs/content` |
| Roles | `Guest` with `Read`. A space with no roles is closed to visitors who are not signed in. |
| App Switcher Logo and Favicon | `central/public/logo.svg` |

## Preview

Preview the folder in Frappe Wiki on a development site with developer mode on:

```bash
bench --site wiki.localhost wiki preview-docs docs/content --route cloud-preview --watch
```

Open `http://wiki.localhost:8000/cloud-preview`. The preview syncs again each time you save a file. Check search, navigation, and both themes.

## Validation

```bash
pip install pyyaml
python docs/scripts/check.py
```

The check fails on a page outside `.wiki.yml`, a missing title or description, an H1 in the page body, a dead link, a missing image, and VitePress syntax.

## Demo data

All media comes from the real console on a local site, `docs.localhost`, filled with fictional data. The team is Contrail Coffee. Its owner is Zara Quill. It runs 12 servers in Mumbai (`bom`).

1. Create the site and mark it as a documentation site. The seed refuses to run on any other site, because the billing demo it reuses deletes all billing and server rows.

   ```bash
   pilot new-site docs.localhost --apps central
   pilot frappe --site docs.localhost set-config docs_demo_site 1
   pilot frappe --site docs.localhost set-config pause_scheduler 1
   ```

2. Seed the data from `docs/capture`. Use `--overlay-only` to keep billing data and redo only the team, servers, sites, keys, and snapshots.

   ```bash
   cd docs/capture
   ../../../../env/bin/python -m seed
   ```

3. Serve the site on its own port. The bench web server serves only its default site.

   ```bash
   cd sites
   ../env/bin/python -c "import frappe.app; frappe.app.serve(port=8010, sites_path='.', no_reload=True)"
   ```

4. Build the dashboard once, so the server has current console assets: `cd dashboard && yarn build`.

Sign in at `http://docs.localhost:8010/dashboard` as `zara@contrail.example` with the password `docs@2026`.

### Pilot demo bench

Pilot screenshots come from a separate bench, `docs-pilot`, on Frappe version 16. It runs `erp.bom.frappe.cloud` with ERPNext and `chat.bom.frappe.cloud` with Raven.

Pilot adds a backup job to the host user's crontab for each new site. Run the setup commands with `capture/bin/crontab` first on `PATH`, so these jobs go to a file and your own crontab stays unchanged.

```bash
export DEMO_CRONTAB=<benches>/docs-pilot/config/demo-crontab
export PATH=<central>/docs/capture/bin:$PATH
pilot --yes new docs-pilot --database mariadb --admin-password 'Docs@2026'
pilot --yes -b docs-pilot init
pilot --yes -b docs-pilot get-app https://github.com/frappe/erpnext --branch version-16
pilot --yes -b docs-pilot get-app https://github.com/frappe/raven --branch main
pilot --yes -b docs-pilot new-site erp.bom.frappe.cloud --admin-password 'Docs@2026'
pilot --yes -b docs-pilot new-site chat.bom.frappe.cloud --admin-password 'Docs@2026'
pilot -b docs-pilot start
pilot --yes -b docs-pilot install-app erp.bom.frappe.cloud erpnext
pilot --yes -b docs-pilot install-app chat.bom.frappe.cloud raven
```

In `docs-pilot/bench.toml`, set `onboarding = "dismissed"` and `allow_developer_mode = true` under `[bench]`. Run `pilot admin build` once, so the Admin UI is current. The Pilot Admin is at the `port` under `[admin]` in `bench.toml`, with the password `Docs@2026`. The capture expects `http://localhost:7003`. For another port, set `DOCS_PILOT_URL`, such as `DOCS_PILOT_URL=http://localhost:7004 node capture/run.mjs migrate/`. It allows 5 sign-ins a minute.

If the web process stops with `--dev needs watchdog`, install it: `uv pip install --python <benches>/docs-pilot/env/bin/python watchdog`.

Back up each site once from its **Backups** tab, so the **Tasks** page has entries. Do not add SSH keys in this Pilot, because Pilot writes them to the host user's `authorized_keys`.

## Media capture

```bash
node capture/run.mjs                  # every scene, both themes
node capture/run.mjs servers/create   # scenes whose name contains the filter
```

`node capture/collage.mjs` builds the home page image, `get-started/overview`, from shots that `run.mjs` captured. Run it after you capture `get-started/` and `billing/spend`.

Each file in `capture/scenes/` exports a list of scenes. A scene captures the console at 1280 × 800 in the light and the dark theme.

| Field | Meaning |
| --- | --- |
| `name` | Output path under `media/<theme>/`, such as `servers/list`. |
| `app` | Optional. `pilot` captures the Pilot Admin of the `docs-pilot` bench at `http://localhost:7003`. Without it, the scene captures the console. |
| `path` | Console path after `/dashboard`, or a Pilot path such as `/sites`. A console path can be a function that receives `{ team, servers }`, where `servers` maps a server title to its ID. |
| `target` | Optional CSS selector. The shot crops to this element with a 16 px margin. Without it, the shot is the full viewport. |
| `setup(page, data)` | Optional. Puts the page in the state to capture, such as an open dialog. |
| `steps(studio, page, data)` | Makes the scene a recording. Use `studio.click(locator)`, `studio.type(locator, text)`, `studio.moveTo(locator)`, `studio.wait(ms)`, and `studio.zoomOut()`. The camera zooms to each click and typing target. |

```js
export default [
	{ name: 'servers/list', path: '/servers' },
	{ name: 'servers/header', path: ({ servers }) => `/servers/${servers['erp-production']}`, target: 'header:has(h1)' },
]
```

The frame is the same for every file: a theme gradient, 28 px padding, a 10 px radius, an edge line, and a soft shadow. Capture both themes from one scene, never by hand.

`capture/services.mjs` answers the console reads that come from a remote service: Object Storage, LLM, the support desk, and GitHub. The buckets, models, keys, tickets, and repositories in those screenshots are demo values.

`capture/scenes/migrate.mjs` stands in for Frappe Cloud Classic, so the restore dialog shows a pass code and a list of backups without a Classic site.

`capture/fixtures.mjs` answers the reads that differ from a real Frappe Cloud server. In the console, these are server metrics and the image list, which need a live region. In Pilot, these are storage (scoped to the bench's own databases), domains and their DNS records, wildcard domains, and SSH keys. A failed scene does not stop the run, and the run exits with an error at the end.

## Writing

Write in ASD-STE100 Simplified Technical English. Follow Stripe and Railway: short, literal, and direct.

### Page types

| Type | Starts with | Contains |
| --- | --- | --- |
| Concept | A one-sentence definition: "A server is ..." | One H2 per idea, a table for states or options, a Limits section with numbers. |
| Quick start | "This guide shows how to ..." | Before you begin, numbered H2 stages, one visual per stage, What next. |
| How-to | One sentence: what the task does and when to use it. | Who can do it, numbered steps, the result, recovery. |

End every page with **See also** (3 to 5 links) or **What next** (a bold link and a short phrase).

### Sentences

- One idea per sentence. 20 words at most, 25 in a numbered step.
- Active voice, present tense. Address the reader as "you". Write steps in the imperative.
- One action per numbered step. Two clicks on the same screen can share a step.
- Name the place, then the action: "Go to **Servers**. Click **New server**."
- Write console labels in **bold**, exactly as the console shows them. Use **Settings > SSH keys** for a path.
- Write values, commands, states, and hostnames in `code`.
- Use sentence case for headings. A task heading is a verb phrase: "Take a snapshot". A concept heading is a noun: "Regions".
- Use one term for one thing: server (not VM, instance, or machine) in the console pages. Define a term once and link to it.
- Call the earlier Frappe Cloud "Frappe Cloud Classic". Write **Frappe Cloud v1** only for the label in Pilot.
- State limits as facts with numbers. Do not write "may", "might", "simply", "just", or "easy".
- Put the consequence before an irreversible step: "This deletes the disk. You cannot undo this."
- Use at most 2 callouts on a page: `:::note` for a role or plan condition, `:::caution` for data loss or cost.
- Keep a paragraph to 3 sentences. Use a list for 3 or more parallel items, and a table for options or comparisons.
- Describe current behavior only. Do not write "new" or "coming soon".
- Keep each paragraph on one source line. Do not use em dashes.

### Page setup

Start each page with front matter. Search ranks the title first, so use the words a reader types.

```markdown
---
title: Create a server
description: Choose an image, a region, and a plan, then create the server.
sidebar_position: 1
---
```

- `title` is the page title and the sidebar label. Do not repeat it as an H1 in the body.
- `description` is one sentence about the page.
- `sidebar_position` sets the order in the group. An `overview.md` has `0`.
- `console` is the console path of the page's task, after `/dashboard`, such as `/servers/:server/snapshots`. Compass, the console assistant, links to it in its answers. Use `:server` for a server ID. Leave it out when no console page matches.
- To add a group, add its folder to `.wiki.yml`.

### Visuals

Show what is easier to see than to read.

- Add each screenshot as a `<picture>` with a light and a dark file, after the sentence that introduces it. Write `alt` text that names the screen and what it shows.

  ```html
  <picture>
    <source srcset="../media/dark/servers/list.webp" media="(prefers-color-scheme: dark)">
    <img src="../media/light/servers/list.webp" alt="The Servers page with a list of 12 servers.">
  </picture>
  ```

- Write paths relative to the page. The sync imports only images inside `content/`.
- The wiki does not sync videos. For a flow of more than 3 steps, show the `.webp` poster of the recording. The poster is the last frame, so it shows the finished task.
- Draw a diagram in Excalidraw. Keep its source in `diagrams/`, and add a light and a dark `.webp` to `media/`.
- Use a table, not an image, for anything a reader copies or compares.
- Use a list of bold links for landing pages and next steps.
- Write a region code as `code`, such as `bom`. Do not write the airport name.
- Do not name internal systems except Pilot and Cargo. Describe what the reader sees.

Verify each statement against the dashboard source in `dashboard/src` and the owning specification in `spec/`. Do not infer an action from an API name.
