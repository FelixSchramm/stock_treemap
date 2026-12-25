# Depot › Rendite: total result and ETF comparison

Epic: #357. Integration branch: `agents/depot-performance`. Builds on ADR 0012, 0014 and 0015.
Page layout and reasons (German): `plans/2026-12-25_depot-performance.md`; this spec wins if they differ.

## Goal
The Depot tab of the web app gets a second sub-area, **Rendite** (`#/depot/rendite`). It shows
what the portfolio earned over all purchases, sales and losses, and what the same money on the same
days would have become in an MSCI World or a Nasdaq 100 ETF. "Seit Kauf" keeps its meaning: open
positions only.

## Success criteria
- The page shows total gain, annual return (XIRR), realised gains and losses, open gain, both value
  charts and a table per year for the portfolio and both ETFs.
- Realised plus open gain equals portfolio value minus net purchases.
- The nightly run stores the result; the web app only reads it and calculates nothing.

## Non-goals
- Streamlit view, dividends, taxes, cash balance, deposits, time-weighted return, list of sold
  instruments, risk figures.
- New entries in the Sheet or a new transaction kind.

## Constraints
- **Net purchases:** `amount_eur` of Kauf and Sparplan (fees included) minus `amount_eur` of Verkauf.
  Ausbuchung with a linked Einbuchung is not a cash flow.
- **Value of a day:** quantity after that day's transactions × closing price in EUR. The last point is
  the portfolio value of the stored depot bundle, so Bestand and Rendite agree.
- **Splits:** journal quantities are historical, provider closes are split-adjusted. Multiply a close by
  all split ratios dated after it, even if the instrument was sold before the split. Closes and splits
  of a series always come from the same request. A split while the instrument is held needs the open
  rule of ADR 0012; until then the result is "n. v." with that reason.
- **ETF comparison:** each day's net purchase buys units at that day's close, a net sale sells units.
  Fractions are allowed; without a session the last earlier close counts. MSCI World `EUNL.DE`,
  Nasdaq 100 `SXRV.DE`, both accumulating and quoted in EUR. Negative units: "n. v." with reason.
- **Annual return:** XIRR over all cash flows and the current value, 365-day year. "n. v." below one year
  of history or without a unique solution.
- **Price source per traded instrument:** owner-verified EUR listing, else owner-verified US listing ×
  EUR/USD of the day, else linear interpolation between the owner's trade prices and the latest
  `Kurse_manuell` price. Interpolated instruments are counted and disclosed. The depot itself still
  accepts EUR listings only.
- **Incomplete journal:** rejected or inconsistent rows make the whole result "n. v." with a German
  reason, never a partial sum. An open position without a value makes the key figures "n. v."; the
  curve ends at the last complete day.
- Money is exact `Decimal`. Values reach the browser as `{"display", "value", "tone"}`.
- `Result("depot", "", "performance")` is an extra row in the core file; `snapshot_schema` stays as it is
  on the integration branch. A snapshot without the row loads and shows "noch nicht berechnet".
- Synthetic data only in code, tests, logs, issues and PRs. No new dependencies.

## Glossary
- **Nettokäufe:** purchases minus sale proceeds up to a day.
- **Gewinn:** value minus Nettokäufe.
- **Realisiert / offen:** FIFO result of sold units / value minus remaining FIFO cost of held units.
- **ETF-Vergleich:** the same net purchases on the same days, invested in one ETF.
