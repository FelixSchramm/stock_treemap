# Reusable sign-in and independent accounts for the FastAPI web app

Epic: #553. Integration branch: `agents/app-auth`.
Implementation skill: `skills/implement-app-auth/SKILL.md`. Read it alongside this spec for the assigned slice.

## Goal
Give Stock Tree a branded landing page, Google and email/password sign-in, self-registration and an isolated personal area.
Make the same approach usable for another product through configuration and adapters in the existing repository.

## Success criteria
- Anonymous visitors in the future hosted mode see a public shell and account actions. No private requests or loaders run.
- Verify email before access. Support provider-managed verification and password reset, session expiry and logout.
- A verified account receives a stable product-local ID. A new user sees an empty personal area.
- Explicit owner mapping alone permits the legacy owner dataset. Registration never grants access to it.
- A stale response, cache, job, download or deep link cannot expose another user's data.
- Exercise two synthetic users and a second product with a separate provider project and branded configuration.
- Keep an implementation skill, offline regression checks and a German setup and rollback guide.

## Non-goals
- No shared accounts or SSO between products, new repository, paid SMS, custom password database or automatic account linking.
- No live signup, real credentials, DNS, publishing, billing, production configuration or changes on hal.
- No multi-user portfolio import, D1 cutover, hosted R2 access, report implementation or public market data. See #477, #480, #536 and #115.

## Constraints
- First provider: Firebase Authentication on the basic no-cost path. Use official SDKs. No dependency on Firestore.
- Reusable Python in src/portfolio_dashboard/identity and browser modules in web/static/js/auth. Host owns permissions and business data.
- Preserve the existing Streamlit auth.py, demo, direct private mode, _WriteGuard and per-session ad-hoc capabilities.
- Hosted mode is explicit and off by default. Incomplete configuration denies private access without reverting to private-network mode.
- In private mode the owner session may be enabled for #540. Private report reads keep the existing network rule.
- In hosted mode private-network addresses never confer identity. Keep forwarded writes blocked pending an approved hosting design.
- Use an issuer and subject verified for one product and project, an opaque internal ID and an explicit server-side owner binding.
- Keep mappings outside the dashboard snapshots in an isolated SQLite adapter. Preserve a replacement boundary for D1.
- Session exchange uses recent sign-in, in-memory client auth, secure host-only cookies, same-origin and CSRF checks.
- No passwords or tokens in app storage, logs or URLs. No real data in tests, screenshots or issues. Synthetic offline doubles only.
- Follow AGENTS.md and CODING_RULES.md. German user-facing UI and guides. English code, issues and skill.

## Glossary
- **Product** means an independent app with its own Firebase project, allowed origins, branding, cookies and user records.
- **Owner** means the server-configured verified principal allowed to use the original single-owner dashboard.
- **Member** means a verified account with its own workspace and no implicit rights to owner resources.

