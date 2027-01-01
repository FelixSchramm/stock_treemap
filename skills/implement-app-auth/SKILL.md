---
name: implement-app-auth
description: Implement or adapt product-specific web login, registration and protected sessions in one app. Use for reusable FastAPI and browser authentication, Firebase Auth integration, or applying the pattern to a second independent product. Excludes ecosystem-wide SSO, CLI credentials and service accounts.
---

# Implement independent app authentication

Use the current repository as the target. Reuse the implementation pattern across products. Keep each product's accounts, sessions, provider project and authorization rules independent.

## Find the boundary before coding

- Read the repository instructions, assigned issue, its spec, existing identity provider, application factory, first browser requests, cache layers, jobs and file delivery. Limit edits to the requested slice. If the task is planning only, produce the plan without changing the product.
- Identify the enabled runtime explicitly. Distinguish public pages, self-service account pages, authenticated records, owner-only actions, trusted private deployments and demos. Preserve existing restrictions and data sources. Do not select private mode from a request header, query string or a failed login.
- Describe who owns existing records and how new accounts start. Where old data belongs to one owner, keep it owner-only. A new user gets an empty workspace until an authorized import or assignment exists. Never assign the first registrant as owner.
- Check existing stack and cost constraints. Prefer existing maintained SDKs. For a new low-cost Firebase setup, use email/password plus Google, separate projects per product and environment, no paid SMS. Respect an existing provider choice. If an SDK or runtime is uncertain, consult current official docs before coding.

## Make the reusable part small

1. Put verified identity, session operations, minimal configuration and provider adapters in an isolated module. Keep business-specific roles, data access, product branding and link destinations in the host app. Accept configuration from the host. Avoid imports of domain models from the reusable layer.
2. Scope external identities by product, verified issuer and subject. Map them to opaque stable internal IDs via an atomic unique constraint. A different project or issuer must fail validation before lookup. A session cookie can name another issuer than the sign-in token of the same account (Firebase does); verify the exact one per token kind and key both by one canonical issuer. Never join accounts by display name or email. Keep owner mapping explicit and server-side.
3. Separate browser sign-in from server authorization. Select only the methods the product enables. For Firebase, use the [web SDK](https://firebase.google.com/docs/auth/web/start) in memory, a same-origin protected POST and [Admin SDK session cookies](https://firebase.google.com/docs/auth/admin/manage-cookies). Validate the expected project, token kind, freshness, email verification where required, expiry and revocation. Keep credentials and Admin SDK calls on the server. Use provider libraries for verification and password handling.
4. Bind session cookies to the host with Secure, HttpOnly, SameSite and an explicit lifetime. Protect the exchange, logout and all mutations against CSRF, including origin validation. Never persist bearer tokens in browser storage, logs or URLs. A public configuration error must deny private work. Use trusted return paths and generic recovery messages. Distinguish local logout from revoking all sessions.
5. Check access before private loaders, cache hits, exports or job dispatch. Deny by default with an explicit list of public routes, so a new route is protected without further work. Require the verified email on every protected request, not only at the exchange. Derive ownership from the verified principal on the server. Scope list, detail, update, download and worker lookups to that owner. Never trust a request-selected owner. Use private no-store responses for session and sensitive content, including errors. Avoid cross-account 304 responses. Where the owner approves registrations, start every new account as waiting, read the state on every request rather than at sign-in, end open sessions on a block and keep the decision view and its actions owner-only.
6. Let the host compose the app and abort at startup when sign-in settings are missing or select another mode; a public entry point never falls back to an unauthenticated private app. Require TLS and the real peer address, and trust no forwarding header without an approved proxy design.
7. Render a public shell before private fetching. Keep logo, text, colors and routes configurable. Handle verification, reset, expired and signed-out states using the provider's supported flow. Clear account data, navigation state and in-flight responses on logout or account change, including tab and history restores.

## Prove reuse and isolation

Use synthetic users, fake SDKs, a fixed clock and isolated stores. Let the fake SDK accept another project's tokens, so the test shows the app's own separation. Match the repository's test tooling and document each untested live dependency.

| Scenario | Expected evidence |
| --- | --- |
| Anonymous visitor or incomplete configuration | Public landing only. No private fetch, loader or background work. |
| Two accounts in one product | Distinct workspaces. A stale selection or another user's object ID cannot return the other account's data. |
| Two products with identical synthetic subject or email | Different projects, audiences and host cookies. No shared session, accounts or records. |
| Invalid, expired, disabled or revoked session | Safe denial before data access. Reauthentication recovers without stale content. |
| Reset, repeated exchange, concurrent signup or logout | Generic messages, one mapping per identity and no private response restored on back navigation. |
| Existing private app and demo | Their documented access rules and offline operation still hold. |
| Sign-in disabled again | Listener closed or a public landing page without data and owner. Identity mapping unchanged, restorable from backup, private app not reachable. |

Where a repository already implements this module, exercise a second synthetic product by changing only configuration and host adapters. Report any remaining coupling.

## Hand over setup and rollback

Write an operator guide in the product's language, and test its commands and code offline:

- Settings by name without values, marking what reaches the browser and what is a server credential.
- Enabled sign-in methods, allowed origins and authorized domains, verification and reset templates, account linking, and current email limits and free-tier caveats with links to the official pages.
- Owner mapping, local logout versus revocation, backup and restore of the identity mapping, and what still blocks public traffic. In-memory sessions end at restart and do not span instances.
- Rollback that closes the public path first. Never point a public listener, proxy or DNS name at the unauthenticated private app. Keep the product key, provider project and identity mapping so accounts keep their IDs.
- The gate for later per-user data: server-derived ownership on every read, write, download, job and cache, proven with two accounts before use.

Keep provider setup, real credentials, billing, publication and deployment separate unless explicitly requested.
