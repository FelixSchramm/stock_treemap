# Private online hosting

Epic: #480. Integration branch: `agents/private-hosting`.

## Goal
The web app can run online for the owner alone, reading the published snapshots from private object storage.
This epic prepares it and puts nothing online.

## Success criteria
- One command starts the hosted app. It never starts without sign-in, and only the configured owner gets in.
- Every route has an entry in a tested table: public, owner read, owner write or refused.
- All reading views work at phone and desktop width. Features that need the private side are not offered.
- An outage of the storage keeps the last complete data with a notice.
- Private answers are never cached; versioned code files are.
- The image builds and starts in CI. Update and way back are documented.
- The owner has a German guide with a provider comparison and one recommendation.

## Non-goals
- Creating accounts, buckets, domains, keys or timers, a deployment, or any cost.
- Several users, data per account, bookings, requests, reports or ad-hoc analysis online.
- D1 projections. #501 only measures whether they would help.
- Changes to the direct private web app, the demo, the MCP service and the Streamlit app.

## Constraints
- Build on #553: `AppAuth`, `identity/`, `web/public_login.py`. Read `docs/specs/app-auth.md` with its learnings first.
- Hosted is off by default. A missing setting ends the start; it never falls back to an app without sign-in.
- A network address or proxy header never gives identity. Forwarded headers count only with `APP_AUTH_TLS_PROXY=1`, and then only for the scheme and the sign-in limit.
- One process. Sessions and limits live in memory; a restart signs the owner out.
- The hosted process only reads from storage and gets no key that can write.
- The repository is public: synthetic data only, no real domain, project, bucket or account. Logs and messages carry codes, no values.
- Tests are offline. Container builds run in CI only. At most two test processes on the worker's machine.
- Code and issues in English; messages to the owner and guides in German.

## Glossary
- **Hosted app**: the web app with sign-in, started by `python -m portfolio_dashboard.web.hosted`.
- **Private side**: the calculation worker with its web app, MCP service and journal.
- **Snapshot**: one published generation of results, named by its manifest.
- **Platform proxy**: the part of the hosting provider that ends TLS and passes requests to the container.

