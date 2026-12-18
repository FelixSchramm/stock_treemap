# Pi backend: precompute everything, publish to R2, app reads only R2

Epic: #191. Integration branch: `agents/pi-backend`. Builds on the tabs of #179.

## Goal
Today the Streamlit app fetches from the Sheet and Yahoo and computes everything while
the owner waits. A backend on the owner's Raspberry Pi takes over: it runs once a day,
every 15 minutes for live quotes during trading hours and on request, keeps a SQLite
master database, and publishes all results to one private Cloudflare R2 bucket. The app
only reads R2 (or a local snapshot directory, or the bundled demo snapshot).

## Success criteria
- `python -m portfolio_dashboard.backend daily` fills the master DB and publishes
  `data/manifest.json`, `data/core-<sha12>.sqlite.gz` and `data/analysis/<key>-<sha12>.sqlite.gz`;
  `backend verify` passes on the published snapshot.
- The app renders every tab with network access limited to R2; it never imports
  `yfinance`, the Sheets adapters or calculation modules at runtime.
- The refresh button and the DCF editor work through `inputs/`; the Pi picks a request
  up within two minutes and reports its state in `data/status/<id>.json`.
- A failed fetch keeps the last good value with its age; daily states are never deleted.

## Non-goals
- A new frontend, LLM analysis, ad-hoc tickers, moving Depot/Watchlist out of the Sheet.
- Hosting the app on the Pi or exposing the Pi to the internet; client-side encryption.

## Constraints
- Allowed in the app (and in the API server of the web app #208): download,
  decompress, select a stored variant, slice stored theme data to the window (`slice_window`), align stored comparison data of the
  chosen companies on common trading days and rebase to 100 (`render_comparison`),
  format and plot. Only exception: unsaved DCF drafts in the editor are computed with
  `dcf`/`valuation_detail`. Not allowed: provider calls, Sheet reads, any other use of
  `technicals`, `dcf`, `calculations`, `price_periods`, valuation or FX logic.
- Themes are stored as `ThemeData` (data plus library-neutral drawing hints: panel
  kinds, series, overlays, colours as CI token names); `render_theme` draws them with
  Plotly and branches only on kinds. `THEME_CONTROLS` says which controls a theme
  depends on. The web app of #208 draws the same `ThemeData` with SVG.
- Object names below `data/` carry the content hash; the manifest is written last.
  Every change of the exported format raises `SNAPSHOT_SCHEMA`; the app accepts N and N−1.
- One `flock` lock for all backend commands: `daily` waits up to 10 minutes,
  `live` and `poll` skip when it is held.
- Exact values (`Decimal`) are stored as TEXT and round-trip unchanged.
- One bucket, prefixes `data/` (Pi writes), `inputs/` (app writes), `backup/` (Pi).
  The Pi treats everything below `inputs/` as untrusted input and validates it.
- The public repository never contains real holdings, sheet IDs, R2 or Telegram
  credentials; tests use synthetic data, fake R2 and no network (`pytest-socket`).
- New runtime dependency allowed: `boto3` (R2 via its S3 API). Nothing else.
- systemd units and scripts are delivered as files; agents never install them.
- The relay halts when the net test count drops: an issue that deletes tests adds as
  many. UI texts and `docs/*.md` German; code, tests, commits and PRs English.

## Glossary
- **Master DB**: the SQLite file on the Pi (`DEPOT_DB_PATH`), the only full state.
- **Snapshot**: the published files below `data/`, described by `data/manifest.json`.
- **Core file**: `data/core-<sha12>.sqlite.gz`, everything except per-company analysis data.
- **Analysis file**: `data/analysis/<key>-<sha12>.sqlite.gz`, one per company; `<key>` is the
  verified Yahoo symbol with characters outside `[A-Za-z0-9._-]` replaced by `_`.
- **Live files**: `data/live/<area>-<sha12>.json.gz` (depot, watchlist, markets) with
  their own `data/live/manifest.json`.
- **Theme data**: `ThemeData`, the stored result of one theme (see Constraints).
- **Comparison data**: per company and variant the stored series and rows that themes
  5, 6, 7, 8 and 13 are built from (`ComparisonData`).
- **Request**: a JSON file below `inputs/requests/` asking for a run: `full` (Depot,
  Watchlist, Märkte, Innerer Wert; no analysis data), `company` (one company's analysis
  data), `valuation` (after new assumptions).
- **Run**: one backend job (`daily`, `live`, `request`) with a row in the `runs` table.
