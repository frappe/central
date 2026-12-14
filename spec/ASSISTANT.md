# Compass, the console assistant

## Purpose

The console assistant answers a customer's questions about their teams, servers, images, snapshots, firewall rules, SSH keys and activity, and how to do a task in the console. It reads data and the user guide, and changes nothing.

## Design

The assistant is a [Frappe Flow](https://github.com/frappe/frappe/tree/develop/frappe/flow) agent. Flow owns the chat panel, the model calls, the chat history and the flow server. Central owns the agent, its tools and who may open it. The code is in `central/assistant/`: `agents.py` declares the agent, `tools.py` holds the reads, and `access.py` the Flow overrides and permissions.

```text
/dashboard header "Compass" button (data-flow-toggle)
   |  Flow's launcher script, added by central/www/dashboard.py
   v
Flow chat panel ---> flow server ---> Flow Model
                        |  tool calls run as the signed-in customer
                        v
"central/Compass": list_reads, read, read_docs
                        |                       |
                        v                       v
OPERATIONS: the @public_api     docs/content: the user
functions that allow GET        guide pages and their
and not POST                    `console` frontmatter
```

A how-to answer comes from the user guide only. `read_docs` takes a topic and returns the page that matches it best: its text, public URL, console place, a Markdown `links` line for the end of the answer, and 3 other pages. A word of the topic in the page name, title or description counts 3, and in the text it counts 1. The `console` frontmatter field of a page is the console path for the task, such as `/settings/wireguard`. The answer links to both. `:server` in a path stands for a server ID.

## Security rules

1. The model only names an operation. The name is looked up in `OPERATIONS`. No model string reaches `frappe.get_attr`, `getattr`, `eval` or a shell.
2. An operation is a `@public_api` function that allows GET and not POST. A function that changes data is never an operation.
3. A read runs as the signed-in customer through the endpoint's own guard. A read for a team the customer is not in fails as text.
4. Arguments are named parameters of the function, with scalar values of at most 200 characters.
5. Flow commits a tool's writes. A read undoes its own writes with a savepoint.
6. A result is cut to 8000 characters. A failed read returns one short sentence.
7. `read_docs` reads only the pages under `docs/content`. The topic only ranks them, and it never becomes a path.
8. The agent has only its 3 tools. It has no web search, no web fetch and no code execution.
9. A customer sees and changes only their own chats. Only staff can share a chat or search the users of the site. Central overrides Flow's `find_users`, `share_session` and `set_general_access` for this, because a chat holds team data.
10. A user sends at most 60 messages an hour. Central overrides Flow's `run` with a rate limit, because each message spends tokens on the operator's model account.
11. `test_flow_endpoints_are_the_reviewed_ones` lists every Flow endpoint. A Flow upgrade that adds an endpoint fails it until someone checks what a customer can do with the new endpoint.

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

## Validation

```bash
pilot frappe --site central.localhost run-tests --app central --module central.tests.test_assistant
```
