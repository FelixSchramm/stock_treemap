# Reliable depot data and recoverable updates

Tracking issue #465 on `agents/depot-reliability`.

## Goal
The owner can tell how old the underlying data is, retry a DCF save after an interruption,
restore both stores in a rehearsal and identify delays in the backend.

## Success criteria
- A company refresh cannot make a five-day-old Depot appear current. Both clients
  use the same source timestamps and keep existing live/core consistency checks.
- Repeating a committed request after a crash produces one scenario revision and
  a recoverable valuation job. A genuinely stale edit still conflicts.
- An offline rehearsal restores the master and private DCF history together.
- Operators can measure runtime, failures and queue delay without reading private data.
- Snapshot, valuation and treemap helpers have narrower responsibilities.
  Public imports, financial results and existing snapshots keep working.

## Hosting direction and constraints
- Plan for a privately hosted web app reading from Cloudflare R2 or D1 later.
  Keep data age and request semantics independent of transport. Pass metadata
  through the shared contract. Never infer freshness from local file times.
- R2 remains the current publication path. Preserve the existing publication order
  and local mirror. Exercise local and fake R2 paths with synthetic data.
- Keep owner checks before real access. A future online web app needs server-side
  authorization before any private read or write. The Tailnet boundary applies today.
- No real data, identifiers, private payloads, secrets or provider responses in
  tests, logs, PRs or handovers. Use isolated temporary paths and blocked IP sockets.
- Keep German user-facing text and operating guides. Follow AGENTS.md and CODING_RULES.md.

## Non-goals
- No independent local publication (P1.1), changes to access, real restore,
  deployment, cloud provisioning, D1 migration or final hosting decision.
- No financial rule changes, new monitoring service or general framework rewrite.

## Glossary
- **Data time** records the source observation or last successful area update.
- **Publication time** identifies the generation. A different area can trigger it.
- **Replay** means the same request ID and identical validated intent.

## Learnings

