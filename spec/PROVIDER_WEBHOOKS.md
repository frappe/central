# Provider webhooks

## Purpose

This document is the contract for webhooks that an outside provider sends to an app of Frappe Cloud, such as Intuit for QuickBooks. A provider allows one webhook URL for each app, but the events belong to many customer sites. Central receives all of them, checks the provider's signature, and sends each event to the site its account is connected to.

Share this document with the developers of an app that receives provider webhooks.

```text
Intuit ── POST /api/method/central.api.webhooks.receive?provider=quickbooks
             │  check, store, answer
             ▼
        Provider Webhook Event ── one job for each site ── POST https://<site>/<app endpoint>
```

[Inbound webhooks](WEBHOOKS.md) is a different contract, for the regions that report to Central. Meta WhatsApp webhooks use the account routes below, but keep their own endpoint and format.

## Records

| DocType | Holds |
|---|---|
| OAuth Provider | The app's keys, and the **Webhook Secret** that the provider signs with. |
| OAuth Account Route | Which site one account of a provider goes to, the address of that site, and the secret that Central signs that site's events with. The name is `<provider>:<account ID>`. |
| Provider Webhook Event | One event of one account, with its status and tries. |

The sandbox and the production environment of a provider have different keys, so each one is an OAuth Provider: `quickbooks` and `quickbooks-sandbox`.

Only a System Manager reads routes and events.

## Connect an account

1. The site starts the sign-in through its Pilot, and the user signs in at the provider. See `central/api/oauth.py`.
2. The provider names the account on the callback. For QuickBooks, this is `realmId`. Central keeps it with the code, because the site could change it.
3. The site calls `relay_token` through its Pilot. Central swaps the code only for the site that started the sign-in: the same team, server and site key. It refuses an account that goes to another site before it uses the code.
4. Central swaps the code, and reads the account at the provider with the new token. This proves that the user may use the account. The `realmId` goes through the browser, so on its own it proves nothing.
5. Central saves the route. The answer is the provider's token, with `account_id` and `webhook_secret`. The site stores both.

A refusal is one of these texts, which the site matches:

| Text | Meaning |
|---|---|
| `account_missing` | The provider named no account. |
| `account_in_use` | The account goes to another site. Disconnect it there first. |
| `account_not_proved` | The new token cannot read the account. |
| `account_check_failed` | The provider did not answer the check. Sign in again. |
| `pilot_update_required` | The site's Pilot sends no site name and key. Update Pilot, then sign in again. This comes from `start`, before the provider's page. |

## Refresh a token

The site calls `relay_token` with `grant_type` `refresh_token`, `refresh_token`, `account_id` and `webhook_secret`. Central refuses with `account_not_connected`, before it calls the provider, unless both of these are true:

