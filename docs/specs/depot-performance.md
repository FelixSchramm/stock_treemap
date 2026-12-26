# Depot › Rendite und Risiko

Epic: #357. Integration branch: `agents/depot-performance`. Builds on ADR 0012, 0014 and 0015.
Page layout and reasons (German): `plans/2026-12-25_depot-performance.md`; this spec wins if they differ.

## Goal
The Depot tab of the web app gets two more sub-areas next to **Bestand**:
- **Rendite** (`#/depot/rendite`): what the portfolio earned over all purchases, sales and losses, and
  what the same money on the same days would have become in five ETFs.
- **Risiko** (`#/depot/risiko`): where the money is concentrated, what leverage and setbacks could cost,
  how long each purchase has been held and which reports come next.

The Watchlist gets a filter for beaten-down candidates and their correlation with the portfolio.
Everything is calculated from the journal, the Sheet and stored prices, without manual upkeep.

## Success criteria
- Rendite shows total gain, money-weighted and time-weighted return, realised and open gain, results
  after taxes and with estimated dividends, three charts, yearly figures and the best and weakest sales.
- The euro lead over an ETF never stands alone: the time-weighted comparison is shown next to it.
- Risiko shows concentration, leverage exposure, stress cases, volatility, risk contributions, holding
  periods and report dates.
- The nightly run stores all results; the web app only reads them and calculates nothing.

## Non-goals
- Streamlit views, cash balance, deposits, interest, withholding tax.
- Investment theses, buy or sell advice, reallocation proposals, price scenarios from assumed earnings and
  multiples, broker restrictions on single positions. They need judgement, not calculation.
- Changes to the Sheet or a new transaction kind.

## Constraints

### Cash flows and result
- **Net purchases:** `amount_eur` of Kauf and Sparplan (fees included) minus `amount_eur` of Verkauf.
  Ausbuchung with a linked Einbuchung is not a cash flow.
- **Value of a day:** quantity after that day's transactions × closing price in EUR. The last point is
  the portfolio value of the stored depot bundle, so all Depot areas agree.
- **Taxes:** `steuern_eur` of the sales, deducted on the sale day. No assumed tax on open gains.
- **Estimated dividends:** units held before the ex-date × gross dividend per unit in EUR, on the
  ex-date. Always labelled as estimated.
- **Variants:** before taxes without dividends (main figures), after booked taxes, with estimated dividends.
- **Money-weighted return:** XIRR over all cash flows and the current value, 365-day year. "n. v." below one
  year of history or without a unique solution. A single year is not annualised.
- **Time-weighted return:** product of the daily factors (value + sales + dividends) / (previous value +
  purchases); a day without capital counts as 1. The comparison with ETFs includes estimated dividends,
  because accumulating ETFs include theirs. It is sensitive to days with little capital; the page says so.

### Prices
- **Splits:** journal quantities are historical, provider closes and dividends are split-adjusted. Multiply
  them by all split ratios dated after the day, even if the instrument was sold before the split. Closes,
  dividends and splits of a series come from the same request. A split while the instrument is held needs
  the open rule of ADR 0012; until then the result is "n. v." with that reason.
- **Comparison ETFs:** MSCI World `EUNL.DE`, FTSE All-World `VWCE.DE`, S&P 500 `SXR8.DE`, Nasdaq 100
  `SXRV.DE`, DAX `EXS1.DE`, all accumulating and quoted in EUR on Xetra. Each day's net purchase buys units
  at that day's close, a net sale sells units. Fractions are allowed; without a session the last earlier
  close counts. Negative units: "n. v." with reason.
- **Source per traded instrument:** owner-verified EUR listing, else owner-verified US listing divided by
  EUR/USD of the day (110 USD at EUR/USD 1.10 is 100 EUR), else linear interpolation between the owner's
  trade prices and the latest `Kurse_manuell` price. Interpolated instruments are counted and disclosed.
  The depot itself still accepts EUR listings only.

### Risk
- **Leverage exposure:** units × purchase price × leverage at purchase × (underlying now ÷ underlying at
  purchase, both in EUR), negative for a short product. Inputs come from the optional Sheet tab
  `Derivate`. A linear approximation, never a price for the product.
