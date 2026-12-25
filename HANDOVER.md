---
next_role: WORKER
current_issue: 346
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

## In progress

- Nothing. #346 has not been started.

## Next step

- Start **#346** as `WORKER`: `market_sentiment` section in `GET /api/markets` and the Marktstimmung cards under Märkte. Read `## Learnings` in `docs/specs/market-sentiment.md` first. Baseline: 3935 tests (3934 passed, 1 skipped).

## Open questions / decisions taken

- The full test suite takes about 18 minutes on the Pi in one process, or about 8 minutes as separate pytest processes per file group, three at a time (own `--basetemp` each, `-p no:cacheprovider`). Run it in the background with a long timeout.
- ADR 0016 is "Vorgeschlagen" until the owner accepts it.
- Owner: before `DEPOT_FRED_SERIES` is set on the Pi, check the terms of use of each FRED series. The feeds stay off until then; the download was only tested with synthetic responses.
- Owner: the STOXX page linked for VDAX-NEW is titled "VDAX EUR". Keep the label "VDAX-NEW"? Assumption until answered: yes, as in the issues.
- CI does not run for PRs against `agents/market-sentiment` (`ci.yml` lists other branches); the local lint and test run is the only gate.

## Known pitfalls

- Never force-push `agents/market-sentiment`.
- The Pi is often busy: always pass `default_timeout=30` to `AppTest` (the library default of 3 seconds fails under load).
- Issue PRs target `agents/market-sentiment`, not the default branch; the reviewer closes issues manually after merging.
