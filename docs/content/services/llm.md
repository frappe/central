---
title: LLM
description: Turn on AI inference for your team, create an API key, call a model, and control what each key spends.
sidebar_position: 2
---

LLM gives your team AI inference through an API that is compatible with the OpenAI and the Anthropic SDKs. You call hosted models and models from other providers with one key.

Go to **Services**, then click **LLM**.

<picture>
  <source srcset="../media/dark/services/llm.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/services/llm.webp" alt="The LLM page. The summary shows the spend of this month, the monthly limit, and the number of live keys. The Usage tab shows cost, requests, and tokens by model.">
</picture>

:::note
Reading this page needs the **Owner**, **Admin**, **Developer**, **Viewer**, or **Billing** role. Every change needs one of these roles, except **Viewer**. A team with a server on a free trial cannot turn on LLM.
:::

## Turn on LLM

Go to **Services > LLM**. Click **Enable for team**.

## Create an API key

1. Click **Create key**.
2. Type a **Label**, such as `n8n prod`.
3. Select the **Geography**. The geography sets where the requests of the key are served. You cannot change it later.
4. Type the **Cap (USD)**. This is the most that the key can spend in a month, in whole dollars. The minimum is `1`.
5. Click **Create**.

<picture>
  <source srcset="../media/dark/services/llm-create-key.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/services/llm-create-key.webp" alt="The Create API key dialog on the LLM page. The title is storefront chatbot, the geography is India, and the cap is 25 dollars a month.">
</picture>

A dialog shows the **API key**.

:::caution
The console shows the key only one time. Copy it before you close the dialog. If you lose it, revoke the key and create a new one.
:::

A new key can take a few minutes to start working. Your plan sets how many live keys your team can have. The summary shows this number under **Live keys**.

## Call a model

Click **How to call**. The dialog shows the base URL and an example request for each geography.

<picture>
  <source srcset="../media/dark/services/llm-how-to-call.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/services/llm-how-to-call.webp" alt="The How to call the models dialog. The OpenAI compatible tab shows the base URL of the geography and an example curl request.">
</picture>

A key works only in its own geography. Use the base URL of that geography.

| SDK | Base URL | Key header |
| --- | --- | --- |
| OpenAI | `<gateway URL>/openai/v1` | `Authorization: Bearer <key>` |
| Anthropic | `<gateway URL>/anthropic` | `x-api-key: <key>` |

Set the model to a **Model key** from the **Models** tab. This example sends a chat request with the OpenAI API:

```bash
curl <gateway URL>/openai/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "<model key>", "messages": [{"role": "user", "content": "Hello"}]}'
```

### Use the fallback models

A model can have fallback models. To use them, send `"server_fallbacks": true` in the request:

```bash
curl <gateway URL>/openai/v1/chat/completions \
  -H "Authorization: Bearer $API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "<model key>", "server_fallbacks": true, "messages": [{"role": "user", "content": "Hello"}]}'
```

When the model fails, the gateway sends the request to its fallback models in the order that the **Models** tab shows. It tries up to 3 of them and skips a model that your key cannot call. The `X-Grove-Fallback` response header names the model that answered. A fallback model bills at its own price.

## See the models

Click the **Models** tab. Select a **Geography** to see the models that your keys can call there.

<picture>
  <source srcset="../media/dark/services/llm-models.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/services/llm-models.webp" alt="The Models tab. A table lists each model with its provider, model key, input and output types, and the APIs that it supports.">
</picture>

| Column | Shows |
| --- | --- |
| **Provider** | The company that runs the model. A shield icon means that the provider keeps nothing of your requests. |
| **Model key** | The value to send as `model` in a request. Click it to copy it. An arrow icon means that the model has fallback models. Hold the pointer on the icon to see them. |
| **Input** and **Output** | The types of data that the model reads and writes, such as text, images, or audio. |
| **API** | The SDKs that can call the model. Hold the pointer on the value to see each path that the model answers on. |

## Read your usage

The summary shows the cost of this month, the number of requests and tokens, and the cost that the month is on pace for. Click the refresh icon to get new figures. You can refresh 2 times an hour.

The **Usage** tab shows **Cost**, **Requests**, and **Tokens** for each day, and a table for each model. Select a key or a period to change what it shows. The periods are **Last 7 days**, **Last 30 days**, **This month**, and **Last month**. Days are in UTC.

## Control spend

Each key has a cap. A key that reaches its cap is refused until the next month or until you raise the cap.

When a key spends a share of its cap, the members who can see LLM get a notification. They get it one time for each cap. They get it again after you change the cap of the key, or in a new month.

The share is 85% unless you change it on the **Settings** tab of the LLM page. Choose **Off** to turn the notification off for the team. A member can turn it off for themselves in **Settings > Notifications**.

Your plan has a **Monthly limit**. The caps of all live keys and the spend of this month must fit in this limit.

<picture>
  <source srcset="../media/dark/services/llm-keys.webp" media="(prefers-color-scheme: dark)">
  <img src="../media/light/services/llm-keys.webp" alt="The API keys tab. A table lists three keys with their geography, creation date, and spend of this month against the cap of each key.">
</picture>

To change the caps:

1. Click the **API keys** tab. Click **Set caps**.
2. Type a new **Cap (USD)** for each key that you want to change.
3. Click **Save caps**.

The console saves all caps together. If the total passes your monthly limit, the console saves none.

Your team pays for its usage at the end of the month. If an invoice is unpaid, the **API keys** tab shows **Keys are paused** and every key is refused until you pay.

## Revoke a key

You cannot undo this.

1. Click the **API keys** tab.
2. Click the actions menu on the key. Click **Revoke**.
3. Click **Revoke** to confirm.

Apps that use the key stop working in a few minutes. The cap of the key becomes free for another key.

## Log prompts and outputs

Click the **Settings** tab. Turn on **Log prompts and outputs** to keep the prompts and the model replies. Support can then look into a failed request. This is off until you turn it on.

## Limit where your keys work

By default, a key works from any address. You can make all keys of your team work only from the IPv4 addresses that you choose.

1. Click the **Settings** tab. Click **Edit** next to **Allowed IPs**.
2. Type an address, such as `203.0.113.7`, or a range, such as `203.0.113.0/24`. You can add a note.
3. Click **Add address** for each other address. You can have 50 entries.
4. Click **Save**.

Add the public address of every server that uses a key. A request from another address gets a `403` error. A change can take a few minutes to apply.

To let your keys work from any address again, remove every entry and click **Save**.

## See who changed LLM

Click the **Activity** tab. It lists each change to LLM with the person who made it:

- LLM turned on.
- An API key created or revoked.
- A new monthly cap.
- Prompt logging turned on or off.
- A change to the allowed IPs.
- A new usage alert share.

Click a row to see the values, such as the geography and the cap of a new key. You see these events when your role can view services.

The tab does not list requests to the models. To see them, use the **Usage** tab.

## If LLM is under maintenance

The page shows **LLM service is under maintenance** when it cannot reach the service. Your API keys keep working. You cannot see or change usage, keys, and caps until the service is back.

## See also

- [Object Storage](/services/object-storage)
- [Roles and permissions](/team/roles)
- [Credits and spend limits](/billing/limits)
- [Invoices](/billing/invoices)