- **Concentration:** by underlying (shares plus leverage exposure) and by the owner's category.
- **Stress cases**, each on its own, all else unchanged: the two largest underlyings −20 %; the category
  with the largest loss at −25 %; the most volatile position −50 %; the underlying with the largest
  leverage exposure −20 %; all leverage products lose their full value. A long product loses at most its
  value.
- **Volatility:** standard deviation of the last 52 completed weekly EUR returns × √52, today's weights,
  leverage products by exposure. At least 26 weeks. Shown next to the MSCI World, together with the worst
  week and the volatility if all leverage products were cash.
- **Risk contribution:** share of an underlying in the variance of the weekly portfolio return; sums to 100 %.
- If more than 10 % of the exposure has no price series, volatility and contributions are "n. v.".
- **Holding period:** age of the remaining FIFO lots; lots older than 24 months are marked.
- **Report dates:** next stored earnings date of each open stock; no new source.

### Watchlist
- Candidate filter: at least 20 % below the 52-week high, negative 12–1 momentum, both values present, not
  held in the depot. Correlation with the portfolio: weekly EUR returns over 49 and 25 weeks.

### General
- **Incomplete journal:** rejected or inconsistent rows make performance results "n. v." with a German
  reason, never a partial sum. An open position without a value makes the key figures "n. v."; the
  curves end at the last complete day.
- Money is exact `Decimal`. Values reach the browser as `{"display", "value", "tone"}`.
- `Result("depot", "", "performance")` and `Result("depot", "", "risk")` are extra rows in the core file;
  `snapshot_schema` stays as it is on the integration branch. A snapshot without a row loads and
  shows "noch nicht berechnet".
- Synthetic data only in code, tests, logs, issues and PRs. No new dependencies.

## Glossary
- **Nettokäufe:** purchases minus sale proceeds up to a day.
- **Gewinn:** value minus Nettokäufe.
- **Realisiert / offen:** FIFO result of sold units / value minus remaining FIFO cost of held units.
- **Geldgewichtet / zeitgewichtet:** return on the money actually invested / return of the selection,
  independent of when money came in.
- **Kursrisiko:** leverage exposure plus shares of one underlying, in percent of the portfolio value.

## Learnings