## Learnings
- `web/app_auth.py` bounds its two pools by different rules: `_remember_session` (three per account, 503 when full, only the owner displaces others) and `_remember_bootstrap` (the oldest anonymous entry goes). Both run while the caller holds `_lock`.
- A refused sign-in raises before any session changes, so the browser keeps its current session or bootstrap and can try again.
- `tests/test_web_auth.py`: `_use_live_clock_claims(hosted, subjects)` gives further synthetic accounts and lets sessions expire with the injected clock; `_session_pool(app)` reads the stored sessions.
- A new `APP_AUTH_*` text goes through `BrowserProductSettings` in `identity/config.py`, is escaped in `web/public_login.py` and needs a row in the settings table of `docs/APP_AUTH_SETUP.md`, which `tests/test_app_auth_guide.py` compares with the code.
- The sign-in page defaults are product-neutral. `test_the_second_product_shows_only_its_own_branding` in `tests/test_web_isolation.py` fails if "Depot" returns to the library product's page.
- `web/hosted.py` is the only hosted start: `build_app(environ)` ends with `SystemExit` naming the setting, `parse_cli` reads address and TLS files, and `main` sets the uvicorn proxy options.
- `AppAuth(owner_only=True)` leaves out `/accounts` and `/api/accounts`. Pages carry `data-owner-only="true"`; scripts read it as `dataset.ownerOnly`, because the fake DOM in `tests/fake_dom.mjs` has no `hasAttribute`.
- `tests/test_web_hosted.py`: the `hosted_env` fixture gives complete `dir` and `r2` settings with a synthetic provider and R2 client. A new required setting is covered by the test over every missing combination once it is in that fixture.
- Every hosted route needs a row in `## Routentabelle (Hosted)` of `docs/APP_AUTH.md`. `test_every_route_blocks_untrusted_callers_behind_tls_proxy` in `tests/test_web_isolation.py` checks the behaviour of its class, and `_proxy_path` there fills new path placeholders.
- With `APP_AUTH_TLS_PROXY=1` only `TLS_PROXY_WRITES` in `web/app_auth.py` may be written, even from loopback; `_WriteGuard` and `_boundary` both read this list.
- Behind the TLS proxy bootstraps are signed values without a stored record: use `_is_active` and `_consume` in `web/app_auth.py`, not `_records`, for a handle that may be a bootstrap.
- `create_app` derives `read_only_hosted` (hosted without a request client) and uses `HOSTED_READ_ONLY_MESSAGE` for requests, saving and `/api/reports`; scripts read `dataset.hosted`. A feature that is not offered online is refused there with a German text, never by a missing route, which answers in English.
- `draftEditor` in `valuation-editor.js` shows `save_disabled` also without a save button; the ad-hoc editor passes `null`, because its intro already says that nothing is saved.
- The Chromium tests in `tests/test_web_shell.py` need `chromium` on `PATH` and skip without it. To walk the hosted views, wait until `#view` no longer says "geladen": `networkidle` is already true while a view still loads.
- `SnapshotCoordinator(retain_snapshot=True)` in `snapshot_source.py` is the only place that holds the last snapshot and paces retries (`_retry_at`). `create_app` sets it from `read_only_hosted`; the other apps keep reading on demand and try again at once.
- `_build_s3_client` is shared with the Streamlit reader and the request uploads. Only `web/hosted.py` passes `bounded=True` for short time limits.
- `FakeR2Client.offline` in `tests/test_snapshot_source.py` simulates a storage outage and `.calls` lists the reads; `hosted_storage_clock` in `tests/test_web_hosted.py` moves one clock for source, app and status.
- The `private` middleware in `web/app_auth.py` sets the cache header of every hosted answer. Only a 200 whose handler set `request.state.cache_versioned_asset` gets a lifetime; a new route is `private, no-store` without further work.
- `test_hosted_browser_reuses_assets_and_forgets_private_history` in `tests/test_web_hosted.py` runs the hosted app over HTTPS on loopback with a pinned throwaway certificate. Record requests in the server, because Playwright's request routing turns the browser cache off.
- An anonymous `GET /api/auth/session` always sends `Clear-Site-Data`, so the first dashboard load after each new sign-in fetches every code file again; only later loads use the browser cache.
- `scripts/hosted_load_times.py` measures each hosted view offline (`--size small|large`, `--delay-ms`). `_scale_lists` grows the Watchlist and the valuation overview with the company count; Depot positions, risk and markets keep the demo's size.
- With 200 synthetic companies the hosted process peaks at 850 to 925 MiB on the Pi, because it keeps every analysis file in memory. Container limits and the provider comparison have to allow for that.
- Every hosted data view reads the whole snapshot before its first answer, after a start and again after a publication that changes the files. Until #721 is done, a readiness check on a data route can take about 19 s at 50 ms per read.
- The Docker target `web` runs as UID 10001 with a writable `/tmp` for `HOST_IDENTITY_DIR`. The hosted entry chooses the port from `--port`, `DEPOT_WEB_PORT`, `PORT`, then 8505.
- `GET /health` returns the fixed body `ok` without opening storage or checking a session. The container job uses it for liveness and limits the demo snapshot files to the objects named in the packaged manifest.
- `docs/CONTAINER.md` records the release order. The web reader supports the current and previous schemas, so update it before the worker and roll it back after the worker and compatible snapshot.
- `python -m portfolio_dashboard.web.hosted_check URL` checks the hosted app anonymously; codes and timer templates are in `docs/HOSTED_CHECK.md`. Exit code 0 means no finding, 1 a finding, 2 an invalid argument.
- `test_hosted_check_accepts_the_real_app` in `tests/test_web_hosted.py` runs that check against the real app. A change to the sign-in form id, the `/dashboard` redirect, `/health` or the cache headers also needs a change in `web/hosted_check.py`.
- `test_hosted_browser_release_check` in the same file walks sign-in, all main views, expiry, stale data, a storage outage and logout at 390 and 1280 px. A new main view gets a row in its list.
- `docs/HOSTING.md` is the owner's guide. `tests/test_hosting_guide.py` compares its settings tables with every quoted upper-case name in `identity/config.py` and `web/hosted.py`, so a new setting needs a row there and in `docs/APP_AUTH_SETUP.md`.
- The `check` fixture in `tests/test_hosting_guide.py` runs the real hosted check against any `answer(path)`. A platform 404 gives `HEALTH_INVALID` and `SIGN_IN_INVALID`, a missing DNS entry `UNREACHABLE`, and an old origin `PRIVATE_STATUS`.
- The hosted check passes without `APP_AUTH_FIREBASE_API_KEY`, although sign-in is then off. Only a real owner sign-in proves that part.
