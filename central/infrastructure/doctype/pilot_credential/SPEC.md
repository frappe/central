# Pilot Credential

## Purpose

A Pilot Credential is the identity that one server's Pilot uses to call Central. Pilot sends its token in the `X-Pilot-Token` header. Central stores only the SHA-256 hash of the current token. Every other record refers to the credential by its name, server, or audience, so a new token changes nothing for site login, GitHub connections, domains, or telemetry.

Pilot and the domain provider in the image read the token from the `pilot-central` key of the instance metadata on every call. They keep no copy.

## Replace the token of a running server

A System Manager selects **Replace Credential** on the form. For more servers, call `central.infrastructure.doctype.pilot_credential.pilot_credential.replace_credentials` with either `servers`, a list of server names, or `team`. It returns the number of queued credentials and the servers that have no active credential. A job on the long queue pushes 10 credentials in turn. Central can also [do this on a schedule](#replace-old-tokens-automatically).

1. The job reads the server's metadata from Atlas. It stops when `pilot-central` is missing, when a value is empty, hidden, or shortened, or when the token on the server is not a token of this credential.
2. Central saves a pending token beside the current one and accepts both.
3. The job replaces only the token in `pilot-central`, writes the whole map back, and reads it again to confirm.
4. When the server first uses the pending token, it becomes the current token and the old one stops working.

The pending token is encrypted and stays the same until the server uses it. A repeated run, or two runs at once, send the same token, so a push that fails or has no clear result never cuts the server off. Central removes the pending token when the server uses it, or when the credential gets a token through creation or enrolment. A call that Pilot sent with the old token just before the switch can get one 401.

| Replacement Status | Meaning |
| --- | --- |
| Requested | The job has not finished. A request that stays here can be repeated. |
| Waiting for Server | Atlas holds the new token. The server has not used it yet, and both tokens work. |
| Old Token Ended | The old token is refused, and the server has not used the new one yet. The status becomes Replaced at the first use. |
| Replaced | The server uses the new token. The old one is refused. **Last Replaced At** gives the time. |
| Failed | The new token is not confirmed on the server. The old one works. **Last Replacement Error** gives the reason. |

An error on a repeated run keeps **Waiting for Server**, because the token is already on the server. Errors never show a token, and an unexpected error shows only its type.

## Which servers can get a new token?

| Server | Result |
| --- | --- |
| Running | Pilot reads the new token on its next call. |
| Stopped or sleeping | Atlas saves the new token and does not start the server. The server reads it when it starts, and the old token works until then. |
| Migrating or in rescue mode | Atlas refuses the change, and the status is Failed. Repeat it when the server is back to normal. |
| Terminated | Its credential is Revoked, so there is nothing to replace. |

## Replace old tokens automatically

**Pilot Token Lifetime (Days)** in Central Settings turns this on. 0 is the default and turns it off. An hourly job, `token_lifetime.enforce_token_lifetime`, then does this work:

| Credential | Action |
| --- | --- |
| Its token is older than the lifetime, counted from **Last Replaced At** or from the creation of the credential | Queue a replacement. |
| Its new token has waited longer than the lifetime on a stopped or sleeping server | End the old token. The job first reads the server from Atlas again. It must be stopped, and its metadata must hold the new token. |
| Its new token has waited on a running server for longer than the lifetime and at least 2 days | Alert the operators once and show it in **Last Replacement Error**. The old token keeps working. |

A run queues at most 100 replacements and ends at most 100 old tokens. The credential with the oldest attempt goes first, or the oldest credential when Central never tried. A credential gets at most one attempt in 6 hours, so a failure is tried again after that pause.

A new token that no server used is not replaced again while it waits, or while the server stays stopped after its old token ended. The first use of the token makes the credential due again.

The 2 days come from the life of the telemetry token. A healthy Pilot that has nothing else to ask calls Central once a day to renew that token, so a running server can keep both tokens valid for a day.

## End the old token by hand

**End Old Token** is available while the status is **Waiting for Server**. Central then refuses the old token at once. Use it when the old token is in the wrong hands and the server does not call Central soon, for example because it sleeps. A server that cannot read the new token loses access to Central, so on a running server first wait for **Replaced**.

A new token does not help while someone can still read the server's metadata. Close that access first. **Revoke** refuses both tokens.
