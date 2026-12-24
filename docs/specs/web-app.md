# Web-App: mobile Depot frontend on the Pi, read from the snapshot

Epic: #208. Integration branch: `agents/web-app`. Builds on #179 and #191 (ADR 0013, 0014).

## Goal
A fast web app for phone (home-screen PWA "Depot") and desktop that reaches parity with
the Streamlit UI: Start, Depot, Watchlist, Märkte, Technik, Fundamental, Sentiment,
Innerer Wert, Handbuch, refresh button and DCF editor. It runs on the owner's Pi, reads
only the snapshot and files requests; Streamlit keeps running in parallel.

## Success criteria
- `python -m portfolio_dashboard.web` serves the app on port 8505 from `DEPOT_SNAPSHOT_DIR`
  (or the demo snapshot) and every tab renders on 390 px and 1280 px, dark and light.
- The parity checklist in `docs/WEB_APP.md` is ticked for every tab against Streamlit.
- A new deploy reloads an open app within a minute (`/api/version`).

## Non-goals
- Offline mode or service worker, public hosting, login, ad-hoc tickers, LLM analysis.
- Retiring Streamlit; any change to the snapshot format or the backend jobs.

## Constraints
- Server: FastAPI in `src/portfolio_dashboard/web/`; new dependencies only `fastapi` and
  `uvicorn`. It reads the snapshot through `snapshot_source.py` (#203) and `codec` (#192),
  never the master DB, Yahoo or the Sheet.
- Division of work: the server builds view models with the existing Python formatters and
  may do what ADR 0014 allows the Streamlit app (select variants, `slice_window`,
  `render_comparison`) plus the DCF draft preview. The browser fetches, lays out and draws.
- Every value the browser shows comes as `{"display": "+1,23 %", "value": 1.23,
  "tone": "up"|"down"|"neutral"|"na"}`; `display` uses the formatter Streamlit uses
  (`treemap.format_eur`, `format_percent`, …), so both apps show identical text.
  "n. v." always carries a German reason.
- Browser code in `src/portfolio_dashboard/web/static/`: ES modules, no build step, no
  external library, no web font, no `innerHTML` (`el()` builder only). Charts with the own
  SVG kit; themes drawn from `ThemeData` by one renderer that branches only on panel and
  overlay kinds, never on theme numbers.
- Design: tokens from `ci.json` (dark first), patterns of swiss-jobs-monitor
  `dashboard/web_v3` (tab bar, sidebar from 1024 px, detail sheet, theme toggle).
- Write endpoints (`POST`) only from `100.64.0.0/10` or `127.0.0.1`; any request with
  `Forwarded`, `X-Forwarded-For` or `X-Real-IP` gets 403. Writes go to `DEPOT_INPUTS_DIR`.
- JS tests run through pytest with `node` or `bun`; without both they skip with the
  reason "not found on PATH". Synthetic data only; no network in tests.
- UI texts and `docs/*.md` German; code, tests, commits and PRs English. The relay halts
  when the net test count drops.

## Glossary
- **View model**: JSON an API endpoint returns for one view, built in `web/views/`.
- **Value cell**: `{display, value, tone}` as above.
- **Sheet**: the detail panel that slides up on phones and sits right on desktop.
- **Kit**: the SVG chart functions in `static/kit/` (treemap, line, candle, bar, heatmap,
  waterfall, hbar, sparkline).
- **Theme renderer**: `static/theme.js`, draws one `ThemeData` with the kit.
