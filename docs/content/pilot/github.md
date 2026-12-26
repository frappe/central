---
title: Connect GitHub
description: Give a server read-only access to your private GitHub repositories, change the repositories, and disconnect.
sidebar_position: 4
---

A GitHub connection gives Pilot read-only access to the private repositories that you select, so that it can [import and update a private app](/pilot/apps). You start the connection in Pilot.

:::note
Connecting needs the **Owner**, **Admin**, or **Developer** role. You must also be an administrator of each repository on GitHub. A server on a free trial cannot connect GitHub.
:::

## Connect your GitHub account

1. In Pilot, go to **Settings > General > Git settings**.
2. On **Connect through Frappe Cloud**, click **Connect**.
3. GitHub opens. Sign in and approve the request.
4. If GitHub asks, install the Frappe Cloud GitHub App on the account that owns your repositories. Select all repositories or only the ones that you need.

Frappe Cloud then shows the **Connect GitHub** page.

<picture>
  <source srcset="../media/dark/pilot/github-connect.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/pilot/github-connect.webp" alt="The Connect GitHub page. The account contrail-coffee is selected. The repository list shows three private repositories with two selected, and the button reads Grant access to 2 repositories.">
</picture>

5. Under **Account**, click the GitHub account. To use another account, click **Add account**.
6. Under **Repositories**, select each repository that the server needs. Use **Search repositories** to find one.
7. Click **Grant access to 2 repositories**. The number matches your selection.

The browser returns to Pilot. **Git settings** shows **Connected through Frappe Cloud** and the repositories.

A repository that shows **Needs admin access on GitHub** cannot be selected. Ask an administrator of that repository to connect it. If a repository is not in the list, click **Missing one?** and add it to the GitHub App.

The link from Pilot works for 1 hour. If the page shows **This link has expired**, go back to Pilot and click **Connect** again.

## Change the repositories

1. In Pilot, go to **Settings > General > Git settings**.
2. Open the **GitHub actions** menu. Click **Manage repositories**.
3. Change the selection. Click **Grant access**, or **Save changes** when no repository is selected.

To remove all repositories of one GitHub account, click **Detach** next to the account.

## Check or remove the connection

Open the **GitHub actions** menu in **Git settings**.

| Action | Effect |
| --- | --- |
| **Verify connection** | Pilot checks that it can reach GitHub. |
| **Disconnect** | Pilot loses access to your repositories. You cannot install or update a private app until you connect again. |

## Keep the connection working

The connection depends on the GitHub access of the person who connected. That person must keep write or admin access to each repository. Frappe Cloud checks this once a day and before each new access token.

| What happens on GitHub | Effect |
| --- | --- |
| The person loses write access to a repository, or their GitHub account is deleted | The server loses only the repositories that the person can no longer write to. Your team gets an email. |
| GitHub does not answer | An install or update of a private app can fail. Try again later. The connection does not change. |

To give the server access again, ask someone with admin access to the repository to [connect GitHub](#connect-your-github-account).

An older connection can have no record of the person who connected. Your team gets an email with the last day of that connection. Connect GitHub again before that day. Your apps keep running after that date, but you cannot install or update a private app until you connect again.

The connection also stops when you remove or suspend the Frappe Cloud GitHub App on GitHub. If you remove one repository from the App, the server loses only that repository.

## Use a personal access token

If you do not want to use the GitHub App, click **Connect** on **Use a personal access token** in **Git settings**.

## See also

- [Apps](/pilot/apps)
- [Updates and migrations](/pilot/updates)
- [Roles and permissions](/team/roles)
