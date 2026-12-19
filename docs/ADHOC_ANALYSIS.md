# Ad-hoc-Analyse: Faktenbündel, Skill und Prüfung der LLM-Antwort

[#154](https://github.com/FelixSchramm/stock_treemap/issues/154), Epic
[#148](https://github.com/FelixSchramm/stock_treemap/issues/148)
([Spezifikation](specs/adhoc-analysis.md)). Für die qualitative Einschätzung durch ein
LLM legt dieses Dokument fest, **was das LLM sehen darf** und **wie seine Antwort geprüft
wird**. Python rechnet jede Zahl; das LLM bewertet, zitiert und schlägt Treiber vor.

| Teil | Datei | Aufgabe |
| --- | --- | --- |
| Faktenbündel | [`analysis_bundle.py`](../src/portfolio_dashboard/analysis_bundle.py) | `build_bundle(...)` baut aus vorhandenen Daten ein deterministisches JSON |
| Skill | [`skills/stock-analysis/SKILL.md`](../skills/stock-analysis/SKILL.md) | Vorgehen des LLM und Ausgabevertrag mit vollständigem Beispiel (Englisch) |
| Prüfung | [`analysis_output.py`](../src/portfolio_dashboard/analysis_output.py) | `validate_output(output, bundle)`, nur Standardbibliothek |

Nicht Teil dieses Schritts: Auftragswarteschlange, Pi-Worker, CLI-Aufruf, Oberfläche
und die Umrechnung der Treiber in DCF-Annahmen.

## Faktenbündel

```python
build_bundle(analysis, report_set, reconciliation, valuation_results, sec_events, *, as_of)
```

| Parameter | Inhalt |
| --- | --- |
| `analysis` | Snapshot des gewählten Listings aus `exploration.data.fetch` (oder `demo_bundle`) |
| `report_set` | gewählter `FundamentalReportSet` oder `None` |
| `reconciliation` | `SourceMismatch` (EDGAR gegen yfinance) und `RestatementHint`; leer = keine, `None` = kein Abgleich |
| `valuation_results` | `ScenarioValuationSet` der drei Szenarien oder `None` |
| `sec_events` | `FilingEvent`s oder `None`; der Grund steht dann in `analysis["errors"]["sec_events"]` |
| `as_of` | Zeitpunkt des Bündels mit Zeitzone; zugleich Stichtag der Qualitätsprüfung |

Das Bündel löst keine Anbieterabrufe aus. Ergebnis: `schema_version` 1, `as_of`,
`ticker`, `synthetic` und `sections`. `dumps(bundle)` erzeugt den kanonischen Text
(sortierte Schlüssel, kein NaN); gleiche Eingaben ergeben byte-gleiches JSON.

### Fakten

Jeder Fakt hat `id`, `value`, `unit`, `period`, `source` und `as_of`. Ein fehlender
Wert ist `null` mit `reason` (zum Beispiel `not_in_provider_metadata`,
`missing: SEC EDGAR companyfacts: no annual fact for …`), nie 0. Einheiten:
Währungscode (volle Einheiten), `<Währung>/share`, `fraction` (0,12 = 12 %), `x`,
`shares`, `count`, `years`, `days`. `period` ist `{"date"}`, `{"start", "end"}` oder
bei Jahreswerten zusätzlich `label`; aktuelle Werte haben `null`.

Geschäftsjahre heißen `FY<Endjahr>` (`fund.ebit.FY2025`). Enden zwei Jahre im selben
Kalenderjahr (52/53-Wochen-Jahre), steht das volle Enddatum in der ID
(`FY2022-01-01`), damit IDs eindeutig bleiben.

| Abschnitt | Inhalt | Quelle |
| --- | --- | --- |
| `identity` | Ticker, Yahoo-Name, Börsenplatz, Handels- und Berichtswährung | Snapshot |
| `price` | letzter Schluss, 52-Wochen-Hoch/-Tief der Schlusskurse (kürzere Historie: `null`), Börsenwert | Snapshot |
| `fundamentals` | Anbieterbelege des Report-Satzes je Feld und Periode mit `published_at` und `reference` (EDGAR: Konzept und Accession-Nummer); EDGAR ist für US-Emittenten primär | `report_set` |
| `revenue` | Jahresumsatz und Veränderung zum Vorjahr (nur bei aufeinanderfolgenden Jahren und positivem Vorjahr) | Snapshot |
| `reconciliation` | Toleranz, Abweichungen EDGAR/yfinance (`.deviation`, `.edgar`, `.yfinance`), Restatements (`.old`, `.new`) | `reconciliation` |
| `multiples` | aktuelle Multiples aus den Yahoo-Metadaten, historisches KGV (`pe_history.<Datum>`) | Snapshot |
| `estimates` | Analystenschätzungen für Gewinn je Aktie und Umsatz (laufendes und nächstes Jahr), Kursziele | Snapshot |
| `reverse_dcf` | Regeln von Thema 27: impliziertes FCF-Wachstum je Eigenkapitalrendite 8–12 %, bei FCF ≤ 0 der implizierte FCF in Jahr 3; mit Annahmen als Fakten | Snapshot |
| `dcf` | je Szenario Wert je Aktie, Zielpreis, Terminalwertanteil oder `blocked: <Codes>` | `valuation_results` |
| `sec_events` | Meldungen der letzten 365 Tage mit Formular, Items, Kennzeichen „kritisch“ und Link | `sec_events` |
| `data_quality` | `issues_at(as_of)` des Report-Satzes mit `blocking` | `report_set` |

Der Reverse DCF verlangt dieselbe Währung für Cashflow und Börsenwert; sonst steht
`currency_mismatch` als Grund.

### Datenschutz

Das Bündel liest nur Felder einer festen Positivliste. Nie hinein gelangen:
Sheet-Bezeichnungen (`analysis["name"]`), Vergleichslistings und deren Fehler,
Depotdaten in der Sitzung, Eingabeversionen (enthalten den Besitzer-Digest),
Belegreferenzen der Identität, manuelle Ergänzungen und ihre Begründungen,
Szenariotexte, Bestätigungsreferenzen und die `source_references` der DCF-Ergebnisse.
Ein Test legt Markierungen in ein synthetisches Depot und in diese Felder und
durchsucht das JSON.

## Skill

`skills/stock-analysis/SKILL.md` (Englisch, Skill-Version 1) beschreibt das Bündel,
das Vorgehen nach Value-Investing (Geschäftsmodell, Burggraben, Fundamentaldaten,
Multiples, Lesen des DCF, Sicherheitsmarge), die Plausibilitätsprüfungen
(Einmaleffekte, Quellenabweichungen, Restatements, unplausible Annahmen), die
Websuche nach aktuellen Ereignissen mit URLs, drei Treibervorschläge und den
Ausgabevertrag. Alle Texte der Antwort sind deutsch. Das JSON-Beispiel ist auf das
synthetische Demo-Bündel abgestimmt; ein Test liest es aus der Datei und prüft es.

## Ausgabevertrag und Prüfung

Die Antwort ist ein JSON-Objekt mit `schema_version` 1, den Abschnitten `summary`,
`business_model`, `risks`, `plausibility`, `events` (Listen von Aussagen) und
`scenario_drivers` (je ein Treibersatz für `cautious`, `base`, `optimistic`). Eine
Aussage ist `{"text", "fact_ids", "urls"}`.

`validate_output` liefert `Finding(code, path, detail)` in Dokumentreihenfolge. Die
Antwort gilt als gültig, wenn kein Befund `blocking` ist; nur `web_sourced_number`
blockiert nicht.

| Code | Bedeutung |
| --- | --- |
| `invalid_output`, `unsupported_schema_version` | kein Objekt bzw. andere Schemaversion |
| `missing_section`, `invalid_section` | Pflichtabschnitt fehlt oder hat den falschen Typ |
| `invalid_statement` | Text fehlt, `fact_ids`/`urls` sind keine Textlisten |
| `uncited_statement` | weder `fact_ids` noch `urls` |
| `unknown_fact_id` | ID nicht im Bündel |
| `insecure_url`, `invalid_url` | `http://` bzw. kein `https://` mit Host |
| `unverified_number` | Zahl im Text passt zu keinem zitierten Fakt |
| `web_sourced_number` | Zahl nur durch eine URL belegt (zulässig, markiert) |
| `missing_scenario`, `missing_driver`, `invalid_driver` | Szenario oder Treiber fehlt, falscher Typ oder nicht fünf Jahreswerte |
| `driver_out_of_bounds_<treiber>` | Treiber außerhalb der Grenzen |
| `growth_not_below_wacc`, `roic_not_above_growth` | g ≥ WACC bzw. ROIC ≤ g |

### Zahlen im Text

- Eine Zahl muss einem zitierten Fakt auf 0,5 % relativ (bezogen auf den Fakt)
  entsprechen. „EBIT von 22,0 Mrd. USD“ passt zu 21 950 000 000 (0,23 %), „25 Mrd.“
  nicht.
- Formate: deutsch und englisch (`1.234,5`, `1,234.5`, `12,3`). `1.234` und `1,234`
  sind mehrdeutig; beide Lesarten zählen. Unlesbare Token wie `1.2.3` passen nie.
- Prozent (`%`, „Prozent“, „percent“) vergleicht als Bruch und als Prozentwert.
  Skalen: `Tsd.`, `Mio.`, `Mrd.`, `Bio.`, `Milliarden` usw., angehängt `k`, `m`, `mn`,
  `bn`, `tn`, `x`. In Spannen („8–12 %“, „5 bis 7 Mio.“) übernimmt die erste Zahl die
  Einheit der zweiten.
- Vorzeichen zählen nicht; Verluste stehen im Wortlaut.
- Keine Zahlen sind Jahre von 1900 bis 2100, Datumsangaben (`31.12.2025`,
  `2025-12-31`, `12/31/2025`, „31. Dezember“, „December 31, 2025“), an Buchstaben
  geklebte Token (`10-K`, `Q3`, `FY2025`, `COVID-19`, `5G`, „52-Wochen-Hoch“) und
  Nummern nach „Item“. Ein per Bindestrich angehängtes Skalen- oder Prozentwort bleibt
  ein Betrag und wird geprüft („40-Milliarden-Programm“, „30-Prozent-Anteil“).
  Alle anderen Zahlen werden geprüft, auch kleine Anzahlen; der Skill verlangt dafür
  Zahlwörter.
- Ist eine Zahl nicht durch einen Fakt gedeckt, die Aussage aber durch eine gültige
  `https`-URL, entsteht `web_sourced_number`, sonst `unverified_number`.

### Treiber

| Treiber | Grenze |
| --- | --- |
| `revenue_growth` | fünf Werte, je > −1 |
| `ebit_margin` | fünf Werte, je −1 bis 1 |
| `tax_rate` | 0 bis unter 1 |
| `da_pct_revenue`, `capex_pct_revenue` | ≥ 0 |
| `nwc_pct_revenue_change` | endliche Zahl |
| `wacc` | 0,04 bis 0,20 |
| `terminal_growth` | 0 ≤ g < WACC |
| `sustainable_roic` | > g |
| `investment_phase_reason` | `null` oder Text |
| `rationale` | Aussage wie oben |

WACC, g, ROIC und Margen folgen dem Issue; Steuerquote, D&A, Capex und Umsatzwachstum
spiegeln den Eingabevertrag des DCF ([DCF-Rechner](DCF_CALCULATION.md)), damit eine
spätere Umrechnung nicht scheitert. Die Begründung darf die eigenen Treiberwerte des
Szenarios wiederholen; Zahlen in `investment_phase_reason` prüft dieselbe Regel mit
den Zitaten der Begründung.

## Tests

`tests/test_analysis_bundle.py` (Byte-Gleichheit, Pflichtschlüssel, Gründe, Abschnitte,
Reverse DCF in beiden Modi, Abgleich, Datenschutz-Marker) und
`tests/test_analysis_output.py` (Skill-Beispiel, Zitate, Zahlenformate, Treiber,
nur Standardbibliothek), beide offline und synthetisch.