- `performance.py:build_performance` takes unadjusted EUR closes per ISIN, one value per open ISIN on `as_of` and the ETF closes. Key figures are `Figure(value, reason)`; curves hold complete days only, as plain `Decimal`. Closes are carried forward without an age limit, so callers must leave out failed or stale series.
- `Ledger.sales` lists every disposal by day, including transfers-out nobody took over (proceeds 0). `Ledger.lots` holds the remaining FIFO lots; a linked transfer-in keeps the newest acquisition day, so lot days per ISIN are not always ascending.
- `xirr` expects flows in day order with purchases negative and the current value last. It returns "n. v." below 365 days or unless exactly one rate solves the flows, so partial years use `_rate` over their own period (first to last money of the year).
- `build_performance(dividends=...)` takes gross EUR per unit as traded on the ex-date, per ISIN. A missing close on a day with a booking or dividend makes the time-weighted return "n. v."; other gaps are bridged exactly. An ETF series must start on or before the first booking, not only the first purchase.
- `_daily` is the one walk behind curve, factors and year ends; year ends are valued but are no curve points. A linked transfer-out leaves on the day of its transfer-in, so units in transit keep their last close.
- `Transaction.tax_eur` None means "nicht erfasst"; `Performance.missing_tax_entries` names those sales. `after_tax` and `with_dividends` are independent variants, while `twr` always includes the estimated dividends.
- `backend/performance_prices.py`: `refresh_performance_prices` requests and stores (False means partial), `load_performance_prices` reads without any request. Both take `coordinator.journal`, which holds tables and ledger of the depot's Sheet read and is None before the first good read.
- `PerformancePrices.problem` (split while held) must make the whole performance "n. v."; pass it as `build_performance(problem=...)`. `missing` names the reason per ISIN or ETF symbol.
- Stored series of traded instruments hold prices as traded, ETF series stay split-adjusted. A response ending more than seven days before the valuation day or sale is a failed request; gaps inside a series are bridged by the last close.
- `backend/depot_performance.py` stores `DepotPerformance` (`performance.py`): the figures plus `names`, `estimated` and `missing`. A figure without a series carries the core's general reason; the specific one is in `missing[isin or symbol]`. `names` lacks an ISIN without a row in `Instrumente`, so a view needs a fallback.
- `SnapshotCoordinator.depot_performance()` returns None without the row, raises `SnapshotError` for a broken one and decodes once per snapshot version (0.2 to 0.3 s on the Pi for 5 to 8 years of daily points). Live quotes do not change it, so during the day it can differ from the Bestand total.
- `run_steps` passes the bundle and journal of `depot-watchlist` on to later steps. A step that needs the journal runs after it and must not raise, or it blocks the depot from being published.
- Depot is an `open` tab in `router.js`: `shell.js` picks the view by the second part, `depot.js:depotNav` holds the sub-area links, and `scripts/web_screenshots.py:ROUTES` needs each sub-area by hand. `web/views/depot_performance.py` builds the Rendite page; `ETFS` there fixes name and colour per ETF.
- Curves hold complete days only and `kit/line.js` joins their points, so a view must say when days are missing; an unknown time-weighted total marks that case.
- Browser checks on the Pi: Playwright's headless shell in `~/.cache/ms-playwright` runs with `LD_LIBRARY_PATH` set to the library directories below `~/.local/lib/chromium-deps/root`.
- `portfolio_risk.py:build_risk` takes one `RiskPosition` per ISIN, `Ledger.lots`, `Leverage` per product ISIN and weekly EUR returns per underlying ISIN, keyed by one date per completed week. Leave out estimated series, and pass a journal problem as `problem`.
- Volatility uses only the weeks all used series share, so one young position shortens the window for the whole portfolio; `Volatility` does not say how many weeks were used. The 10 % limit also applies to the shares alone for `without_leverage_percent`.
- A stress case nothing qualifies for (net short, no losing category, no series) has `affected == ()` and a reason; without leverage products `LEVERAGE_LOST` is a true 0.
- `SnapshotCoordinator.depot_risk()` returns `DepotRisk` (`portfolio_risk.py`): `risk`, `names`, `report_dates` and `leverage_warnings`; None without the row, `SnapshotError` for a broken one. `names` lacks an ISIN without a row in `Instrumente`, so a view needs a fallback. The `full` request does not renew it, so its total can differ from Bestand.
- In `leverage_warnings` a warning without `source_row` concerns the whole tab `Derivate` and is also the reason of the leverage figures; it is there for a missing tab even without any leverage product. One with `source_row` costs only its product.
- The demo risk holds an invented leverage product that is not in the demo depot, so its total is 180 EUR above the demo Bestand. Demo results are built in `backend/export.py:_populate_demo_store`; regenerate with `export --demo` after a change.
- `web/views/depot_risk.py` builds the Risiko page. An empty list says why with `_missing(_journal_reason(risk), ...)`: without products `leverage_eur` has a reason only for a faulty journal, while `value_eur` also has one for a sold-out depot.
- `js/view.js` has the parts Depot views share: `storedView` (loads one stored result, no Zeitraum) and `figureTable` (table of value cells); `shareBar` in `kit/hbar.js` draws one bar whose length the server sends.
- For browser checks set the theme with `/?theme=light#/<route>`; the app ignores `prefers-color-scheme`. `DEPOT_WEB_PORT=0` lets the OS pick a free port.
- `backend/watchlist_risk.py` stores `Result("watchlist", "", "held")` (every run that reads the Watchlist) and `"correlation"` (only after `depot-risk` of the same day). `SnapshotCoordinator.watchlist_held()` and `watchlist_correlations()` return None without the row.
- `Volatility.weekly` holds the weekly portfolio returns behind the volatility; `portfolio_risk.correlations` compares them with any `weekly_returns` keyed by Saturday.
- The candidate rule is `watchlist_view.is_candidate`; "held" is an equal Yahoo symbol in `Instrumente` (open decision #388). No demo row matches the filter, so a test has to mark rows itself.
- `docs/DEPOT_PERFORMANCE.md` and handbook 3.3/3.4 state the rules. `tests/test_depot_docs.py` requires the result rows of both examples and every key-figure label in the checklist; rule prose is untested, so change it with the code.
- State rules as the code applies them, not in spec shorthand: a US close is divided by EUR/USD, a transfer-in without reference is a purchase, a leverage product without data counts long at its value.
- `tests/test_depot_end_to_end.py` runs the nightly steps on a synthetic Sheet (fixtures of `test_backend_daily`) and reads the exported snapshot through the API.
