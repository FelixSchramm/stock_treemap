# Save AI stock reports and add assessed shares to the Sheets watchlist

Epic: #536. Integration branch: `agents/analysis-reports`.

## Goal
Keep a concise, dated report for every successful AI stock assessment.
Use the existing Sheets Watchlist as the only membership list before the migration in #477–#482.

## Success criteria
- A consented, validated web assessment saves automatically, even with the tab closed.
- The Claude Value Analyse skill can export v1 JSON. Preview and confirmation save it once.
- Facts alone, rejected output and cancelled imports have no durable effect.
- Each distinct run adds history. Replaying a run cannot create a duplicate report or membership.
- Keep the summary, cited opportunities and risks, metrics with units, sources, origin and cut-off.
- Show three DCF results if available, otherwise a reason. Attach later confirmed calculations to the originating report.
- Open dated history through Watchlist or Berichte and download the selected revision as a private PDF.
- Separate save status from Sheet status. Review conflicts and recover failed writes without another AI call.
- After a removal directly in Sheets, ask the owner on the next visit after a reliable refresh whether to delete linked reports.
- Keep them until explicitly confirmed. Never infer removal from stale data, a failed read, an ambiguous match or a row reorder.
- Save on hal first and mirror the complete dated history and revisions asynchronously to the app's existing private R2 bucket.
- Show local save, R2 replication and Watchlist status independently. Confirmed deletion propagates to both stores.
- Deleting a report leaves other reports and Sheet membership alone.

## Non-goals
- No automatic AI starts, transaction changes, scheduled reanalysis or historical scraping.
- No second watchlist, edits to the live Claude skill, D1, MCP, public hosting or deployment.

## Constraints
- Feature off by default. All devices with existing private app access may read the archive and PDFs.
- Only the authenticated owner may initiate writes, imports, retries, resolution, removal decisions or archival of new analyses.
- Keep per-run consent, current limits, temporary capabilities and 24-hour raw expiry.
- Use private SQLite on hal with transactional pending actions. Use a separate reports/v1/ prefix in the configured R2_BUCKET.
- Keep report contents out of dashboard snapshots, logs and public URLs. Generate PDFs on demand and never sync raw jobs.
- One writer on hal. R2 is a recoverable replica. No public links, browser credentials, live failover or second writer.
- Store only allowlisted derived outputs. No raw filings, prompts, credentials, private DCF forms or job files.
- Keep existing readers read-only. Separate writer with fixed workbook, tabs, headers and field allowlist.
- Preserve formulas, registry and owner-only geprueft. Never infer an ISIN, security form or verified status.
- An unambiguous symbol and venue with consistent currency may enter unverified without ISIN. Hold conflicts for owner review.
- Use synthetic fixtures only. No live access, activation or credential provisioning in this run.
- German UI and operator guides. English agent material. Keep storage and Sheet adapters replaceable.

## Glossary
- **Assessment** means a validated completed AI result, including a negative conclusion.
- **Report** means a dated snapshot of that assessment with separately dated DCF revisions.
- **Membership** means a row on the existing Watchlist tab. It does not certify price eligibility.
- **Pending action** means a durable request to ensure membership, independent from report retrieval.

## Learnings