- `manifest.json` carries optional `source_times` for `depot`, `watchlist`, `markets`, `fundamentals` and `analysis` plus per-company `files["analysis/<key>"]["source_time"]` (`SourceTime` in `snapshot_source.py`), exposed via `SnapshotCoordinator.source_times`, `source_time(area)` and `analysis_source_time(key)` without fetching analysis objects or bumping `SNAPSHOT_SCHEMA`.
- `backend/export.py` reads `depot`/`watchlist` write times from `snapshots.written_at` joined on `results.as_of` (never from leftover snapshot rows), `markets` from `MarketBundle.fetched_at`, `fundamentals` from `last_checked_at`/`retrieved_at` (never `last_attempt_at`, `snapshots.written_at`, or private valuation IDs), and `analysis` from `datasets.fetched_at`; `demo_snapshot/manifest.json` intentionally omits `source_times` to keep old-manifest compatibility tested.
- `_parse_source_time` in `snapshot_source.py` zeroes `known_count` when `oldest_at`/`newest_at` are invalid, date-only, naive, partial, or inverted before reconciling `total_count` so bad counts cannot inflate coverage.
- `backend/verify.py` (`verify_directory`, `verify_r2`) validates `source_times.depot` against the 30h wall-clock `MAX_AGE` (legacy manifests without `source_times` set `depot_fallback=True`), while `build_banner` and `/api/status` keep the trading-day rule and separate `generated_at`, `daily_at` (Depot source time), and `live_at`.
- Manifests that include `source_times` treat a missing or invalid `source_times.depot` UTC timestamp as unknown Depot age (`stale=True` in UI/API, error in `verify.py`); missing optional areas do not fail Depot, and a newer live overlay preserves `live_at` without clearing a stale Depot baseline.
- Both clients show per-area German data-age lines (`Datenalter je Bereich`): `web/static/index.html` uses the single allowed `<details id="status-areas">` (tracked by `tests/test_handbook.py` and `docs/HANDBOOK.md`), updated by `status.js` via `area_lines` only when the signature changes.
- Private store `SCHEMA_VERSION = 4` (`private_store.py`) adds `scenario_request_receipts` (`request_id`, opaque `identity_key` via `fundamentals_cache.store_key`, `base_revision`, `intent_sha256` of `encode_document(document)`, FK to `scenario_versions (instrument_id, revision)`), and `_schema()` runs `PRAGMA foreign_key_check` on every open.
- `ScenarioRepository.submit(request_id, identity, document, *, base_revision=...)` commits revision and receipt in one `BEGIN IMMEDIATE` transaction via shared `_append_revision()`; exact replay returns the originally committed revision even after later edits, mismatched reuse raises `ScenarioConflict` without reading `scenario_versions`, and tampered committed rows fail replay with `PrivateStorageError("data")`.
- `ScenarioRepository.verify_receipt()` checks an existing `scenario_request_receipts` row (returning the committed document, `None` when absent, or raising `ScenarioConflict`/`PrivateStorageError`) without appending a revision.
- `backend/requests.py` passes `run_poll`'s `ExitStack` into `_scan_assumptions` so assumption entries stay removable until `_finish` acknowledges final status; settled `valuation` rows retry `_finish` only when `verify_receipt()` matches and `run_id` is set, and `_scan` recovers queued `valuation` rows (`run_id IS NULL AND finished_at IS NULL`) even without input files.
- `_protected_receipt()` treats any existing `request_queue` row (queued or settled) as protected so conflicting or malformed submissions sharing an ID or assumptions-only fallback path are quarantined under deterministic non-colliding UUID5 IDs and cannot overwrite or strand the owned job.
- `Publisher.backup` (`backend/r2.py`) writes `master-<YYYY-MM-DD>.sqlite.gz` (14-day local `0600` retention) with `results` and `live_quotes` emptied by design and without `private.sqlite3`; full recovery requires a separate SQLite-safe backup before calling `PrivateDatabase.for_backend` (which otherwise silently creates an empty store).
- `scripts/import_scenarios.py` copies only `scenario_versions` and omits `scenario_request_receipts`; offline restore-drill tests live in `tests/test_backend_verify.py` and the German checklist lives in `docs/PI_BACKEND.md` (cross-linked from `docs/PRIVATE_SCENARIOS.md`), noting `request_queue` prunes after 7 days and plain `valuation` refreshes create no receipt.
- Master schema v6 (`backend/store.py`) adds nullable `request_queue.requested_at` (snapshot schema remains 5); `backend/metrics.py` reads the master DB `mode=ro` without a lock, filters `[since, until)` in UTC Python (never SQLite string comparisons), keeps pre-v6 databases readable via `PRAGMA table_info`, and emits only bounded `backend_metric` INFO tokens (`other` fallback; `total_wait=missing|invalid`, `post_admission_wait=invalid`, `duration_s=invalid`).
- Recovered `valuation` rows in `backend/requests.py` keep raw `requested_at` on `_Request.metric_requested_at` (sentinel `_SAME_REQUESTED_AT` for parsed inbox requests) so missing vs invalid submission timestamps match `summarize_metrics`; `live_skipped` logs lock skips separately from `runs`.
- Live-quote overlays (`_overlay_depot`, `_overlay_watchlist`, `_overlay_markets`), `is_live_overlay_active`, `LiveOverlayResult`, and `apply_live_overlays` live in pure `src/portfolio_dashboard/snapshot_overlay.py`; `snapshot_source.py` keeps the re-exports and remains the `SnapshotSource`/`SnapshotCoordinator` entry point.
- `snapshot_overlay.py` itself does no file, network, provider, or UI I/O; its transitive import of `portfolio_dashboard.backend.markets` pulls stdlib `sqlite3`/`threading`/`pathlib` (pre-existing).
- `apply_live_overlays` identifies applied areas by object identity (`after is not before`) and flags `retry_needed` for any expected area with a non-`None` daily bundle that was not applied so `SnapshotCoordinator` retries after `MANIFEST_TTL_SECONDS` (60 s).
- Shared valuation row types (`Status`, `ScenarioView`, `OverviewRow`, `comparison_reason_text`, `format_amount`) live in cycle-free `src/portfolio_dashboard/valuation_rows.py`, and the 2x2 matrix (`MarginStatus`, `TrendBand`, `ValuationTrendMatrix`, `build_valuation_trend_matrix`, `filter_matrix`, text helpers) lives in pure `src/portfolio_dashboard/valuation_matrix.py` (no Streamlit, web, backend, `fundamentals_loader`, `snapshot_source`, `valuation_overview`, network, SQLite, or provider imports); `valuation_overview.py` keeps `# noqa: F401` compatibility re-exports.
- `backend/codec.py` serializes dataclasses by bare `__name__` (`$type`) and enums by `.name` with no module path, so moving `OverviewRow` or matrix types keeps existing snapshots decodable; code-link anchors in `src/portfolio_dashboard/handbook.md` must point to the defining module (`test_handbook.py`).
- `InputError`, DCF numeric parsing (`parse_number`, `parse_percent`, `parse_money`), input round-trip helpers (`to_input`, `money_input`, `money_input_rounded`, `percent_input`), and their shared constants (`UNIT`, `MAX_INPUT`, `MAX_FRACTION_DIGITS`, `NUMBER_HELP`, `_NUMBER`) live in stdlib-only `src/portfolio_dashboard/valuation_inputs.py` (`re`, `decimal` only); `valuation_detail.py` keeps `# noqa: F401` compatibility re-exports.
- Treemap color scale, mixing and WCAG contrast helpers (`color_scale`, `color_for`, `_relative_luminance`, `contrast_ratio`) and their shared constants (`COLOR_CAP_PERCENT`, `MIN_SCALE_PERCENT`, `NEGATIVE_COLOR`, `NEUTRAL_COLOR`, `POSITIVE_COLOR`, `MISSING_COLOR`) live in stdlib-only `src/portfolio_dashboard/treemap_colors.py` (`collections.abc`, `decimal` only); `treemap.py` keeps `# noqa: F401` compatibility re-exports and `handbook.md` links directly to `treemap_colors.py`.
