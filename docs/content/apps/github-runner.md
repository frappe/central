---
title: GitHub Actions Runner
description: Create a self-hosted GitHub Actions runner with Docker, and connect it to your repository or organization.
---

This guide shows how to create a self-hosted GitHub Actions runner. The server registers with your repository or organization at first boot and then runs its jobs. Docker is installed, so container jobs and service containers work.

## Before you begin

- You need the **Owner**, **Admin**, or **Developer** role.
- You need admin access to the GitHub repository or organization.
- The smallest plan for the runner has 1 vCPU, 2 GiB of memory, and 20 GiB of disk.
- GitHub has only IPv4 addresses. The runner connects to GitHub through [IPv4 internet access](/servers/networking#ipv4-internet-access), which is on for every new server. The runner needs no public address. Do not turn off IPv4 internet access.

:::caution
Every job has root on the server. The `runner` user has passwordless `sudo` and Docker, as on GitHub-hosted runners. Do not connect the runner to a public repository: a pull request from a fork can then run code on the server.
:::

## 1. Get a registration token

1. On GitHub, open the repository or the organization.
2. Go to **Settings > Actions > Runners**. Click **New self-hosted runner**.
3. Copy the token from the `./config.sh` command. Do not run the commands on the page.

The token expires one hour after GitHub makes it. Create the server in this time.

## 2. Create the server

1. Go to **Servers**. Click **New server**.
2. Under **Image**, select **Apps**. Under **App**, select **GitHub Actions Runner**.
3. Under **GitHub Actions Runner settings**, fill in the settings:

   | Setting | Value |
   | --- | --- |
   | **Repository or organization URL** | Required. Such as `https://github.com/frappe` for an organization, or `https://github.com/frappe/frappe` for a repository. |
   | **Registration token** | Required. The token from step 1. |
   | **Runner name** | The name of the runner on GitHub. Leave it blank to use the hostname of the server. The name must be unused. |
   | **Extra labels** | Labels to add, separated by commas. GitHub always adds `self-hosted`, `Linux`, and the architecture, such as `X64`. |

4. Select a region and a plan. Click **Create server**.

## 3. Make sure that the runner is online

1. Sign in with [SSH](/servers/access). Wait until the login message shows `Setup is finished.` If the message stays `Setup is still running.` for more than 15 minutes, registration failed. See [If registration fails](#if-registration-fails).
2. On GitHub, go to **Settings > Actions > Runners**. The runner shows as **Idle**.

The server keeps the runner settings in `/etc/one-click/app.env`:

| Setting | Value |
| --- | --- |
| `GITHUB_URL` | The repository or organization of the runner. |
| `RUNNER_NAME` | The name of the runner on GitHub. |
| `RUNNER_LABELS` | The extra labels, if you gave them. |

First boot uses the registration token once, then deletes it from the server. cloud-init keeps its own copy of the user data, which only `root` can read.

## 4. Run a job

In a workflow, select the runner with its labels:

```yaml
jobs:
  build:
    runs-on: [self-hosted, Linux]
    steps:
      - run: docker run --rm hello-world
```

The runner opens no port, so it needs no firewall rule for incoming connections.

## If registration fails

Registration fails when the server cannot connect to GitHub, when the token has expired, or when another runner uses the name. Read the reason in `/var/log/cloud-init-output.log`. Correct the cause, get a new token, and register again:

```bash
cd /opt/actions-runner
sudo -u runner ./config.sh --url <url> --token <token>
sudo systemctl start actions-runner
```

After a failure, the login message continues to show `Setup is still running.`, also after you register again. Make sure that the runner shows as **Idle** on GitHub.

## Read the runner log

```bash
journalctl -u actions-runner
```

The runner updates itself when GitHub releases a new version.

## Delete the runner

When you delete the server, GitHub keeps the runner as **Offline**. Remove it in **Settings > Actions > Runners**.

## What next

**[Apps](/apps/overview)**: first boot, passwords, and network access for every app.
