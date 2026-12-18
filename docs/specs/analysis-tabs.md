# Analysis tabs: Technik, Fundamental, Sentiment; Märkte replaces Indizes

Epic: #179. Integration branch: `agents/analysis-tabs`. The issues of #148
(`docs/specs/adhoc-analysis.md`) run afterwards on the same branch.

## Goal
The areas "Analyse" and "Innerer Wert" mix chart technique, company fundamentals and
market expectations. They become three top-level tabs, Technik, Fundamental and
Sentiment, sharing one company selection. Technik gains the indicators already
computed in `technicals.py` plus resistances, MACD, relative strength, Bollinger
bands, ATR and volume analysis. "Indizes" is removed; "Märkte" takes over its index
level curve and an index picker.

## Success criteria
- Navigation: Depot, Watchlist, Technik, Fundamental, Sentiment, Märkte (live only),
  Handbuch.
- Each of the 29 existing themes appears exactly once in the new tabs; "Innerer Wert"
  is the last sub-area of Fundamental with unchanged behaviour.
- The Technik signal card shows the same values as `technical_signals` for the same
  closing series.
- Every new indicator has a hand-computed test example and a handbook section.
- Old session values ("Analyse", "Unternehmensanalyse", "Innerer Wert", "Indizes")
  land on the matching new tab instead of failing.

## Non-goals
- New columns in Depot or Watchlist; changed `technicals.py` results for them.
- Pivot points, stochastics, ADX, alerts, intraday data, a benchmark picker.
- Deleting the index tabs in the owner's Sheet; the market sentiment epic #129.

## Constraints
- No new network requests: indicators use the price bundle the analysis already
  loads (`exploration/data.py`, 10 years of daily Open/High/Low/Close/Volume).
  No new runtime dependency (pandas, NumPy, Plotly exist).
- Missing data shows "n. v." with a reason, never 0. Demo mode stays synthetic and
  offline. A phone width of 390 px stays usable.
- The relay's merge check halts when the net test count drops: an issue that deletes
  tests adds at least as many.
- UI texts and `docs/*.md` German; code, tests, commits and PRs English.

## Target navigation (end state after the run)
- Technik: Signale (card, no theme), Trend & Marken (trend with supports and
  resistances), Momentum (RSI, MACD, RS), Volatilität (Bollinger, ATR), Volumen (theme 4,
  relative volume, OBV, volume profile), Rendite & Risiko (1, 5, 6, 7, 8, 13).
- Fundamental: Geschäft, Kapital & Bilanz, Bewertung, Meldungen (SEC), Innerer Wert (no theme).
- Sentiment: Analysten, Ergebnisse & Erwartungen, Eigentümer & Insider, Optionen.
- New themes take the next free number in issue order; sub-areas without themes hold an
  empty tuple and are rendered specially in `view.py`. Session keys per tab
  (`exploration.group.technik`, `.fundamental`, `.sentiment`) are all in `WIDGET_KEYS`.
- Handbook: new chapter-4 sections are appended as 4.9 ff. without renumbering.
- New indicator math lives in pure functions (`exploration/calculations.py` or
  `technicals.py`); `charts.build` only draws. Signal card and themes use the bundle's
  `retrieved_at` as "now", never the wall clock.

## Glossary
- **Tab**: entry of the top-level "Ansicht" radio in `ui.py`.
- **Sub-area**: entry of the "Bereich" segmented control inside a tab.
- **Theme**: one numbered chart card in `exploration/charts.py` (`TITLES`); new
  themes take the next free number.
- **Signal card**: KPI row with the `TechnicalSignals` of the selected stock.
