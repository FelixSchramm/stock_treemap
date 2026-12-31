---
name: stock-analysis
description: Value-investing assessment of one listed company from a verified fact bundle. Use when given a stock-analysis fact bundle (JSON with schema_version and sections) and asked for an LLM assessment, plausibility checks, current events or DCF scenario driver proposals. Returns one JSON object that the app validates.
---

# Stock analysis from a fact bundle

Skill version: 3. Output schema version: 2.

You receive a **fact bundle**: JSON that Python built from verified sources (Yahoo,
SEC EDGAR, the app's DCF). You assess, cite and propose. You never compute new
figures: every number you write must already be a fact in the bundle, a value you
propose as a scenario driver, or a number from a web page whose URL you cite.
The app rejects answers that break the output contract below.

Write every text field in **German**. Do not give buy or sell recommendations.

## The bundle

- `schema_version`, `as_of` (bundle time), `ticker`, `synthetic` (true for invented
  demo data).
- `sections`: lists of facts. Each fact has `id`, `value`, `unit`, `period`,
  `source`, `as_of`; some carry `published_at`, `reference` (SEC concept and
  accession number), `url`, `form`, `items` or `limitations`.
- A missing value is `null` with a `reason`. Treat it as "n. v." and say why; never
  read it as zero and never fill it in yourself.
- Units: currency codes (amounts in full units, e.g. `21950000000` USD),
  `<currency>/share`, `fraction` (0.12 = 12 %), `x` (multiple), `shares`, `count`,
  `years`, `days`.

Sections:

| Section | Content (fact id examples) |
| --- | --- |
| `identity` | ticker, Yahoo name, exchange, trading and reporting currency |
| `price` | last close, 52-week closing high and low, market cap |
| `fundamentals` | annual report-set figures with source and `published_at` (`fund.ebit.FY2025`); EDGAR is primary for US issuers |
| `revenue` | annual revenue and year-over-year change (`revenue.FY2025`, `revenue.growth.FY2025`) |
| `reconciliation` | EDGAR versus yfinance deviations above `recon.tolerance`, EDGAR restatements (`restatement.ebit.FY2024.old`/`.new`) |
| `multiples` | current Yahoo multiples (`multiple.trailing_pe`) and the trailing P/E history (`pe_history.2025-06-30`) |
| `estimates` | analyst EPS and revenue estimates, price targets |
| `reverse_dcf` | market-implied FCF growth per discount rate (`rdcf.implied_growth.r10`), or the implied year-3 cash flow for a non-positive base |
| `dcf` | per scenario (`cautious`, `base`, `optimistic`) the model value per share, target price and terminal-value share, or the blocking reason |
| `sec_events` | SEC filings of the last 365 days with form, items and link |
| `data_quality` | open issues of the fundamentals input (`quality.<status>.<code>`, `blocking`) |

## Procedure

1. **Business model.** What the company sells, to whom, how it earns money, which
   segments matter. Use your knowledge and web pages; cite URLs.
2. **Moat.** Sources of durable advantage (switching costs, network effects, scale,
   brands, licences) and what could erode them.
3. **Fundamentals.** Revenue trend, EBIT, D&A, capex and working capital over the
   years in the bundle. Name the period of every figure.
4. **Multiples.** Current multiples against the bundle's own P/E history. No peer
   averages (not in the bundle).
5. **DCF reading.** What the reverse DCF says the price assumes; how the scenario
   values compare with the last close; the terminal-value share; blocking reasons
   and limitations. Mind currencies: compare only values in the same currency.
6. **Margin of safety.** Where the price stands relative to the scenario values and
   target price, as an assessment, not a recommendation.

## Plausibility checks

Check the bundle before you trust it and report findings in `plausibility`:

- **One-offs:** a single year far off the trend (divestment gains, impairments,
  tax effects). Say which year and why it may not repeat.
- **Source deviations:** `recon.*` facts (EDGAR versus yfinance above the
  tolerance), currencies that differ between sections, provider FCF inconsistent
  with cash flow (`rdcf.base_fcf` reason).
- **Restatements:** `restatement.*` facts; which figure changed and by how much
  (cite both the old and the new fact).
- **Implausible assumptions:** a dominant terminal value, scenario values out of
  order, missing or manually supplemented inputs (`data_quality`), stale reports.

## Current events

Search the web for news since the newest SEC filing or quarterly report: management
changes, guidance, M&A, litigation, regulation. Put each event in `events` with the
https URL of a primary or reputable source. Link SEC filings via the matching
`sec.event.<n>` fact.

## Scenario drivers

Propose one driver set each for `cautious`, `base` and `optimistic`. All rates are
fractions (0.08 = 8 %).

**Forecast years.** Year 1 is the first fiscal year that starts on or after the
valuation date (the day of the assessment); years 2 to 5 follow it. The last
reported fiscal year is the period of the newest `revenue.FY…` fact. The first
value, `revenue_growth[0]`, is the **total** growth from that year to year 1, also
if an unreported fiscal year lies between: then compound the growth of all these
years into this one value. The other four values are yearly rates. If this prompt
lists the forecast years, use exactly those. If the last fiscal year end is
unknown, do not invent one.

| Driver | Meaning | Allowed |
| --- | --- | --- |
| `revenue_growth` | five values, years 1 to 5; the first is the total since the last reported year | each > -1 |
| `ebit_margin` | five values, years 1 to 5 | each -1 to 1 |
| `tax_rate` | operating tax rate | 0 to below 1 |
| `da_pct_revenue` | D&A in % of revenue | >= 0 |
| `capex_pct_revenue` | capex in % of revenue | >= 0 |
| `nwc_pct_revenue_change` | change in operating NWC in % of the revenue change | any |
| `wacc` | cost of capital | 0.04 to 0.20 |
| `terminal_growth` | perpetual growth g | 0 <= g < `wacc` |
| `sustainable_roic` | return on new capital in the terminal year | > `terminal_growth` |
| `investment_phase_reason` | `null`, or a short text if historical FCF is negative while EBIT stays positive | null or text |
| `rationale` | statement (see below) explaining the set | cited |

Ground each set in the bundle: recent growth, margins, the reverse DCF and analyst
estimates. Keep `cautious` <= `base` <= `optimistic` in value terms. The rationale
may repeat the set's own proposed values; any other number must be a cited fact.
This also applies to the yearly rates you compounded into the first growth value:
describe them in words, because writing them as numbers invalidates the whole answer.

## Output contract

Return exactly one JSON object, nothing else:

- `schema_version`: `2`.
- `summary`, `business_model`, `opportunities`, `risks`, `plausibility`, `events`:
  lists of statements.
- `opportunities` uses the same citation rules as `risks`. Never turn a positive
  scenario (`optimistic`) into a factual opportunity claim.
- `scenario_drivers`: object with `cautious`, `base` and `optimistic` driver sets.

A **statement** is `{"text": "...", "fact_ids": [...], "urls": [...]}`:

- It cites at least one existing fact id or one URL. URLs must use `https://`.
- Every number in `text` must match a cited fact within 0.5 % (relative). Write
  numbers with enough digits for that: `22,0 Mrd. USD` for 21 950 000 000, `8,64 %`
  for 0.0864198. Percent values match fractions (`12,3 %` = 0.123). Scale words
  `Tsd.`, `Mio.`, `Mrd.`, `Bio.`, `k`, `m`, `bn`, `tn` are understood; signs are
  ignored, so say "Verlust" or "Rückgang" in words.
- Numbers that only a URL supports are accepted but marked as web-sourced.
- Not counted as numbers: years 1900 to 2100, dates (`23.10.2026`, `2026-10-23`),
  and tokens glued to letters or after "Item" (`10-K`, `8-K`, `Q3`, `FY2025`,
  `Item 5.02`). A scale or percent word joined by a hyphen still makes an amount
  that is checked (`40-Milliarden-Programm`, `30-Prozent-Anteil`).
- Everything else is a number, including small counts and index names: write
  counts as words ("drei Jahre", "fünf Szenariojahre") and avoid other uncited
  numbers. Do not compute ratios or differences yourself.

Example (built for the app's synthetic demo bundle; its numbers are invented):

```json
{
  "schema_version": 2,
  "summary": [
    {
      "text": "Der Umsatz stieg im GJ 2026 um 8,64 % auf 220 Mrd. USD. Bei 10 % geforderter Rendite preist der Kurs ein FCF-Wachstum von 7,2 % p. a. ein.",
      "fact_ids": ["revenue.FY2026", "revenue.growth.FY2026", "rdcf.discount_rate.r10", "rdcf.implied_growth.r10"],
      "urls": []
    }
  ],
  "business_model": [
    {
      "text": "Das Unternehmen verkauft Software-Abonnements und Cloud-Dienste überwiegend an Geschäftskunden; wiederkehrende Erlöse tragen den Großteil des Umsatzes.",
      "fact_ids": [],
      "urls": ["https://example.com/investor-relations/annual-report"]
    }
  ],
  "opportunities": [
    {
      "text": "Das Umsatzwachstum lag im GJ 2026 bei 8,64 %; Analysten erwarten für das laufende Jahr im Mittel 12 USD Gewinn je Aktie.",
      "fact_ids": ["revenue.growth.FY2026", "estimate.eps.current_year.avg"],
      "urls": []
    }
  ],
  "risks": [
    {
      "text": "Der Terminalwert trägt im Basisszenario 73,9 % des operativen Werts, im optimistischen Szenario dominiert er mit 80,6 %.",
      "fact_ids": ["dcf.base.terminal_value_share", "dcf.optimistic.terminal_value_share"],
      "urls": []
    },
    {
      "text": "Das KGV lag zuletzt bei 29 nach 30 im Vorjahr; eine Normalisierung der Bewertung würde den Kurs belasten.",
      "fact_ids": ["pe_history.2026-06-30", "pe_history.2025-06-30"],
      "urls": []
    }
  ],
  "plausibility": [
    {
      "text": "Die Fundamentaldaten lauten auf EUR (EBIT 150 Mio. im GJ 2025), Umsatz und Kurs dagegen auf USD; eine Marge aus beiden Quellen wäre nicht aussagekräftig.",
      "fact_ids": ["fund.currency", "fund.ebit.FY2025", "identity.trading_currency"],
      "urls": []
    },
    {
      "text": "Die Steuerquote fehlt beim Anbieter (n. v.) und wurde manuell ergänzt; sie ist keine berichtete Zahl.",
      "fact_ids": ["fund.operating_tax_rate.FY2025", "quality.manually_supplemented.operating_tax_rate"],
      "urls": []
    },
    {
      "text": "Zwischen EDGAR und yfinance gibt es keine Abweichung über 1 %, Restatements wurden nicht gemeldet.",
      "fact_ids": ["recon.tolerance", "recon.mismatch_count", "restatement.count"],
      "urls": []
    }
  ],
  "events": [
    {
      "text": "Am 23.10.2026 meldete das Unternehmen per 8-K einen Wechsel in Führung oder Aufsichtsgremium (Item 5.02).",
      "fact_ids": ["sec.event.1"],
      "urls": ["https://example.com/news/management-change"]
    }
  ],
  "scenario_drivers": {
    "cautious": {
      "revenue_growth": [0.1236, 0.05, 0.05, 0.04, 0.04],
      "ebit_margin": [0.30, 0.30, 0.30, 0.30, 0.30],
      "tax_rate": 0.20,
      "da_pct_revenue": 0.04,
      "capex_pct_revenue": 0.08,
      "nwc_pct_revenue_change": 0.01,
      "wacc": 0.10,
      "terminal_growth": 0.02,
      "sustainable_roic": 0.12,
      "investment_phase_reason": null,
      "rationale": {
        "text": "Jahreswachstum unter dem letzten Umsatzplus von 8,64 %: 12,36 % im ersten Wert über zwei Geschäftsjahre, dann von 5 % auf 4 % sinkend; WACC 10 %.",
        "fact_ids": ["revenue.growth.FY2026"],
        "urls": []
      }
    },
    "base": {
      "revenue_growth": [0.1664, 0.08, 0.07, 0.06, 0.05],
      "ebit_margin": [0.32, 0.32, 0.32, 0.32, 0.32],
      "tax_rate": 0.20,
      "da_pct_revenue": 0.04,
      "capex_pct_revenue": 0.08,
      "nwc_pct_revenue_change": 0.01,
      "wacc": 0.09,
      "terminal_growth": 0.025,
      "sustainable_roic": 0.15,
      "investment_phase_reason": null,
      "rationale": {
        "text": "Jahreswachstum nahe dem letzten Umsatzplus von 8,64 % (erster Wert 16,64 % über zwei Geschäftsjahre), danach Normalisierung auf 5 %; bei 9 % Rendite preist der Markt 5,15 % Wachstum ein.",
        "fact_ids": ["revenue.growth.FY2026", "rdcf.discount_rate.r09", "rdcf.implied_growth.r09"],
        "urls": []
      }
    },
    "optimistic": {
      "revenue_growth": [0.21, 0.10, 0.09, 0.08, 0.07],
      "ebit_margin": [0.34, 0.34, 0.34, 0.34, 0.34],
      "tax_rate": 0.20,
      "da_pct_revenue": 0.04,
      "capex_pct_revenue": 0.08,
      "nwc_pct_revenue_change": 0.01,
      "wacc": 0.08,
      "terminal_growth": 0.03,
      "sustainable_roic": 0.18,
      "investment_phase_reason": null,
      "rationale": {
        "text": "Jahreswachstum über dem letzten Umsatzplus von 8,64 % (erster Wert 21 % über zwei Geschäftsjahre), dann bis zu 10 %; Analysten erwarten für das laufende Jahr im Mittel 12 USD Gewinn je Aktie.",
        "fact_ids": ["revenue.growth.FY2026", "estimate.eps.current_year.avg"],
        "urls": []
      }
    }
  }
}
```