- The calling site owns the route: the same team, server and site key (see [Which site calls](#which-site-calls)).
- `webhook_secret` is the secret of that route. For 24 hours after a new sign-in, Central also accepts the previous secret.

A copy of a site has the secret but another site key, so Central refuses it, also on the same server. A renamed site keeps its key, so it can refresh. When the route has no Site record, Central saves the new name on the route. A route with a Site record sends to the address of that record, so a rename onto a record or away from one needs a new sign-in.

After `account_not_connected`, the user must sign in again.

## Which site calls

All sites on one server use the same Pilot credential, so Pilot names the calling site in the header `X-Pilot-Site`, and sends its site key in `X-Pilot-Site-Key`. Pilot checks the site's own token first, and only Pilot sets these headers.

The site key is a SHA-256 hash of the site's database name. A rename keeps the database, so it keeps the key. A copy of a site, a new site and a restore into a new site each get a new database, so they get a new key. Central stores only the hash. The key, not the name, decides which site owns a route: sign-in, refresh and disconnect all use one check, `CallingSite.owns`.

Central makes a Site record only for the first site of a server. It knows the sites like this:

- **The first site** is the Site record. Central accepts its address, the name that the customer chose for it, and `site.local`, the name from the image.
- **Any other site** is known by its server and its name on that server. Its first sign-in saves both on the route, with the host of the return URL. This makes no Site record, so it starts no trial and changes no bill.

The host of the return URL must be an active address of the server, and not the address of another Site record. Central links each domain of a server to the Site record, so that link does not show which site uses the domain.

Before each event to a site with no record, Central checks that the address still belongs to the server. If it does not, Central sends nothing, because the address can now belong to another customer.

Limits:

- An older Pilot sends no name and key. Central refuses its sign-in for a provider with webhooks with `pilot_update_required`, and the site asks the user to update Pilot. Mail providers do not need the key.
- After a rename, Central keeps the route's host. Pilot keeps the old hostname by default. When the owner removes it, events stop until the site signs in again.

## Disconnect an account

The site calls `central.api.oauth.disconnect` through its Pilot with `provider` and `account_id`. Central deletes the route and the stored events of the account. Only the site that owns the route can do this. Any other caller, also a call with no site key as from an older Pilot, gets `account_not_connected`. The site must not send that disconnect again.

This check prevents errors between sites. It does not stop a person who controls the server, because all sites of a bench share its files.

Central also deletes the route when the site is deleted, when its server is terminated, and when the site answers 410.

## What a site receives

Central sends one event in each `POST`:

```json
{
  "provider": "quickbooks",
  "account_id": "9130350000000000",
  "event_id": "the provider's event ID",
  "type": "qbo.customer.updated.v1",
  "occurred_at": "2026-12-01T10:00:00Z",
  "resource": {"type": "customer", "id": "42"},
  "data": {}
}
```

`data` is the provider's own event, unchanged.

The headers follow [Standard Webhooks](https://www.standardwebhooks.com):

| Header | Value |
|---|---|
| `webhook-id` | The ID of the event at Central. It is the same on each try. |
| `webhook-timestamp` | The time of this try, in Unix seconds. |
| `webhook-signature` | `v1,` and the base64 HMAC-SHA256 of `<webhook-id>.<webhook-timestamp>.<body>`. `webhook_secret` is `whsec_` and a base64 text. The key is the decoded bytes of that text. |

For 24 hours after a new sign-in, `webhook-signature` holds two signatures with a space between them, for the new secret and the previous one.

The site must:

1. Accept the request when one signature matches. Compare in constant time, against the exact bytes of the body.
2. Refuse a timestamp that is more than 5 minutes from its own clock.
3. Store the event and answer 2xx within 10 seconds. Do the work in a job.
4. Ignore an event that it has already stored. Central can send an event more than once.
5. Not depend on the order of the events.

## Answers and retries

| Answer | What Central does |
|---|---|
| 2xx | Marks the event **Delivered** and deletes its body. |
| 410 | Deletes the route and its events. In the first 10 minutes after a sign-in, Central tries again, because the site may not have saved the account yet. |
| 401, 403, 404, or no answer in time after the connection | One account has a problem. Central holds the events of this route until the next try, and sends the events of the site's other accounts. |
| No connection, 429, 502, 503, 504 | The site cannot take events now. Central holds all its events until the next try. |
| Any other | Tries this event again later, and sends the next one. |

Central does not follow a redirect. The first retry is after about 30 seconds. The wait doubles after each try, up to one hour. After 24 hours the event is **Dead**. A System Manager can send a dead event again with **Send Again** on its form while it has its body.

The metrics count these events with the webhook name `<provider> gateway`, so the alert **Central cannot deliver webhooks** covers them.

## What Central keeps

- A body is encrypted in the database. Central deletes it on delivery, and 7 days after the event is dead.
- An event for an account with no route is **Dropped**. Central keeps no body for it.
- An event record is deleted after 30 days. Until then, a repeated delivery of the same event is ignored.
- No log holds a body, a token or a secret. An error is logged as its type and place in the code.

## Replace a webhook secret

1. Make the new secret at the provider.
2. Save it as **Webhook Secret** on the OAuth Provider.

Central accepts the replaced secret for 7 more days.

## Add a provider

1. Add an adapter to `central/integrations/oauth/adapters.py`, and its defaults to `setup.py`.
2. Set `needs_site`, `account_param` and `site_webhook_path`. Write `is_account_of_token`, `verify_webhook` and `split_webhook`.
3. When the provider checks the URL first, write `answer_handshake`. When it needs its own reply, write `acknowledge`. When it sends no event ID, check that `get_dedupe_key` fits.
4. On the OAuth Provider, enter the keys and the webhook secret. Copy the **Webhook URL** to the provider's app.

The hooks `subscribe`, `renew_subscription` and `unsubscribe` are for a provider that needs a subscription for each account. No code calls them yet, because Intuit subscribes the app as a whole.
