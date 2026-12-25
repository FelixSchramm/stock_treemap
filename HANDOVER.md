---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/market-sentiment
issues: [343, 344, 345, 346, 347]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- **#343** (PR #370, merged): domain model `market_sentiment.py`, ADR 0016, `docs/MARKET_SENTIMENT.md`.
- **#344** (PR #371, merged): parsers for FRED CSV and the manual JSON file in `market_sentiment_parsers.py`.
- **#345** (PR #372, merged): fetch and retention in `backend/market_sentiment_fetch.py`, `MarketBundle.sentiment`, snapshot schema 3 and demo data.
- **#346** (PR #373, merged as `f0f90f9`): `market_sentiment` in `GET /api/markets` and the Marktstimmung cards in the web app.
- **#347** (PR #374, merged as `8728db9`): offline end-to-end tests, German docs and operator checklist. All five issues of the epic are merged into `agents/market-sentiment`.

## In progress

- Nothing.

## Next step

- Owner: merge `agents/market-sentiment` into `main` when wanted. The snapshot schema changes to 3, so follow the reader-first order in `docs/PI_BACKEND.md` ("Snapshot-Export"): the Pi timer deploys `origin/main` at 23:15, so the Streamlit app must be updated and checked before that run.

## Open questions

- ADR 0016 is "Vorgeschlagen" until the owner accepts it.
- Owner: before `DEPOT_FRED_SERIES` is set on the Pi, check the terms of use of each FRED series. The feeds stay off until then; the download was only tested with synthetic responses.
- Owner: the STOXX page linked for VDAX-NEW is titled "VDAX EUR". Keep the label "VDAX-NEW"? Assumption until answered: yes, as in the issues.
- The rollback steps in the operator checklist were checked against the script and units, not executed on the Pi.
- Follow-up #375 (no relay label): loading the env file with `source` drops unquoted values with spaces.

## Known pitfalls

- Never force-push `agents/market-sentiment`.
- CI does not run for PRs against `agents/market-sentiment` (`ci.yml` lists other branches); the local lint and test run is the only gate.
- The full test suite takes about 18 minutes on the Pi in one process, or about 10 minutes as three parallel pytest processes over separate file groups (own `--basetemp` each, `-p no:cacheprovider`). Run it with a long timeout. `/tmp` is a 4 GB RAM disk and one full run leaves about 2 GB there: delete the `--basetemp` directories after each run, or tests fail with "disk is full".
- When splitting the test suite, check that no file group is empty: pytest without file arguments runs the whole suite.
- The Pi is often busy: always pass `default_timeout=30` to `AppTest` (the library default of 3 seconds fails under load).
- Issue PRs target `agents/market-sentiment`, not the default branch; the reviewer closes issues manually after merging.
- Layout checks in a browser: the Playwright headless shell under `~/.cache/ms-playwright/` starts only with `LD_LIBRARY_PATH=$HOME/.local/lib/chromium-deps/root/usr/lib/aarch64-linux-gnu`. Choose the theme with `?theme=light` or `?theme=dark`; the app ignores the colour scheme of the browser.