## Learnings
- `identity/config.py` parses `APP_AUTH_*` settings. `None` means the feature is off; the prefix is reserved, and any other `APP_AUTH_*` key without `hosted` or `demo` is an error. A new setting for private mode needs an explicit exception there.
- Only `HostedProductSettings.browser` may reach the browser. Origins need a DNS host, because Python and browsers serialize some IP literals differently.
- `identity/` imports only the standard library on load of `config.py` and `session.py` (checked by an isolated-interpreter test). Keep provider SDK imports in separate adapter modules.
- `FirebaseSessions.verify_session` returns the ID token issuer (`https://securetoken.google.com/<project>`) as `VerifiedIdentity.issuer`, not the session cookie issuer. Use it with subject and product key as the account key.
- `verify_session` also returns identities with `email_verified=False`; only `create_session` requires a verified email. Stores and hosts must check the flag themselves.
- `firebase-admin` is in the optional extra `firebase-auth`, which CI does not install. Tests inject a fake SDK through `load_sdk` and must not import `firebase_admin`.
- Use `AccountRepository.get_or_create` in `identity/store.py` for an opaque account ID. The SQLite adapter checks the configured product, canonical issuer and verified email before opening storage. The host assigns permissions and workspaces.
- Pass the absolute static, snapshot and business-store paths as `forbidden_roots` even before those locations exist. Reserve a dedicated private identity directory under a service-controlled parent.
- SQLite schema v2 adds `account_approval` next to the unchanged `account_mapping`; a v1 file is updated on first access, and an account without a row is waiting. Schema, version and first mapping commit together. See `docs/APP_AUTH.md` for backup and recovery.
- `web/server.py:create_app(source, app_auth=...)` selects the hosted FastAPI app. Pass `source=None` for the public shell and sessions without a dashboard dataset.
- `AppAuth` derives the expected Firebase issuer from `HostedProductSettings.browser.provider_project`. Owner access also requires a matching product key and the explicitly configured owner subject.
- The session status endpoint supplies the current CSRF proof, and a successful exchange returns its replacement. Status leaves the session cookie alone so an older response cannot clear a newer cookie.
- `AppAuth.install` checks the owner before routing except for explicit method/path allowlists. `require_owner` in `web/app_auth.py` reuses the verified principal for the request.
- The hosted dashboard marks its HTML with `data-hosted`. The shared browser API client reads the current CSRF proof from `GET /api/auth/session` before a dashboard POST.
- `web/public_login.py` registers the public login and its exact asset routes. `web/static/js/auth/` holds the lazy Firebase adapter, browser session client and reusable form behavior.
- `web/static/js/router.js:resumeView` rebuilds a return fragment from known dashboard routes and drops query parameters and free-form subroutes.
- `web/static/js/shell.js:protectHostedShell` requires a fresh owner check before startup. It covers the page (`data-covered`) after a tab change or a 401/403 until the newest check confirms the owner, and restores the focus. A persisted history restore returns through the public entry.
- `web/static/js/auth/login.js:mountLogin` switches the views of the public page (`login`, `register`, `pending`, `recovery`) without a URL change. `run` allows one provider operation at a time and picks texts by error code; `show` clears all inputs and focuses the heading.
- `web/static/js/auth/firebase.js` returns `null` instead of a token while the address is unverified, so the session API never sees that sign-in. Mail links return to `HostedProductSettings.origin` plus `/`.
- Test public views with `_account_views` in `tests/test_web_js.py` (fake provider, leak check) and `_public_page` in `tests/test_web_shell.py` (offline Chromium). The browser tests skip without a `chromium` on `PATH`; CI has one.
- `web/static/js/api.js:closeApi` ends a page for its account: open and later requests never settle, and only `/api/auth/` still works. Every identity change then loads a new document instead of resetting modules one by one.
- Use `_guard` and `_member` in `tests/test_web_js.py` for session changes with held answers. `test_member_owner_and_signed_out_states_in_chromium` in `tests/test_web_shell.py` runs two identities against the real hosted app through Playwright routes.
- `tests/test_web_isolation.py` is the two-product, three-account matrix. Add new private routes to the `paths` table of `test_only_the_verified_owner_reaches_a_private_loader`.
- Chromium applies `Set-Cookie` from a fulfilled Playwright route, so a replay can forward the browser's own cookie header. A fulfilled redirect is not intercepted again and leaves the offline harness.
- Session storage belongs to one tab. A browser leak check must read every tab that held private data, as the last test step in `tests/test_web_isolation.py` does.
- `web/public_login.py` is the host's page with product-neutral default texts; a host sets its own through `APP_AUTH_INTRO`, `APP_AUTH_SIGN_IN_LABEL` and `APP_AUTH_EMPTY_AREA_TEXT`. `identity/` and `web/static/js/auth/` must not name a host, which `test_the_reusable_modules_name_no_host` checks.
- `tests/test_app_auth_guide.py` executes the Python host and the backup command from `docs/APP_AUTH_SETUP.md` and compares its settings table with `identity/config.py`. Change the guide together with constructor signatures, `APP_AUTH_*` settings or the store schema.
- `public_routes` in `AppAuth.install` holds exact method/path pairs, so a route with a path parameter never matches and stays owner-only. A listed route is open to anonymous visitors and must call `require_user` itself.
- The safe landing page after a disable is the same hosted app without dataset, owner and web API key. The session API still accepts valid provider tokens there; only a stopped process or disabled provider methods prevent sign-in.
- `require_user` in `web/app_auth.py` admits approved accounts only and reads the state from the store on every request; the configured owner needs no approval. Waiting and rejected accounts keep a session that reaches just `/api/auth/`.
- `web/account_admin.py` and `web/static/js/auth/accounts.js` are the owner's account page. Code that uncovers a page (`data-covered`) after a request must first check that the tab is still visible.
- `.auth-page` and `.accounts-page` inherit `overflow-wrap: anywhere`, so a button in a narrow row can break within its word. Size such buttons from their label (`flex: 1 1 auto`) and test for a one-line height.
