# SEC-EDGAR-Fundamentaldaten: Client, Jahreswerte und Abgleich mit yfinance

[#149](https://github.com/FelixSchramm/stock_treemap/issues/149) und
[#150](https://github.com/FelixSchramm/stock_treemap/issues/150),
[#215](https://github.com/FelixSchramm/stock_treemap/issues/215), Epic
[#148](https://github.com/FelixSchramm/stock_treemap/issues/148)
([Spezifikation](specs/adhoc-analysis.md)). Für US-Emittenten holt
[`edgar.py`](../src/portfolio_dashboard/edgar.py) jährliches EBIT, Abschreibungen
(D&A), Investitionen (Capex), die Bestandteile einer effektiven Steuerquote sowie am
Bilanzstichtag des jüngsten 10-K operatives Working Capital (NWC), Finanzschulden,
Minderheiten- und Vorzugsansprüche und die Aktienzahl aus der
SEC-API `companyfacts`, jeweils mit **Einreichungsdatum** und **Accession-Nummer**. Das
schließt die Lücke, dass yfinance kein Veröffentlichungsdatum liefert
([Abdeckung](FUNDAMENTALS_COVERAGE.md)), und macht geänderte (restated) Zahlen sichtbar.
Die Ergebnisse verwenden dieselben Verträge wie der
[yfinance-Pfad](FUNDAMENTALS_PROVIDER.md) (`FundamentalObservation`, `Suggestion`).

Meldungen, Quartals-, TTM- und Zwischenbilanzwerte und Emittenten außerhalb der USA
liegen außerhalb dieses Ladepfads.

## Aufbau

| Teil | Aufgabe |
| --- | --- |
| `EdgarClient(user_agent, fetcher=..., clock=..., throttle=...)` | `fetch(ticker) -> EdgarFetch`: CIK-Suche, danach `companyfacts`; höchstens zwei Abrufe |
| `find_cik(payload, ticker)` | CIK aus `company_tickers.json`, Ticker ohne Groß-/Kleinschreibung, zehnstellig mit Nullen aufgefüllt (`nvda` → `0001045810`) |
| `RequestThrottle` | Mindestabstand zwischen zwei Abrufstarts; eine gemeinsame Instanz je Prozess |
| `normalize_company_facts(fetch, issuer_id=..., consolidation_scope=...)` | rein: Abruf → `EdgarFundamentals` mit Beobachtungen, Vorschlägen, Restatement-Hinweisen und Notizen. `for_valuation=True` wählt die Perioden und NWC-Stichtage des Berichtssatzes. |
| `reconcile_sources(edgar, yfinance)` | rein: `EdgarFundamentals` und yfinance-`NormalizedFundamentals` → `SourceMismatch` je Feld und Periode über der Toleranz (siehe „Abgleich mit yfinance“) |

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
- Der geschützte Lader verwendet die Antwort je UTC-Tag erneut. Bei einem neuen
  Versuch lädt der Client die Tickerliste und Company Facts.

## Status

`EdgarFetch.status` und `EdgarFundamentals.status` sind `None` bei Erfolg, sonst genau
einer dieser Codes. Es erscheinen nie Ausnahmetexte, URLs oder Rohantworten.

| Code | Bedeutung |
| --- | --- |
| `edgar_user_agent_missing` | kein `SEC_USER_AGENT`, kein Abruf |
| `edgar_cik_not_found` | Ticker nicht in der SEC-Tickerliste; kein `companyfacts`-Abruf |
| `edgar_cik_ambiguous` | ein Ticker mit mehreren CIKs; es wird nicht geraten |
| `edgar_ambiguous_annual_period` | mehrere Perioden mit unterschiedlichem Beginn am jüngsten Jahresende |
| `timeout`, `access_restricted`, `provider_error` | Transportfehler wie beim yfinance-Pfad (401/403/429 = `access_restricted`) |
| `empty` | HTTP 404 (keine XBRL-Daten), keine `us-gaap`-Fakten oder kein einziges Jahresfaktum |
| `unexpected_schema` | kein JSON oder unerwartete Struktur (Tickerliste, `facts`, `dei`, Konzept ohne `units`-Liste) |
| `identity_mismatch` | die Antwort trägt eine andere CIK; keine Zahl wird verwendet |

## Konzepte

Fakten der Taxonomie `us-gaap` in der Einheit `USD`; nur die Aktienzahl kommt aus `dei` in der Einheit `shares`.

| Feld | Konzept | Behandlung |
| --- | --- | --- |
| EBIT | `OperatingIncomeLoss` | unverändert, darf negativ sein |
| D&A | `DepreciationDepletionAndAmortization`, Ersatz `DepreciationAndAmortization` | je Jahr das bevorzugte Konzept, sonst der Ersatz; der Ersatz steht in `field_reference` und `normalization` und erzeugt die Notiz `fallback_concept_depreciation_amortization`; negativ = ungültig |
| Capex | `PaymentsToAcquirePropertyPlantAndEquipment` | von der SEC positiv berichtet und positiv als Abzug übernommen; negativ = ungültig mit Notiz `capex_sign_unexpected` (wie yfinance) |
| Steuerquote | `IncomeTaxExpenseBenefit` / `IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest` | nur `Suggestion` für `OPERATING_TAX_RATE` (Basis `effective_rate_income_tax_expense_over_pretax_income`), wenn das Vorsteuerergebnis positiv und die Quote in [0, 1) liegt; die Beobachtung selbst bleibt wie bei yfinance fehlend und wird manuell ergänzt |

Ein fehlendes Konzept oder Jahr ergibt eine **fehlende** Beobachtung, nie 0.

### Bilanzgrößen und Aktienzahl

Stichtagsfakten (ohne `start`) aus 10-K/10-K/A mit `fp == "FY"`, sonst dieselben Regeln
wie oben (neueste Einreichung gewinnt, Widerspruch in einer Einreichung = ungültig mit
Notiz `edgar_conflicting_values`, später eingereichte Fakten bleiben außen vor). Der
**Bilanzstichtag** (`bridge`) ist das Ende der jüngsten Jahresperiode; nur Fakten mit
genau diesem Datum zählen, Vergleichswerte des Vorjahres und 10-Q-Fakten nie. Jedes Feld
trägt `InstantPeriod(Stichtag)`; `field_reference` listet alle verwendeten
Konzepte mit Accession (`us-gaap:A@accn+us-gaap:B@accn`), `published_at` ist das jüngste
`filed` davon. Je Term gilt das erste Konzept, das einen Wert meldet.

| Feld | Rechnung | Konzepte (Reihenfolge = Vorrang) |
| --- | --- | --- |
| `OPERATING_NWC` | (Umlaufvermögen − Liquidität) − (kurzfr. Verbindlichkeiten − kurzfr. Finanzschulden), wie in der yfinance-Normalisierung; darf negativ sein | `AssetsCurrent`; `CashAndCashEquivalentsAtCarryingValue` und, falls gemeldet, `ShortTermInvestments` bzw. `MarketableSecuritiesCurrent`; `LiabilitiesCurrent`; `DebtCurrent` bzw. `LongTermDebtCurrent` |
| `FINANCIAL_DEBT` | langfristige + kurzfristige Finanzschulden + Finanzierungsleasing | `LongTermDebtNoncurrent`; `DebtCurrent` bzw. `LongTermDebtCurrent`; `FinanceLeaseLiability` (optional) |
| `MINORITY_CLAIMS` | Buchwert wie gemeldet | `MinorityInterest` |
| `PREFERRED_CLAIMS` | Buchwert wie gemeldet | `PreferredStockValue` |
| `OUTSTANDING_SHARES` | Zahl der Titelseite mit **eigenem Datum** (`CurrentSharesPeriod`, Split-Basis `provider-unverified`) | `dei:EntityCommonStockSharesOutstanding`, Einheit `shares`; jüngstes Titelseitendatum der Jahresberichte |

- **Liquidität**: Die yfinance-Zeile „Cash Cash Equivalents And Short Term Investments“
  schließt kurzfristige Anlagen ein; deshalb zählen sie auch hier zur Liquidität, sofern
  EDGAR sie meldet (`ShortTermInvestments`, sonst `MarketableSecuritiesCurrent`, nie
  beide). Meldet EDGAR keine, gilt nur die Kasse (wie der yfinance-Ersatz „Cash And Cash
  Equivalents“); die Herkunft zeigt, welche Konzepte eingeflossen sind.
- **Fehlende Terme**: Fehlt ein Pflichtterm (alle außer `FinanceLeaseLiability` und den
  kurzfristigen Anlagen), ist die Beobachtung **fehlend**, nie 0. Auch ein nicht
  gemeldetes `MinorityInterest` oder `PreferredStockValue` bleibt fehlend; der Eigner
  ergänzt es wie bisher manuell. `FinanceLeaseLiability` fehlt oft, weil es keine
  Leasingverbindlichkeiten gibt; ohne es entfällt nur dieser Summand. Meldet ein
  Unternehmen sein Finanzierungsleasing schon in `LongTermDebtNoncurrent`, würde die
  Summe doppelt zählen; der Abgleich mit yfinance macht das als `source_mismatch_financial_debt`
  sichtbar.
- **Operatingleasing**: `OperatingLeaseLiability` (auch `…Noncurrent`, `…Current`) fließt
  **nie** in die Finanzschulden. Meldet das Unternehmen sie am Stichtag (> 0), steht die
  Notiz `operating_lease_not_in_debt` in `EdgarFundamentals.notes`. Die Leasingbehandlung
  bleibt eine Bestätigung des Eigners.
- **Ungültig**: Negative Finanzschulden, Minderheiten- oder Vorzugsansprüche und eine
  nicht positive Aktienzahl sind ungültig (kein Wert, wie im Feldvertrag); ebenso ein
  Widerspruch in der gewinnenden Einreichung, etwa mehrere Aktiengattungen mit
  verschiedenen Zahlen am selben Titelseitendatum.
- **Aktienzahl fehlt**: Fehlt `dei` oder das Konzept, gibt es eine fehlende Beobachtung
  mit dem Stichtag als Platzhalterdatum; sie trägt keine Zahl.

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
- Der Standardaufruf gibt alle gefundenen Jahre aus, neueste zuerst. Für die
  Bewertung beginnt die Auswahl beim neuesten Jahresende und geht über bis zu
  drei eindeutige, unmittelbar aufeinanderfolgende Geschäftsjahre zurück. Eine
  Lücke oder ein mehrdeutiges Vorjahr beendet die Kette. Für diese Kette wird auch
  das NWC zu jedem benötigten Anfangs- und Endstichtag aus den SEC-Bilanzfakten
  gelesen. Fehlende NWC-Terme ergeben fehlende Beobachtungen. Die Kapitalbrücke
  verwendet weiterhin den jüngsten Bilanzstichtag.

## Auswahl im Fundamentaldaten-Lader

- Für die US-Börsen aus dem Handelskalender (`NMS`, `NGM`, `NCM`, `NYQ`, `ASE`,
  `PCX`) nutzt der Lader das vom Besitzer verifizierte Listing-Symbol für die
  SEC-Suche. Für yfinance gilt weiterhin das zugeordnete Abschlusssymbol.
  [Cache und Zugriffskontrolle](FUNDAMENTALS_CACHE.md)
- Ein verwendbarer SEC-Satz braucht USD als erwartete Berichtswährung, ein
  passendes jüngstes Geschäftsjahresende (Toleranz wie bei yfinance) und eine
  gültige datierte Aktienzahl. Bei einem Widerspruch bzw. fehlender Aktienzahl
  erscheinen `edgar_currency_mismatch`, `edgar_fiscal_year_end_mismatch` oder
  `edgar_no_dated_shares`. Bei einem SEC-Fehler gilt der eigenständige yfinance-Satz,
  falls vorhanden.
- Der DCF berechnet ΔNWC wie bisher aus dem Anfangs- und Endbestand. Für
  Minderheiten- und Vorzugsansprüche erscheinen gemeldete EDGAR-Buchwerte als
  Vorschläge für die manuelle Ergänzung. Steuersatz, überschüssige Liquidität,
  nicht betriebsnotwendige Vermögenswerte und weitere Verwässerung bleiben
  ebenfalls manuelle Felder.
- Gespeicherte Szenarien bleiben an die geprüfte Wertpapieridentität gebunden.
  Wechselt die Datenquelle, erfordert der neue Satz die bereits vorgesehene
  Übernahme und erneute Prüfung der gespeicherten Eingaben.

## Abgleich mit yfinance

`reconcile_sources(edgar, yfinance)` vergleicht je **Feld und Periodenende** (Jahresende,
Bilanzstichtag, Datum der Aktienzahl) die verfügbaren Werte beider Quellen:

- Abweichung = `|a − b|` geteilt durch den größeren Absolutbetrag; über **1 %**
  (`SOURCE_TOLERANCE`) entsteht ein `SourceMismatch` mit dem Code
  `source_mismatch_<feld>`, beiden Werten (`edgar_value`, `yfinance_value`), der
  Abweichung und der EDGAR-Periode. Bis einschließlich 1 % bleibt es still. Beispiel: EBIT
  102 gegen 100 ergibt 1,96 % und damit ein `source_mismatch_ebit`, 100,5 gegen 100 ergibt
  0,50 % und keine Meldung.
- Verglichen wird nur, wenn beide Seiten eine **verfügbare** Zahl, dieselbe Einheit
  (Währung, Skalierung) und Periodenenden höchstens **10 Tage** auseinander haben (wie im
  yfinance-Pfad; das nächste Ende gewinnt). So trifft ein 52/53-Wochen-Jahr bis 28.12.2024
  auch eine yfinance-Periode bis 31.12.2024. Fehlende oder ungültige Werte, weiter
  entfernte Perioden (etwa ein anderes Datum der Aktienzahl) oder andere Währungen haben
  keinen Gegenpart und bleiben ohne Meldung.
- „Datenstand und Hinweise“ in der Bewertungsdetailansicht zeigt die Abweichungen
  mit beiden Werten, Periode, Prozentsatz und Code. Sie gehören zum aktuellen
  Kontrollabruf und lassen den Berichtssatz und seine Eingabeversion unverändert.
  Beim Rückfall auf yfinance steht dort der EDGAR-Fehlercode. Jeder Berichtssatz
  enthält Anbieterbeobachtungen genau einer Quelle.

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
Konzepte, D&A-Ersatz, Steuerquoten-Vorschlag und Schemafehler. Für #150 kommen hinzu:
NWC, Finanzschulden und der Operatingleasing-Hinweis mit den Zahlen der Akzeptanzkriterien,
fehlende und ungültige Bilanzfelder, Stichtags- und Formularfilter, die Aktienzahl mit
eigenem Datum sowie der Abgleich gegen eine echte yfinance-Normalisierung mit erfundenen
Tabellen (Schwelle, Vorzeichen, Einheit, fehlender Gegenpart).
