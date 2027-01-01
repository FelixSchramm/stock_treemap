# Ask Claude about the Depot and run a value analysis over a private MCP service

Epic: #482. Integration branch: `agents/portfolio-mcp`.

## Goal
The owner asks Claude, in the app or on claude.ai, about the Depot, returns, risk, Watchlist and stored analyses, and gets a value analysis built on the dashboard's own data. A small private MCP service on hal answers. The web provides cross-checks and fills gaps only.

## Success criteria
- Claude answers questions about holdings, weights, returns, bookings, signals and reports with the numbers of the dashboard, including their date and the reason for a missing value.
- A value analysis works for stored shares at once and for any other supported share after a fresh load.
- Three DCF cases are calculated by the existing Python core, never by the model.
- A finished analysis enters the report archive of #536 only after the owner agrees.

## Non-goals
- Bookings, corrections and Watchlist changes (epic #481, next run).
- D1, hosting outside hal, other users, OAuth, a second calculation of any figure.
- Installing or starting the service, opening Tailscale Funnel, real credentials, merge to `main`: separate steps by the owner.

## Constraints
- Off by default. Own process on `127.0.0.1` with one path. The web app itself is never exposed.
- Every request needs the header `X-API-Key`; only the configured public host and localhost are accepted.
- Tools of this epic are read-only except the confirmed report import. Results are bounded. No tool takes SQL, file paths, URLs to open or Sheet ranges. A source link is stored as text only.
- A figure missing in own data may be researched on the web and used in the DCF after the owner confirmed value and source. It is marked as supplemented and never replaces an own value.
- EUR amounts may be returned to the authenticated owner. Logs, errors and GitHub never contain amounts, holdings, keys or payloads.
- The only new dependency is `mcp`, pinned to 2.3.0. No database migration.
- Tests are offline with synthetic data. German user-facing texts and docs, English code and tests.

## Glossary
- **Tool**: a function offered to Claude over MCP.
- **Own data**: the published local snapshot, the master database on hal (read-only) and the journal read from the Sheet.
- **Fresh load**: the existing ad-hoc facts run for one share, without a model call.
- **Case**: cautious, base or optimistic DCF assumptions.

## Learnings
- `mcp==2.3.0` pulls in `httpx2`, which `authlib==1.9.1` prefers over `httpx`; OIDC code catching `HTTPError` must handle both (`_http_error_types()` in `src/portfolio_dashboard/web/report_access.py`), and offline IdP mocks (`FakeOidcProvider` in `tests/test_report_access.py`) must use `httpx2` when installed.
- `mcp==2.3.0`'s `TransportSecurityMiddleware` uses case-sensitive matching and `startswith` for wildcard ports while logging raw invalid headers; `McpSecurityMiddleware` (`src/portfolio_dashboard/mcp_server/server.py`) validates strictly first and lowercases `Host`/`Origin` before forwarding.
- Keep uninstalled systemd unit templates outside `deploy/systemd/` (e.g. `deploy/depot-mcp.service.template`), because `tests/test_backend_ops.py` treats every file inside `deploy/systemd/` as an active unit and runs `systemd-analyze --user verify` on it.
- MCP numeric figures share `{value, unit, as_of, reason}` via `_figure()` in `src/portfolio_dashboard/mcp_server/depot_tools.py` (exact plain decimal text or `None` with a German `reason`, never floats or formatted web strings); reuse `_resolve_candidates()` for ambiguous name lookups across tools.
- `Transaction` does not normalize `isin` casing on construction; uppercase resolved candidate ISINs when filtering journal rows, and guard `CachedJournalReader` writes with `now >= cached_at` so slower reads cannot roll the 60s cache back.
- Optional Sheet access in `src/portfolio_dashboard/mcp_server/__main__.py` stays lazy (`_build_sheet_journal_reader` + `CachedJournalReader`, max 60s TTL, failures never cached); missing or failing credentials isolate to `list_transactions` without leaking exception details.
- `SqliteAnalysisReportStore._transaction(write=False)` calls `_prepare_database_path` (`mkdir` + `O_CREAT`); read-only MCP callers must guard with `_report_db_missing()` in `src/portfolio_dashboard/mcp_server/analysis_tools.py` so missing archives never create directories or database files on disk.
- `watchlist_view.is_candidate()` compares `isin` and `symbol` case-sensitively, and `depot`/`companies` listings with different venue codes stay separate in `_search_universe()`; normalize held IDs before candidate checks and prefer entries with `company_key is not None` when resolving analysis lookups.
- Wrap provider and saved-report text via `_external_text()` (`{"text": ..., "external_content": True}`) in `src/portfolio_dashboard/mcp_server/analysis_tools.py`, and match `coordinator.listings` by exact `(instrument_id, trading_venue)` (using the venue-less fallback only when `venue is None`).
- Stored and fresh-loaded shares share `build_value_facts()` in `src/portfolio_dashboard/value_facts.py`: FX conversions enforce a 7-day max age (`_MAX_FX_AGE_DAYS = 7`) matching `exploration.data.prices`, missing statement values skip all-NaN columns when flagging `stale` gaps, and hard blocks (`HARD_BLOCKS`) force `can_supplement: false` across all gaps.
- `FreshLoadService` (`src/portfolio_dashboard/mcp_server/value_facts.py`) runs `backend.adhoc_facts.run_facts(..., include_value_facts=True)` on a single thread without `adhoc_llm`, keeping a bounded current-Berlin-day ID set alongside `AdhocStore.jobs()` so 25-hour DST fallback days still enforce the 20/day cap.
- `backend/adhoc_facts.py` wraps every ticker in `_RateLimitProxy`, skips `sleep` once `throttled[0]` is set, and re-checks throttling after `_statements()` so HTTP 429 inside `info`, `history`, datasets or `get_shares_full()` always fails with `yahoo_rate_limited`.
- `calculate_dcf_cases_tool` (`src/portfolio_dashboard/mcp_server/dcf_tools.py`) reuses `dcf.py`, `analysis_session.py` and `analysis_scenarios.py` without storing; `revenue` supplements apply only to the latest complete fiscal year when `base_revenue` is missing (`_latest_annual_end`, `_revenue_gap_if_missing`), and non-revenue supplements must match `gaps` (by period text or short `FY<year>`/ISO label) while never overwriting available own values or lifting `HARD_BLOCKS`.
- `watchlist_correlations()` keys results by original Yahoo symbol casing; MCP callers resolving uppercased symbols (like `read_portfolio_fit` in `src/portfolio_dashboard/mcp_server/dcf_tools.py`) should fall back to case-insensitive key lookup.
- `preview_report`/`save_report` (`src/portfolio_dashboard/mcp_server/report_tools.py`) keep `ReportOrigin.CLAUDE_IMPORT` as the DB enum (no migration), store `"Claude (MCP)"` in `report_identities.original_source` and response `origin_label`/`original_source`, and guard missing archives with `_report_db_missing()` so preview never creates DB files.
- Convert non-finite floats to non-finite `Decimal` in `_convert_json_numbers` so `decode_report_object` rejects unexpected keys before reporting `non_finite_value`, and omit field paths from pre-schema structural/type errors so untrusted key names are never echoed.
- `mcp==2.3.0`'s `FuncMetadata.pre_parse_json` runs `json.loads` on string args unless the parameter annotation is exactly `str`, and both Streamable HTTP paths parse the body into floats before a tool runs. `preview_report` therefore uses `str` with `SkipValidation` and `WithJsonSchema` and reads the original argument from `ctx.request_context.request` via `read_http_report_input()` (`src/portfolio_dashboard/mcp_server/report_tools.py`); text and object input then share `_parse_report_json()` (unique keys, exact decimals, 256 KiB raw limit).
- The German value-analysis skill lives at `skills/value-analysis/SKILL.md` and the self-contained setup/Funnel/Claude/rollback guide at `docs/MCP_SERVER.md` (linked from `docs/PI_BACKEND.md`); `tests/test_mcp_skill_e2e.py` verifies tool names/fields in `SKILL.md` against `tools/list` and runs the full offline ASGI flow.
- `McpSecurityMiddleware` allows `Origin` only for absent values, `https://claude.ai`, `https://claude.com`, `https://<MCP_PUBLIC_HOST>` and `http://` localhost (`127.0.0.1`, `localhost`, `[::1]`, optional port); when `MCP_ENABLED` is not `1`, startup fails with `MCP-Dienst ist deaktiviert`.
