# US listings in USD for Depot positions

Epic: #454. Integration branch: `agents/depot-usd`.

## Goal
The Depot accepts only German EUR listings as price source (`local_source.DEPOT_VENUES`). A holding whose
German listings have no usable history therefore shows "n. v." for Heute, Woche, Monat, Jahr and all technical
signals. When the epic is done, an owner-verified US listing in USD is a valid price source for the Depot.

## Success criteria
- A holding with a verified `NMS`/`USD` listing shows all four price periods and its technical signals.
- Its value is converted to EUR; the Depot total never loses a holding because a USD rate is missing.
- Holdings with EUR listings keep their values, periods and warnings.

## Non-goals
- Currencies other than USD and venues other than the existing `US_VENUE_HOURS`; derivatives.
- Price periods in EUR: they stay price changes in the trading currency. "Seit Kauf" stays in EUR.
- New columns or layout changes in the web app or in Streamlit.
- Writing to the Google Sheet. The owner fills in the listing after the merge.
- #414 (time zone check of the live run) and an intraday FX refresh.

## Constraints
- No new dependencies. No live network access in tests; use synthetic holdings, never real Depot data.
- The FX direction is explicit: a `VerifiedFxPair` in EUR per one USD, no inverse fallback.
- `refresh.py` already fetches FX for non-EUR quotes through `fx_pairs`; reuse it.

## Glossary
- **US listing**: a `VerifiedListing` on `NMS`, `NGM`, `NCM`, `NYQ`, `ASE` or `PCX`, quoted in USD.
- **Sheet value**: the EUR price from `Kurse_manuell`, the existing fallback of `choose_valuation`.
- **Daily rate**: the USD to EUR rate stored with the daily Depot bundle (`PositionValuation.fx_rate`).

## Learnings
- `PortfolioRefreshCoordinator.load` (`src/portfolio_dashboard/refresh.py`) reuses `choose_valuation` after FX fetching to fall back to EUR Sheet values when a directed `currency -> EUR` rate is missing, attaching `missing_fx_rate` (`"Wechselkurs fehlt"`).
- `group_status_label` (`src/portfolio_dashboard/treemap.py`) maps `missing_fx_rate` in `_MARKET_FAILURE_LABELS` to `"Wechselkurs fehlt"` and suppresses `"Kursabruf fehlgeschlagen"` for FX-only Sheet fallbacks.
- `_depot_view` (`src/portfolio_dashboard/backend/live.py`) requires a matching daily `(currency, "EUR")` `FxRate` before replacing a position's valuation with a non-EUR live quote, while still updating display price and `today`.
- `local_source.DEPOT_VENUES` is the single source of truth for Depot venues (German `EUR` plus `US_VENUE_HOURS` `USD`), reused by `backend/performance_prices.py._sources`; `local_source._coordinator` wires the explicit `USDEUR=X` (`CCY`) `VerifiedFxPair`.
- Historical ADRs (`docs/adr/0012-sheet-datenmodell.md`, `docs/adr/0017-rendite-und-risiko.md`) and the open #95 owner note in `docs/PRIVATE_WATCHLIST.md` stay untouched when updating living Depot venue docs (`DATA_SOURCE.md`, `DEPOT_PERFORMANCE.md`, `DEVELOPMENT.md`, `MARKET_DATA.md`, `PI_BACKEND.md`, `SHEETS_ADAPTER.md`, `WATCHLIST_QUOTES.md`).
