---
next_role: DONE
current_issue: null
current_pr: null
integration_branch: agents/data-integrity
issues: [524, 525, 526, 527, 528, 529, 530, 531, 532]
---

# HANDOVER

Living handover document for the autonomous multi-CLI relay (configurable CLI cascade per role).
Updated after every completed Worker and Reviewer session. Keep it short: settled decisions go to `docs/decisions.md`.

## Done

- Issue **#524** (PR **#534**, merge `4fe53bf`): Kurszieländerungen (topic 16) label `USD` only for US venues (`US_VENUE_HOURS`) quoted in `USD`; otherwise `Währung unbestätigt` with an explicit note.
- Issue **#525** (PR **#535**, merge `dcaf1c9`): verified annual FCF (`_verified_fcf`, `_add_if_present`) in topics 14/22/23/24, preserved topic 23 FCF-only years and omitted empty FCF series in topics 14/24, and shared `BLOCKED_INDUSTRIES` reverse DCF gate in topic 27.
- Issue **#526** (PR **#564**, merge `ecf7a65`): `live` waits up to 120 seconds (`_LOCK_WAIT_SECONDS`) for the backend lock and logs one warning when skipping (exit code 0, no run record).
- Issue **#527** (PR **#565**, merge `5f8f549`): `_live_quote` checks `observed > quote.valuation.provenance.retrieved_at` instead of run start; `market_overview.load_quotes`, `IndexMarketData`, and `backend/markets.refresh_markets` accept an injectable `clock` (default UTC now) forwarded from `backend/daily.run_steps`.
- Issue **#528** (PR **#566**, merge `aab20a6`): 24-hour markets (`ASSETS`) use Yahoo's `regularMarketPreviousClose` from the checked v7 quote row in both `markets` and `live` runs without falling back to the previous daily bar; docs and tests updated.
- Issue **#529** (PR **#567**, merge `4811e95`): keep completed closes dropped from later Depot and Watchlist histories via `backend/live_data.complete_history`, per-listing merge/14-day pruning in `save_daily_closes`, optional `provider_wrapper` on local coordinators, and one count-only warning in `backend/daily.py`.
- Issue **#530** (PR **#568**, merge `c3729f5`): use stored closes (`live/closes`) for market groups with calendars (excluding `ASSETS` and `DAILY_BAR_INDICES`) and index members via key-based `complete_listing_history` and `save_listing_closes`, plus overlapping-member guard in `backend/markets.py` (`2ce2a84`).
- Issue **#531** (PR **#569**, merge `c79fd87`): load missing performance price series (`missing_only=True`) and run `depot-risk` after `depot-performance` in `full` requests; docs updated.
- Issue **#532** (PR **#570**, merge `3f11017`): keep `Woche`, `Monat`, `Jahr` and reader prices/dates/technicals (`refresh._listing_technicals`, `watchlist_refresh._provider_entry`, `market_overview._fetch`) on the last completed close when only the running quote is `stale_quote`; docs updated.

## In progress

- None.

## Next step

- All planned issues of epic **#523** (**#524**–**#532**) are merged on `agents/data-integrity`.

## Open questions / decisions taken

- None.

## Known pitfalls

- Never force-push `agents/data-integrity`.
- Issue PRs target `agents/data-integrity`, not the default branch; the reviewer closes issues manually after merging.
