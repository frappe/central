# Compass, the console assistant

## Purpose

The console assistant answers a customer's questions about their teams, members, servers, sites, images, snapshots, backups, firewall rules, SSH keys, WireGuard devices, billing, support tickets and activity, and how to do a task in the console. It reads data and the user guide. It makes 8 changes, each after the user approves it and only when the team owner allows it.

## Design

The assistant is a [Frappe Flow](https://github.com/frappe/frappe/tree/develop/frappe/flow) agent. Flow owns the chat panel, the model calls, the chat history and the flow server. Central owns the agent, its tools and who may open it. The code is in `central/assistant/`: `agents.py` declares the agent, `tools.py` holds the reads, `reads.py` their names and the reads outside the API groups, `actions.py` the changes, and `access.py` the Flow overrides and permissions.

```text
/dashboard header "Compass" button (data-flow-toggle)
   |  Flow's launcher script, added by central/www/dashboard.py
   v
Flow chat panel ---> flow server ---> Flow Model
                        |  tool calls run as the signed-in customer
                        v
"central/Compass": current_page, list_reads, read, read_docs, list_actions, act
                        |                       |              |
                        v                       v              v
OPERATIONS: the @public_api     docs/content: the user      ACTIONS: the fixed
functions that allow GET        guide pages and their       write allowlist,
and not POST, and EXTRA_READS   `console` frontmatter       after approval
```

The model sees each read and action by a plain name, such as "Bill forecast" or "Restart server", and never by its operation id. `READ_LABELS` in `reads.py` names every read, and `ACTIONS` names every action. A read without a name stops the app from loading.

`EXTRA_READS` adds 10 reads outside the public API groups: the bill forecast, invoices, next payment, spend history and costs this month, a site's details, support tickets, backups of a deleted server, team members and WireGuard devices. A test pins the list.

A how-to answer comes from the user guide only. `read_docs` takes a topic and returns the page that matches it best: its text, public URL, console place, a Markdown `links` line for the end of the answer, and 3 other pages. A word of the topic in the page name, title or description counts 3, and in the text it counts 1. The `console` frontmatter field of a page is the console path for the task, such as `/settings/wireguard`. The answer links to both. `:server` in a path stands for a server ID.

## Page context

The console tells Compass the page and active team of the user, so "this server" has a meaning. On each route change, when the tab gets focus, and every 10 minutes while the tab has focus, `useCompassPage` posts the path and the active team to `central.assistant.page.set_page`. The path has no query string, because a query string can hold a token. Central keeps the page in the cache for 30 minutes, with one key for each user. With 2 tabs, the page of the tab that last had focus or changed route wins.

`current_page` returns the path, the team when the user is still in it, and the server in a `/servers/<id>` path, read with `frappe.get_list` as the user. A server or team of another team is not returned.

## Ask Compass

The server **Actions** menu and a failed event in Activity show **Ask Compass** when Flow's launcher is loaded. `useAskCompass` creates a Compass chat with a fixed question built from the page data, sends it with Flow's `run`, and opens the panel on that chat with `window.flow.open({ session })`. The question asks Compass not to make changes. A follow-up change still needs the team switch and the user's approval, because `create_session` makes every Compass chat an Ask chat. The `run` override counts the question against the hourly message cap.

## Actions

The agent changes data only through `act`, and only for a team whose owner turned on "Let Compass make changes". The switch is off by default.

The model only names an operation and its arguments. Central resolves the target record, writes the Approve card, checks the request again, and calls the endpoint as the user.

```text
user: "restart e2e-server"
   |
   v
list_actions: the actions for the team, only while the switch is on
   |
   v
act(operation, arguments)  --->  Approve card, written by describe_action
   |                             from the database: action, resource title,
   |                             team, effect. Model text is not used.
   v  the user clicks Approve
checks, in order:
   1. the operation is in ACTION_FUNCTIONS
   2. the Flow Session is in Ask mode
   3. the target record is found as the user
   4. the target team has the switch on, read now
   5. the user is under 20 actions this hour
   6. the arguments are clean, as for a read
   |
   v
the @public_api endpoint, as the user, through its own capability check
   |
   v
Resource Action or Version row -> Activity Event, actor = user, via Compass
```

`ACTIONS` has 8 operations. Each one can be undone. A test pins the list, so adding an action is a reviewed change.

| Operation | Effect |
|---|---|
| `servers.start_server` | The server starts and bills while it runs. |
| `servers.stop_server` | The server stops, and its sites are offline until it starts again. |
| `servers.restart_server` | The server restarts and is unreachable for about a minute. |
| `servers.rename_server` | The server gets the new name everywhere in the console. |
| `servers.resize_server` | A running server stops and starts again on the new plan, and the bill changes. |
| `snapshots.take_snapshot` | A paid snapshot of the server is taken. It bills per GB-month. |
| `snapshots.keep_snapshot` | The daily snapshot is kept past its usual deletion time. |
| `snapshots.set_automatic_snapshots` | The server's free daily snapshot is turned on or off. |

A resize has more limits, because it changes the bill:

- Compass passes only `plan`. It never passes `disk_gigabytes`, `includes` or `sub_category`: a larger disk cannot be made smaller again, and a composed size is not a plan the card can name.
- The plan must be in the team's own resize menu, from `get_server_plans` for the server's region. The card shows the current size, the new plan's size and its price.
- A plan whose disk size differs from the server's disk is refused, because a disk that grows cannot shrink again.
- A server on a trial is refused. Its resize chooses the paid plan the trial converts to, which is a billing choice.
- One server is resized through Compass at most once an hour.
- `act` runs the card's checks again before the change, because the record can change between the card and the approval.

These operations are never actions. A customer does them in the console.

| Operations | Reason |
|---|---|
| `servers.terminate_server`, `snapshots.delete_snapshots`, `firewall_rulesets.delete_firewall_ruleset` | They delete data. |
| `servers.create_server` | It creates cost. |
| `servers.set_server_public_ip`, `servers.set_server_ipv4_internet`, `servers.update_server_firewall`, `firewall_rulesets.save_firewall_ruleset`, `firewall_rulesets.set_server_firewall_rulesets` | They open a server to the internet. |
| `ssh_keys.create_team_ssh_key`, `ssh_keys.rotate_team_ssh_key`, `ssh_keys.delete_team_ssh_key`, `servers.set_server_ssh_keys` | They touch credentials. |
| `servers.set_termination_protection` | It removes protection from deletion. |

The rest of the write API is not an action today.

A server action is queued as a Resource Action. The job that moves the action on writes the Activity Event, and the queued row carries a note that Compass made it. The feed shows one event per change with the user as actor, marked "via Compass".

## Security rules

1. The model only names an operation. The name is looked up in `READ_NAMES` or `ACTION_NAMES`, then in `OPERATIONS` or `ACTIONS`. No model string reaches `frappe.get_attr`, `getattr`, `eval` or a shell.
2. An operation is a `@public_api` function that allows GET and not POST, or a read in `EXTRA_READS`. Each read in `EXTRA_READS` is a logged-in endpoint that checks the caller's capability, such as `billing:view`. A function that changes data is never an operation.
3. A read runs as the signed-in customer through the endpoint's own guard. A read for a team the customer is not in fails as text.
4. Arguments are named parameters of the function, with scalar values of at most 200 characters.
5. Flow commits a tool's writes. A read undoes its own writes with a savepoint. A billing projection ends the transaction for its own read-only one, which Frappe allows only with no writes pending. Then the read rolls back the rest of the transaction.
6. A result is cut to 8000 characters. A failed read returns one short sentence.
7. `read_docs` reads only the pages under `docs/content`. The topic only ranks them, and it never becomes a path.
8. The agent has only its 5 tools. It has no web search, no web fetch and no code execution.
9. A customer sees and changes only their own chats. Only staff can share a chat or search the users of the site. Central overrides Flow's `find_users`, `share_session` and `set_general_access` for this, because a chat holds team data.
10. A user sends at most 60 messages an hour. Central overrides Flow's `run` with a rate limit, because each message spends tokens on the operator's model account.
11. `test_flow_endpoints_are_the_reviewed_ones` lists every Flow endpoint. A Flow upgrade that adds an endpoint fails it until someone checks what a customer can do with the new endpoint.
12. Compass changes nothing unless the team owner turned on "Let Compass make changes". It is off by default, and only a member with `team:compass-actions` (Owner) turns it on.
13. An action is one of `ACTIONS`, a pinned allowlist. Delete, create, cost, public-network and credential actions are never actions. One resource per call, and at most 20 actions an hour for each user. An action can block endpoint arguments and limit how often one resource gets it.
14. Every action waits for the user's Approve in the chat. A Compass chat is always in Ask mode, and `act` refuses in any other mode.
15. The Approve card is written by Central from the database, not by the model.
16. An action runs as the user through the console's own endpoint and capability check. It appears in the team's activity feed with the user as actor, marked via Compass.

## Access

`setup_customer_access` runs in `after_migrate`, after Flow syncs its agents.

| Who | Gets |
|---|---|
| `Central User` | Flow User's permissions on Flow Session, Flow Run, Flow Agent, Flow Model and Flow Skill, as Custom DocPerm rows. Not Flow Trigger. Not the Flow User role, which has Desk access. |
| `Central User`, `System Manager` | The `central/Compass` agent. |
| `System Manager` only | Frappe's own `frappe/Flow` assistant, which writes records and runs code, and `central/Central Investigator`. |

Flow's agent sync does not change an agent's roles, so they stay after a migrate.

## Operation

- Turn the assistant on: connect a Flow Model in Desk and start the flow server. The console shows the Compass button when Flow is enabled and the user may read Flow Session.
- Turn it off for customers: disable the `central/Compass` Flow Agent.
- Chats are deleted 30 days after they go idle.
- Compass answers only about Frappe Cloud. For another topic it replies with `OUT_OF_SCOPE_REPLY`. This is a rule in its instructions, so a jailbreak can pass it. These limits bound the cost of one that does:
  - `MAX_ITERATIONS`: at most 12 model calls for one message. Flow's default is 100.
  - Set `{"max_tokens": 1024}` in the Flow Model's Extra Params. Flow sends it with every call, so it caps the length of each answer.
  - `MESSAGES_PER_HOUR`: at most 60 messages for one user in an hour.

## Validation

```bash
pilot frappe --site central.localhost run-tests --app central --module central.tests.test_assistant
```
