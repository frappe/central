# Central Spec

## What does v0.2 cover?

v0.2 covers trial signup, Pilot server creation and access, plain Ubuntu creation, server power actions, resize, snapshots, and the web console. Central routes custom domains through Site Domain, registers each region's Cargo, and asks Pilot to rename the trial site and the admin domain. The regional proxy terminates TLS for a regional name. Pilot holds the certificate for a custom domain.

- [Integrations](INTEGRATIONS.md): ownership and the contracts with Atlas, Pilot, and Cargo.
- [Staging validation](STAGING_VALIDATION.md): contract tests, region connection, and staging evidence.

Open work is tracked in [GitHub issues](https://github.com/frappe/central/issues).

Each module specification below describes current behavior. Update it in the same change as the behavior.

## Module specifications

- [Team network identity](../central/identity/doctype/team/SPEC.md): allocation, immutability, and migration of tenant IDs.
- [Signing keys](../central/central/doctype/central_sso_settings/SPEC.md): separate Atlas, Pilot, and OIDC trust, operator initialization, and token verification.
- [Regional configuration](../central/infrastructure/doctype/region/SPEC.md): signed connection checks, tenant selection, and regional identity.
- [Image offerings](../central/infrastructure/doctype/image_offering/SPEC.md): presentation records and on-demand regional System image discovery.
- [Pilot credentials](../central/infrastructure/doctype/pilot_credential/SPEC.md): the token of a server's Pilot, and how an operator replaces it on a running server.
- [Resource actions](../central/infrastructure/doctype/resource_action/SPEC.md): durable intent, states, authorization, and recovery for server operations.
- [Activity ledger](../central/central/doctype/activity_event/SPEC.md): how events are recorded, visibility, and retention.
- [Team SSH keys](../central/infrastructure/doctype/team_ssh_key/SPEC.md): public login keys, server selection, and rotation.
- [WireGuard devices](../central/infrastructure/doctype/wireguard_device/SPEC.md): customer devices on the regional WireGuard gateway, removal, and restore.
- [Proxy routes](../central/infrastructure/doctype/site_domain/SPEC.md): site and custom-domain routes on the regional proxy, with retry and delete.
- [Blocked domains](../central/infrastructure/doctype/blocked_domain/SPEC.md): scoped exact and prefix reservations for customer names, with operator conflict review.
- [Trial sites](../central/infrastructure/doctype/site/SPEC.md): the site a Pilot image carries, its predictable address, and the signup handoff.
- [Products](../central/signups/doctype/product/SPEC.md): apps customers sign up for from their own page, and the image their trial starts.
- [Signups](../central/signups/SPEC.md): welcome credit, the trial clock, its emails, conversion to paid, and affiliate referrals.
- [Trials operator guide](TRIALS_OPERATOR_GUIDE.md): settings to check and Desk tasks for trials and credit, in plain words.
- [Team mail tenants](../central/services/doctype/team_mail_tenant/SPEC.md): mail for a Team in a region, the Mailroom tenant behind it, its states, and the Desk actions.
- [VM snapshots](../central/infrastructure/doctype/vm_snapshot/SPEC.md): the free-snapshot pricing rule, daily snapshots, terminate with a snapshot, and restore.

## Cross-cutting specifications

- [IAM](IAM.md): Central identity and permission model.
- [Capabilities](../CAPABILITIES.md): the capability vocabulary and fixtures contract.
- [SSO](SSO.md): login flows, token types, and consumer contracts.
- [Inbound webhooks](WEBHOOKS.md): the contract a region signs and sends its reports with. Share it with Atlas and Cargo.
- [Frappe Connect](CONNECT.md): the planned contract for partner teams and partner links. Share it with the Connect developers.
- [Abuse protection](ABUSE.md): the planned abuse cases, policy engine, report intake, customer messages, and the Central side of the Atlas contract.
- [CERT-In](CERT_IN.md): the planned incident reporting to CERT-In.
- [Abuse layouts](ABUSE_LAYOUTS.md): the planned abuse DocType mockups, awaiting engineer approval.

## Billing

- [Billing architecture](../central/billing/ARCHITECTURE.md): the billing code map and domain rules.
- [Metered services API](../central/billing/docs/metered-services-api.md): usage reporting for metered services.
