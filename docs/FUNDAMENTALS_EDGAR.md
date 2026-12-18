# SEC-EDGAR-Fundamentaldaten: Client und Jahres-Flussgrößen

[#149](https://github.com/FelixSchramm/stock_treemap/issues/149), Epic
[#148](https://github.com/FelixSchramm/stock_treemap/issues/148)
([Spezifikation](specs/adhoc-analysis.md)). Für US-Emittenten holt
[`edgar.py`](../src/portfolio_dashboard/edgar.py) jährliches EBIT, Abschreibungen
(D&A), Investitionen (Capex) und die Bestandteile einer effektiven Steuerquote aus der
SEC-API `companyfacts`, jeweils mit **Einreichungsdatum** und **Accession-Nummer**. Das
schließt die Lücke, dass yfinance kein Veröffentlichungsdatum liefert
([Abdeckung](FUNDAMENTALS_COVERAGE.md)), und macht geänderte (restated) Zahlen sichtbar.
Die Ergebnisse verwenden dieselben Verträge wie der
[yfinance-Pfad](FUNDAMENTALS_PROVIDER.md) (`FundamentalObservation`, `Suggestion`).

Noch **nicht** enthalten: Bilanzgrößen, Aktienzahl, Abgleich mit yfinance (#150),
Anbindung an Lader, Cache und Detailansicht (#215), Meldungen, Quartals- oder
TTM-Werte und Emittenten außerhalb der USA.

## Aufbau

| Teil | Aufgabe |
| --- | --- |
| `EdgarClient(user_agent, fetcher=..., clock=..., throttle=...)` | `fetch(ticker) -> EdgarFetch`: CIK-Suche, danach `companyfacts`; höchstens zwei Abrufe |
| `find_cik(payload, ticker)` | CIK aus `company_tickers.json`, Ticker ohne Groß-/Kleinschreibung, zehnstellig mit Nullen aufgefüllt (`nvda` → `0001045810`) |
| `RequestThrottle` | Mindestabstand zwischen zwei Abrufstarts; eine gemeinsame Instanz je Prozess |
| `normalize_company_facts(fetch, issuer_id=..., consolidation_scope=...)` | rein: Abruf → `EdgarFundamentals` mit Beobachtungen, Vorschlägen, Restatement-Hinweisen und Notizen |

Abrufer (`fetcher(url, headers) -> bytes`), Uhr und Drossel sind injizierbar wie bei
`YFinanceFundamentalsProvider`; die Tests laufen ohne Netzwerk mit handgeschriebenem
JSON. Der Standardabrufer nutzt `requests` mit 30 s Zeitlimit.

## Konfiguration und Fair Access

- `SEC_USER_AGENT`: Name und Kontakt-E-Mail, wie es die SEC für automatisierte Abrufe
  verlangt (z. B. `Vorname Nachname name@example.org`). Lokal als Umgebungsvariable,
  produktiv als Wurzel-Secret (Streamlit stellt Wurzel-Secrets als
  Umgebungsvariablen bereit). Demo verwirft den Wert. Platzhalter (`<...>`,
  `CHANGE_ME`) sperren den Start. Der Wert ist vertraulich: Er erscheint weder in
  `repr`, Status, Logs noch Fehlermeldungen.
- Ohne User-Agent findet **kein** Abruf statt (`edgar_user_agent_missing`). Jeder
  Abruf trägt genau diesen einen Header.
- Höchstens zehn Abrufe pro Sekunde: Zwischen zwei Abrufstarts liegen mindestens
  0,1 s. Die Drossel gilt je Prozess für alle Clients; eine Abstimmung zwischen
  Prozessen gibt es nicht.
- Der in der Spezifikation geforderte Tages-Cache kommt mit der Anbindung (#215);
  bis dahin ruft jeder `fetch` die Tickerliste und die Company Facts neu ab.

## Status

`EdgarFetch.status` und `EdgarFundamentals.status` sind `None` bei Erfolg, sonst genau
einer dieser Codes. Es erscheinen nie Ausnahmetexte, URLs oder Rohantworten.

| Code | Bedeutung |
| --- | --- |
| `edgar_user_agent_missing` | kein `SEC_USER_AGENT`, kein Abruf |
| `edgar_cik_not_found` | Ticker nicht in der SEC-Tickerliste; kein `companyfacts`-Abruf |
| `edgar_cik_ambiguous` | ein Ticker mit mehreren CIKs; es wird nicht geraten |
| `timeout`, `access_restricted`, `provider_error` | Transportfehler wie beim yfinance-Pfad (401/403/429 = `access_restricted`) |
| `empty` | HTTP 404 (keine XBRL-Daten), keine `us-gaap`-Fakten oder kein einziges Jahresfaktum |
| `unexpected_schema` | kein JSON oder unerwartete Struktur (Tickerliste, `facts`, Konzept ohne `units`-Liste) |
| `identity_mismatch` | die Antwort trägt eine andere CIK; keine Zahl wird verwendet |

## Konzepte

Nur Fakten der Taxonomie `us-gaap` in der Einheit `USD`.

| Feld | Konzept | Behandlung |
| --- | --- | --- |
| EBIT | `OperatingIncomeLoss` | unverändert, darf negativ sein |
| D&A | `DepreciationDepletionAndAmortization`, Ersatz `DepreciationAndAmortization` | je Jahr das bevorzugte Konzept, sonst der Ersatz; der Ersatz steht in `field_reference` und `normalization` und erzeugt die Notiz `fallback_concept_depreciation_amortization`; negativ = ungültig |
| Capex | `PaymentsToAcquirePropertyPlantAndEquipment` | von der SEC positiv berichtet und positiv als Abzug übernommen; negativ = ungültig mit Notiz `capex_sign_unexpected` (wie yfinance) |
| Steuerquote | `IncomeTaxExpenseBenefit` / `IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest` | nur `Suggestion` für `OPERATING_TAX_RATE` (Basis `effective_rate_income_tax_expense_over_pretax_income`), wenn das Vorsteuerergebnis positiv und die Quote in [0, 1) liegt; die Beobachtung selbst bleibt wie bei yfinance fehlend und wird manuell ergänzt |

Ein fehlendes Konzept oder Jahr ergibt eine **fehlende** Beobachtung, nie 0.

## Auswahlregeln

- **Jahreswert** heißt: Formular `10-K` oder `10-K/A`, `fp == "FY"` und eine Dauer von
  364 bis 371 Tagen (Start und Ende einschließlich). Fakten aus 10-Q, mit `fp` Q1 bis
  Q3 oder mit Quartalsdauer (auch Quartalsangaben in einem 10-K) werden nie zu
  Jahreswerten.
- **Neueste Einreichung gewinnt**: Berichten mehrere Einreichungen dieselbe Periode
  (gleicher Start und gleiches Ende), zählt das jüngste `filed`; bei gleichem Datum die
  höhere Accession-Nummer.
- **Restatement-Hinweis**: Hat eine frühere Einreichung einen anderen Wert berichtet,
  entsteht `restated_<feld>_<Geschäftsjahr>` (z. B. `restated_ebit_FY2025`) mit altem
  und neuem Wert und beiden Accession-Nummern. Als alter Wert gilt die jüngste frühere
  Einreichung mit abweichendem Wert. Gleiche Werte (auch `100` und `100.0`) sind kein
  Restatement.
- **Widerspruch in einer Einreichung**: Meldet die gewinnende Einreichung zwei
  verschiedene Werte für dieselbe Periode, ist die Beobachtung ungültig (Notiz
  `edgar_conflicting_values`); einen Restatement-Hinweis gibt es dann nicht, weil kein
  eindeutiger neuer Wert vorliegt.
- **Nach dem Abruf eingereicht**: Ein Faktum, dessen Einreichungsdatum nach dem
  Abrufzeitpunkt liegt (nach Börsenschluss angenommene Einreichungen tragen den
  nächsten Geschäftstag), bleibt bis zum nächsten Abruf außen vor (Notiz
  `edgar_filed_after_retrieval`).
- **Fehlerhafte Einzelfakten** (fehlender Schlüssel, Text statt Zahl, `fy` fehlt)
  werden übersprungen (Notiz `edgar_fact_malformed`).
- **Geschäftsjahr**: `fy` gehört zur Einreichung, nicht zur Periode; die
  Vergleichsjahre eines 10-K tragen also das Jahr der Einreichung. Das Label zählt
  deshalb vom letzten Periodenende derselben Einreichung in ganzen Jahren zurück. So
  bleibt die Zählweise des Unternehmens erhalten: Ein Händlerjahr bis 31.01.2026 mit
  `fy` 2025 heißt `FY2025`, ein Jahr bis 25.01.2026 mit `fy` 2026 heißt `FY2026`.
- Es werden **alle** gefundenen Jahre ausgegeben, neueste zuerst. Welche
  zusammenhängende Jahreskette in einen Report-Satz geht, entscheidet die Anbindung
  (#150, #215).

## Herkunft

- `FundamentalSource("sec-edgar", "<CIK>")`, `EvidenceKind.PROVIDER`.
- `published_at` = `filed` (00:00 UTC des Einreichungsdatums), `retrieved_at` =
  Abrufzeitpunkt.
- `field_reference` = `us-gaap:<Konzept>@<accn>`; fehlende Werte nennen nur das
  Konzept.
- `ReportIdentity.report_set_id` = `sec-edgar-<accn>` der neuesten verwendeten
  Einreichung, `revision` = diese Accession-Nummer. Emittent und Konsolidierungskreis
  gibt der Aufrufer aus der geprüften Identität vor.

## Tests

`tests/test_edgar.py` deckt die Akzeptanzkriterien mit kleinen, erfundenen
`companyfacts`-Wörterbüchern ab (keine echten SEC-Antworten, `pytest-socket` bleibt
aktiv): CIK-Suche, User-Agent und Drossel mit falscher Uhr, Fehlerklassen,
Auswahl und Restatements, Capex-Vorzeichen, Quartals- und 10-Q-Filter, fehlende
Konzepte, D&A-Ersatz, Steuerquoten-Vorschlag und Schemafehler.