- `src/portfolio_dashboard/analysis_report.py` holds the pure v1 report contract (`decode_report`, `encode_report`, `bind_report`) with server metadata (`ReportOrigin`, UTC `archived_at`) outside the untrusted envelope; schema and synthetic example live at `docs/schemas/analysis_report_v1.{schema,example}.json` and German contract docs in `docs/ANALYSIS_REPORT.md`.
- `Decimal` magnitude checks in untrusted JSON decoders must use `copy_abs()` rather than `abs()`, because `abs()` rounds to the active `Decimal` context precision.
- `listing.currency` binds only `last_close` (`<CUR>/share`); reporting metrics carry their own ISO 4217 unit, and `scenarios.results` requires all three cases sharing one `<CUR>/share` unit (`value_per_share >= 0`) or an explicit `unavailable` reason.
- `analysis_output.py` uses `SCHEMA_VERSION = 2` (required `opportunities` with risk citation rules) while keeping legacy v1 readable; `skills/stock-analysis/SKILL.md` is Skill v3 / output schema v2, and `backend/adhoc_llm.py` enforces v2 on new runs and stores `facts_id` and UTC `completed_at`.
- `src/portfolio_dashboard/analysis_report_capture.py` (web-free; re-exported from `web/views/adhoc.py`) provides `assessment_report` / `AssessmentReport`, `archive_assessment`, `recover_unarchived_assessments`, `load_report_store` and `attach_web_scenarios`; `POST /api/adhoc/requests/{id}/scenarios` binds derived DCF revisions to the exact report only with owner session, matching `owner_ref` and original capability.
- `ReportMetric.__post_init__` does not run metric-domain checks (`_validate_metric_contract` runs in `AnalysisReport.__post_init__`); callers degrading invalid provider metrics must call `_validate_metric_contract` before registering sources.
- `src/portfolio_dashboard/analysis_report_store.py` (`AnalysisReportRepository`, `SqliteAnalysisReportStore`, app ID `0x41525054`, `analysis_reports.sqlite3`, docs in `docs/ANALYSIS_REPORT_STORE.md`) separates content-free queues/keys (`report_keys`, `watchlist_intents`, `replica_ops`, `removal_decisions`) from immutable payloads, identity links and DCF revisions, using rollback journal (`DELETE`) with `PRAGMA secure_delete = ON` (`0700` dir, `0600` files, no symlinks, `/tmp` root rejected).
- Unscoped `_claim_queue_row` loops past lease-exhausted rows (marking them `failed` with `lease_exhausted`) so later due items in `watchlist_intents` or `replica_ops` are not starved.
- `src/portfolio_dashboard/web/report_access.py` (docs in `docs/ANALYSIS_REPORT_ACCESS.md`) provides opt-in `ReportBoundaryGuard`, `private_reader`, `require_owner`, Authlib OIDC (PKCE S256, asymmetric algs only, lazy import so `web.server` stays free of `authlib`/`httpx`) and bounded server-side sessions behind `REPORTS_ENABLED=1` and `REPORTS_WRITER_ENABLED=1`; demo mode forces `report_access=None`.
- `src/portfolio_dashboard/owner_claims.py` holds pure stdlib `owner_is_authorized` (shared by Streamlit `auth.py` and FastAPI) and domain-separated `compute_owner_ref`; `AdhocStore` writes server-side `archival/<job>.json` (`0600`) before `requests/<job>.json` with `OSError` rollback and 24h cleanup, and `AdhocRequestClient.submit` keeps archived and temporary pending jobs separate.
- Authlib's `load_server_metadata` sets `_loaded_at` before caller validation, so `_validate_metadata` failures must clear `client.server_metadata` to prevent transient bad discovery payloads from poisoning the cache; `ReportSessionStore.create_session` clamps far-future finite `exp` to `SESSION_MAX_AGE` and rejects non-finite or non-positive values.
- `AdhocStore` stores content-free `archive_status/<job>.json` (`saved`/`unsaved`/`deleted`, 24h cleanup with the job); `archive_assessment` serializes under `adhoc/archive.lock` (separate from `llm.lock`), and `backend adhoc` runs recovery once before `run_facts` (passing `recover=False` to `run_assessments`) and normalizes `DEPOT_INPUTS_DIR` with `.expanduser().resolve()` for `forbidden_roots`.
- `SqliteAnalysisReportStore.get_report_by_key(origin, run_id)` reuses the existing `UNIQUE (origin, run_id)` index on `report_keys` with no schema change (`PRAGMA user_version` stays `1`).
- `src/portfolio_dashboard/web/report_import.py` (docs in `docs/ANALYSIS_REPORT_IMPORT.md`) installs `POST /api/reports/import/preview` and `/confirm` inside `create_app`'s `active_report_access` block with a 256 KiB streaming cap (covering the wrapped `/confirm` JSON), bounded content-free `ImportPreviewStore` (10 min TTL, `MAX_PREVIEWS = 64`), and HTML/JS JSON wire escaping (`\u003c`, `\u003e`, `\u0026`, `\u2028`, `\u2029`).
- `decode_report_object` in `analysis_report.py` validates an already-parsed object from strict JSON hooks (`_unique_object_pairs`, `_reject_constant`, `_parse_decimal`); import validation errors suppress `field` for both `duplicate_key` and `unexpected_field` so attacker-supplied key names are never echoed.
- `src/portfolio_dashboard/watchlist_identity.py` (`docs/WATCHLIST_IDENTITY.md`) implements the pure decision table (`resolve_watchlist_candidate`, `ResolutionAction`, `WatchlistLayout`) reusing `InstrumentRecord`, `WatchlistItem`, `EXCHANGES`, `DEPOT_VENUES` and `sheet_tables.verified_listings`; `provisional_match` is structurally separated from `verified_instrument_id`, and `InstrumentProposal` enforces `verified_on=None`.
- Incomplete `geprueft` rows dropped by `sheet_tables.verified_listings()` (missing `equity_form` or blank `share_class`) must still hold as `needs_review` via `existing.verified_on is not None` and normalized `share_class`; filter blank `share_class` rows before calling `verified_listings()` to avoid `ValueError` (#608).
- Similar-name checks in `_core_name_tokens()` use `[^\W_]+` (not `[a-z0-9]+`) so German umlauts and accented letters do not split and collide.
- `src/portfolio_dashboard/watchlist_writer.py` (`docs/WATCHLIST_WRITER.md`) provides the opt-in server-side `WatchlistMembershipWriter` protocol, `SheetsWatchlistMembershipWriter` and offline `FakeSheetsSession`/`FakeWatchlistMembershipWriter`, gated by `REPORTS_ENABLED=1`, `REPORTS_WRITER_ENABLED=1`, `WATCHLIST_WRITER_ENABLED=1` and separate reader/writer credential files (checked by resolved path and `os.path.samefile`).
- ISIN-less tuple-to-intent reconciliation links live in a separate private SQLite file (`watchlist_tuple_intents.sqlite3`, `0700` dir, `0600` file, `DELETE` journal, `secure_delete=ON`, app ID `0x574C5441`) with no schema migration on `analysis_reports.sqlite3`.
- `parse_watchlist_rows()` keeps incomplete/unreadable-type rows as `WatchlistRowStatus.FALLBACK` with `mapping=None`; writer guards must inspect raw `FALLBACK` symbol cells as well as dropped rows to avoid duplicate writes.
- `analysis_report_store.py` schema v2 (`SCHEMA_VERSION = 2`) adds `watchlist_sync_states` (content-free, SHA-256 `identity_digest` only), `watchlist_confirmed_memberships`, `watchlist_removal_questions`/`_reports` (partial unique index for one `pending` question per `identity_key`) and replaces `trg_watchlist_intents_transition` transactionally to allow `failed -> pending` for explicit owner retry.
- `src/portfolio_dashboard/watchlist_sync.py` (`docs/WATCHLIST_SYNC.md`) drains `watchlist_intents` under `watchlist_sync.lock` (separate from `llm.lock`/`archive.lock`/depot lock), exposed via `backend watchlist-sync [--status|--retry|--cancel|--limit]` and one bounded hook in `backend adhoc`; `backend/daily.py` calls `_observe_watchlist_safely` after `depot-watchlist`.
- `watchlist_sync.py` pauses disallowed `PROPOSE_INSTRUMENT_AND_WATCHLIST` before `mark_intent_dispatched` and clears `dispatched_at` on pre-POST `REFUSED`/`CONFLICT` with empty `written_ranges` so intents stay cancellable and retryable; `load_watchlist_sync_runtime` skips `build_writer_session` when `expected_owner_ref` or `spreadsheet_id` is missing/invalid.
- `src/portfolio_dashboard/backend/report_r2.py` (`docs/REPORT_R2_REPLICA.md`) reuses `backend/r2.py`'s `_load_r2_client_and_bucket` to mirror versioned envelopes and content-free deletion markers strictly under `reports/v1/<32-hex>.json` under `report_r2.lock`, with read-back verification, bounded backoff (including `incomplete_read`), and read-only `read_all_envelopes()` / `rehearse_restore()`.
- `analysis_report_store.py` schema v3 (`SCHEMA_VERSION = 3`) adds `replica_tombstones` with monotone trigger `trg_replica_tombstones_monotone` and changes `list_history()` to `LEFT JOIN watchlist_intents` (nullable `watchlist_status` and `replica_status`) so offline-restored reports need no membership actions.
- `is_empty_for_restore()` checks all v1/v2/v3 tables including `watchlist_confirmed_memberships` and `watchlist_removal_questions`, and `rehearse_restore()` rejects duplicate `(origin, run_id)` keys before calling atomic single-transaction `restore_snapshot_batch()`.
- `src/portfolio_dashboard/web/report_routes.py` (`docs/ANALYSIS_REPORT_ROUTES.md`) installs protected history/detail (`private_reader`), owner-only removal decisions (`GET /api/reports/removal-decisions`, `POST /api/reports/removal-decisions/{question_id}`) and single-report mutations (`delete`, `retry`, `resolve`) inside `create_app`, with demo mode disabling all report routes and `report_membership_checker`/`report_instrument_provider` injected read-only.
- `analysis_report_store.py` schema v4 (`SCHEMA_VERSION = 4`) adds `watchlist_removal_deferrals` (included in `is_empty_for_restore()` and cleared on resolve/invalidation), allows `retryable -> pending` in `trg_watchlist_intents_transition`, and provides atomic `delete_report_if_version`, `associate_verified_instrument` (blocks overwriting an existing different `verified_instrument_id`) and `record_removal_decision_checked`.
- `cancel_intent` and `request_intent_retry` accept optional `expected_generation`/`expected_status` checked inside the write transaction; transient `OSError` from `membership_checker` maps to `unavailable` (`409` on delete, readable decision GET) and `OSError` from `instrument_provider` keeps report detail readable (`200`) while returning `503` catalog-unavailable on `associate_instrument`.
- `src/portfolio_dashboard/report_pdf.py` renders in-memory A4 PDFs using ReportLab `canvas.Canvas` with explicit width wrapping and allowlisted local TTF fonts (DejaVu Sans, Liberation Sans, bundled Vera — all covering German umlauts, `ß` and `€`), avoiding `Paragraph`/XML parsing, links, remote fetches, temp files and report text in PDF metadata or error logs.
- `GET /api/reports/{report_id}/pdf` reuses `_build_report_detail_payload` (with `instrument_provider=None`) under `private_reader`, enforces mutually exclusive `?revision=<N>` / `?revision_id=<32-hex>` via `_select_pdf_revision` with no fallback to latest (`404` for unknown/deleted/foreign/non-hex IDs, `422` for invalid/ambiguous params), and returns `attachment; filename="bericht-<12-hex>-(basis|rev<N>).pdf"` with `_SECURITY_HEADERS`; `pypdf` is the dev dependency for offline PDF verification.
- Web report modules live in `src/portfolio_dashboard/web/static/js/{report-session,report-status,report-import,report-detail}.js` with non-tab routes `#/import` and `#/berichte/<id>` (keeping 8 `TABS`); `api.js` enforces `no-store` without ETag caching on `/api/reports*` and `/api/adhoc/*`, and `report-import.js`/`adhoc.js` use `clearEpoch` guards so in-flight responses cannot restore private state after sign-out.
- `watchlistStatusView` in `report-status.js` must evaluate active/cancelled statuses (`pending`, `claimed`, `retryable`, `cancelled`) before `last_outcome` because `request_intent_retry()` keeps the prior `last_outcome`, and compact import replay `done` responses omit `last_outcome` and `membership_state`.
- `tests/test_handbook.py::test_no_web_page_explains_in_a_title_attribute_or_an_old_hint_line` forbids `title:` object keys (other than `title: heading`) across `web/static/js/*.js`; use `name` or another property name for internal label fields.
- `#/berichte` archive and removal prompts live in `src/portfolio_dashboard/web/static/js/{report-archive,report-removal}.js`; `/api/watchlist` exposes only non-ISIN `listing` (`symbol`, `venue`, `currency`) so `watchlist.js` links conservatively without leaking ISINs, and deletions call `invalidateWatchlistReports()` with `archiveBar.isConnected` guards.
- Tables inside `.report-detail` inherit `overflow-wrap: anywhere` and need `.report-detail .table-scroll { overflow-wrap: normal; }` plus `tr > :first-child { min-width: 9em; }` (matching `#sheet-body`/`.adhoc`); desktop `.report-archive-controls.filters` requires `.filters` specificity to override the later media-query rule.
- On this host, `~/.cache/ms-playwright/chromium_headless_shell-1255/chrome-headless-shell-linux-arm64/chrome-headless-shell` runs cleanly for local visual verification when invoked with `LD_LIBRARY_PATH=~/.local/lib/chromium-deps/root/usr/lib/aarch64-linux-gnu` (serving `/static/tokens.css` from `create_app`).
- `tests/test_analysis_reports_rehearsal.py` holds the offline end-to-end release rehearsal across web, ad-hoc CLI, SQLite, Sheets, R2 and `pypdf` PDFs; `AdhocStore` keeps its five job folders (`requests`, `status`, `results`, `archival`, `archive_status`) under `store.root` (`<inputs_dir>/adhoc/`), not `<inputs_dir>`.
- `tests/test_analysis_reports_docs.py` checks relative links, env var names, the synthetic v1 example and `sources[].kind` enum coverage across `docs/{ADHOC_ANALYSIS,PRIVATE_WATCHLIST,DATA_SOURCE}.md` and ADR 0012/0014 addenda; offline `sqlite3 .backup` instructions must use `umask 077` to produce `0600` copies.
