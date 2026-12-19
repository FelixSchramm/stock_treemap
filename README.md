# Depot-Dashboard

**Ein privates Portfolio-Dashboard, das ein Wertpapierdepot nach Positionsgröße und Kursentwicklung als Treemap zeigt – mit nachvollziehbarer EUR-Bewertung, expliziter Datenqualität und einem geprüften FCFF-DCF-Rechenkern für den inneren Wert.**

**[Live-App öffnen](https://stocktreemap-analysis.streamlit.app/)** · Zugang nur für freigegebene Konten; der Screenshot unten zeigt den Demo-Modus mit synthetischen Beispieldaten

![Depot-Dashboard im Demo-Modus: Kennzahlen, Zeitraumwahl, Filter und Treemap](docs/images/dashboard-demo.png)

## Auf einen Blick

- **Problem:** Broker-Apps zeigen Positionen als Liste. Klumpenrisiken und die Verteilung von Gewinnen und Verlusten im Depot sind darin schwer zu erkennen.
- **Lösung:** Die Kachelfläche entspricht dem EUR-Wert der eigenen Position, die Farbe der Entwicklung im gewählten Zeitraum (Heute, Woche, Monat, Jahr, Seit Kauf). Kennzahlen, Tabelle und Datenstatus ergänzen die Karte.
- **Fachlicher Anspruch:** Jede Zahl ist auf eine dokumentierte Rechenregel zurückführbar. Fehlende Kurse, Wechselkurse oder Einstände werden nie stillschweigend zu null, sondern als „n. v.“ mit Grund ausgewiesen.
- **Technische Umsetzung:** Python 3.12, Streamlit und Plotly. Die Fachlogik liegt in reinen, UI-unabhängigen Modulen und ist durch über 1.100 automatisierte Tests mit synthetischen Daten abgesichert.
- **Datenschutz:** Echte Depotdaten werden erst nach Google-Login und serverseitiger Besitzerprüfung geladen. Repository, Tests und Demo enthalten keine realen Daten.

## Navigation

Die Auswahl **Ansicht** führt durch die Anwendung; Technik, Fundamental und Sentiment teilen sich
Unternehmensauswahl, Vergleiche und Zeitraum, jede Ansicht gliedert ihre Themen in **Bereiche**.

| Ansicht | Bereiche |
| --- | --- |
| Depot | Treemap, Kennzahlen, Positionsübersicht |
| Watchlist | Tabelle und Heatmap |
| Technik | Signale, Trend & Marken, Momentum, Volatilität, Volumen, Rendite & Risiko |
| Fundamental | Geschäft, Kapital & Bilanz, Bewertung, Meldungen, Innerer Wert |
| Sentiment | Analysten, Ergebnisse & Erwartungen, Eigentümer & Insider, Optionen |
| Märkte | nur im Live-Modus: Weltindizes, Sektoren, Anlageklassen und Indexdetail |
| Handbuch | Definition, Formel und Umsetzung jeder Kennzahl |

## Startseite vor dem Login

Ohne Anmeldung zeigt die Live-App **Märkte im Überblick**; rechts oben führt
**Login** zum Google-Login mit Besitzerprüfung. Die Seite enthält eine
**Börsenuhr** (Tokio, Hongkong, Frankfurt, London, New York mit Status offen,
Mittagspause oder geschlossen), darunter **Nächste Termine USA & Europa**
(Zinsentscheide von Fed und EZB, Inflation, Arbeitsmarkt und Konjunktur mit Datum,
Uhrzeit und Vorwert, siehe [Wirtschaftstermine](docs/ECONOMIC_CALENDAR.md)), die **Marktbreite** (Werte im Plus, stärkster und
schwächster Wert), eine kleine **Treemap** mit gleich großen Kacheln für
**Weltindizes** (15 Indizes, gruppiert nach Europa, Amerika und Asien),
**Branchen USA** (Select Sector SPDR) und **Branchen Europa** (iShares STOXX Europe 600)
im Zeitraum Heute, Woche, Monat oder Jahr sowie Verlaufskacheln für **DAX, S&P 500,
EUR/USD, Gold, Brent und Bitcoin**. Jede Kachel zeigt den Tagestrend als Pfeil, darunter
die Entwicklung über ein Jahr und die Jahreskurve; bei Devisen, Rohstoffen und Bitcoin
wird der Jahreswert aus den Tagesschlusskursen berechnet.
Branchen-ETFs dienen als Näherung, weil Yahoo die Sektorindizes nicht verlässlich
führt. Die Symbolliste steht fest im Code (`market_overview.py`); die Seite liest
keine Secrets, kein Sheet und keine Depotdaten. Kurse kommen von Yahoo Finance und
werden für alle Besucher bis zu 15 Minuten gemeinsam zwischengespeichert.
Ein Klick auf eine Indexkachel (DAX, MDAX, Euro Stoxx 50, CAC 40, SMI, S&P 500,
Nasdaq 100, Dow Jones, Nikkei 225, Hang Seng, Nifty 50) oder die Auswahl **Index öffnen**
unter der Treemap zeigt dessen bis zu **50 größte Unternehmen** (nach Marktkapitalisierung
am Stand-Datum) mit dem **Indexstand** samt Veränderung im gewählten Zeitraum und
Jahreskurve, Kennzahlen, Treemap nach Marktkapitalisierung und Liste. Die Auswahl **Index**
im Detail wechselt zu einem anderen Index; **← Zurück zur Übersicht** und die Pfadzeile
führen zurück, der URL-Parameter `?index=DAX` hält die Ansicht. Fehlt der Indexstand,
entfällt nur diese Kachel. Die Zusammensetzung
steht fest in `index_members.csv` (Wikipedia, Stand 14.11.2026); nach
Indexanpassungen erzeugt `uv run --locked --with lxml python scripts/build_index_members.py`
die Datei neu, lässt Ticker weg, die die App nicht bepreisen kann (Börse nicht
angebunden, z. B. Brüssel und Helsinki, oder Symbolformat wie `M&M.NS`), prüft jeden
übrigen Ticker einmal bei Yahoo und behält je Index die 50 größten. So lädt ein Klick
höchstens 50 Unternehmen statt bis zu 500, was das Anfragelimit schont, das auch das
Depot auf demselben Server träfe. Abgerufen wird erst beim Klick, höchstens sechs
Anfragen parallel und ein Index zur Zeit. Kennung und Marktkapitalisierung werden
pro Tag zwischengespeichert, aber nur nach bestandener Prüfung; Kurse während der
Handelszeit 15 Minuten, bei geschlossener Börse bis zur nächsten Sitzung. FTSE 100,
STOXX Europe 600, Russell 2000 und KOSPI haben keine Einzelwerte (London nicht
angebunden bzw. keine freie Liste). Ein Klick auf eine Region zoomt hinein, die
Pfadzeile zoomt wieder heraus. Indizes
und ETFs nutzen dieselben Börsenkalender und dieselbe Kursperioden-Logik wie die
Watchlist; Werte bleiben in Indexpunkten bzw. Handelswährung. Nach dem Login steht
derselbe Inhalt als Bereich **Märkte** zur Verfügung (nicht im Demo-Modus, der nur
synthetische Daten zeigt).

## Technik, Fundamental und Sentiment

Die Ansichten **Technik**, **Fundamental** und **Sentiment** zeigen 39 Themen in Streamlit:
die 29 Themen der Financial-Pipeline-V4, neun eigene Technik-Themen und **Meldungen (SEC)**.
Die Signalkarte ergänzt Trend, Momentum, Volatilität und Volumen. Fundamental und Sentiment
zeigen Geschäftszahlen, Kapitalqualität, Bewertung, SEC-Meldungen, Analystenerwartungen und Optionen.
Plotly-Charts, Tabellen und CSV-Downloads ergänzen die Originalanalyse.
Beim Öffnen lädt **Microsoft** automatisch mit **Oracle, Alibaba und SAP** als
Vergleich. Unternehmen aus **Depot und Watchlist im Google Sheet** ergänzen die
Auswahl automatisch; Unternehmen und bis zu drei Vergleichsaktien lassen sich
darunter ändern. Nicht verfügbare Daten zeigen **n. v.**
oder **Noch nicht angebunden**. Technik öffnet mit **Signale**. Beim Wechsel der Ansicht
bleiben Unternehmen, Vergleiche und Einstellungen erhalten. Drei getrennte Glossare
für Kennzahlen, Diagramme und Datenquellen stehen am Seitenende.
Die gemeinsame dunkle CI gilt auch für die Treemap.
[Bedienung, Herkunft und Datenregeln](docs/EXPLORATION.md) · [Glossar](docs/glossary.md).

## Indexdetail in Märkte

Die Index-Blätter im Google Sheet (DAX, MDAX, Euro Stoxx 50, STOXX Europe 600,
S&P 500, Nasdaq 100, Dow Jones, Hang Seng, Nikkei 225) liest die App nicht mehr,
im Sheet ändert sich nichts. Das Indexdetail in **Märkte** (siehe oben) zeigt den Indexstand mit Veränderung im gewählten Zeitraum und
Jahreskurve, Marktkapitalisierung, größten Gewinner und Verlierer, die Zahl der
Unternehmen sowie eine Treemap mit Hover und darunter die vollständige Liste. Der
Zeitraum wird in Depot, Watchlist und Märkte über eine Umschalter-Leiste gewählt.
**Heute, Woche, Monat und Jahr** folgen der bestehenden Kursperioden-Logik.
Kachelflächen entsprechen den verfügbaren Unternehmens-Marktkapitalisierungen,
die Farben der Kursentwicklung. Das sind **keine offiziellen Indexgewichte**.
Kapitalisierungen werden nur bei gleicher Währung summiert. Bei gemischten
Währungen oder komplett fehlenden Kapitalisierungen erscheinen gleich große
Kacheln mit entsprechendem Hinweis. Fehlende Werte bleiben **NA**, keine Nullen.
Nicht unterstützte Handelsplätze zeigen „wird noch angebunden“. Kurskalender
stehen für die deutschen und US-Handelsplätze sowie für Tokio (`JPX`), Hongkong
(`HKG`), Indien NSE (`NSI`), Korea (`KSC`), Taiwan (`TAI`), Paris (`PAR`),
Amsterdam (`AMS`), Mailand (`MIL`), Madrid (`MCE`) und Zürich (`EBS`) bereit; deren
Feiertage liefert die Bibliothek `exchange_calendars`. Reicht ihre Feiertagsliste
nicht bis heute (Indien wird jährlich nachgetragen), zeigen die Kursperioden NA, bis
die Bibliothek aktualisiert ist (`uv lock --upgrade-package exchange-calendars`).
Tokio (11:30–12:30) und Hongkong (12:00–13:00) haben eine Mittagspause: Dann gilt
die Börse nicht als geöffnet, „Heute“ zeigt aber weiter den letzten Kurs des Vormittags.
Kursentwicklungen gelten in Handelswährung, ohne Umrechnung nach EUR; Hang Seng
notiert in HKD, Nikkei 225 in JPY.
Die Indexzusammensetzung steht fest in `index_members.csv` und wird nicht automatisch ausgetauscht.

## Handbuch

Die Ansicht **Handbuch** steht neben allen anderen Ansichten, auch in der Demo. Sie
erklärt jedes Analysewerkzeug mit Definition, Formel und Umsetzung in Python samt
Datei und Zeile; Quelle ist [`handbook.md`](src/portfolio_dashboard/handbook.md).
Neben komplexen Kennzahlen öffnet ein kleines ⓘ Definition und Kernformel und springt
zum passenden Abschnitt, „Zurück“ führt in die vorherige Ansicht. Details:
[Handbuch](docs/HANDBOOK.md).

## Methodik

### 1. Bewertung in EUR

```text
Positionswert (EUR) = Stückzahl × Kurs in Handelswährung × FX-Kurs nach EUR
Depotanteil (%)     = Positionswert / Summe der bewerteten Positionswerte × 100
```

Kurse stammen von einem vom Besitzer geprüften Listing (ISIN, Handelsplatz, Währung). Kursquotierungen in Pence oder anderen Untereinheiten werden ausdrücklich normalisiert, Wechselkurse sind gerichtet. Positionen ohne gültigen Kurs oder FX-Kurs erhalten keine Kachel, bleiben aber in Tabelle und Datenstatus sichtbar. Details: [EUR-Bewertung](docs/EUR_VALUATION.md), [ADR 0007](docs/adr/0007-bewertung-und-einstand.md).

### 2. Kursentwicklung je Zeitraum

```text
Kursentwicklung (%) = (aktueller Kurs / Referenzschlusskurs − 1) × 100
```

Gerechnet wird in Handelswährung auf splitbereinigten Schlusskursen, ohne Dividenden und ohne Währungseffekte. Der Referenztag folgt dem Handelskalender des jeweiligen Börsenplatzes und berücksichtigt Zeitzonen, Feiertage und Kalendergrenzen. Details: [Kursperioden](docs/PRICE_PERIODS.md), [ADR 0006](docs/adr/0006-kursentwicklung.md).

Aus derselben Tageshistorie zeigt die Positionsübersicht technische Kennzahlen je Position: Trend, nächste Unterstützung mit Stärke (Konfluenz aus Swing-Tiefs, gleitenden Durchschnitten, Fibonacci und 52-Wochen-Tief), RSI (14) und Abstand zum 52-Wochen-Hoch. Es fallen keine zusätzlichen Kursabfragen an; die Werte sind keine Anlageempfehlung. Details: [Technische Kennzahlen](docs/TECHNICALS.md).

### 3. Persönliche Rendite seit Kauf

```text
Gewinn/Verlust (EUR) = Positionswert − verbleibender Einstand
Seit Kauf (%)        = (Positionswert / verbleibender Einstand − 1) × 100
```

Depotsummen verwenden für Wert und Einstand dieselbe Menge gültiger Positionen. Einzelrenditen werden nicht gemittelt. Realisierte Gewinne, Ausschüttungen und Steuern sind bewusst nicht enthalten. Details: [Persönliche Rendite](docs/PERSONAL_RETURNS.md).

### 4. Innerer Wert (FCFF-DCF, Rechenkern)

```text
FCFF_t  = EBIT_t × (1 − T_t) + Abschreibungen_t − Capex_t − ΔNWC_t          t = 1..5
TV_5    = FCFF_6 / (WACC − g),   FCFF_6 = NOPAT_6 × (1 − g / ROIC)
Stammaktionärswert = Σ PV(FCFF) + PV(TV) + überschüssiges Cash + nichtoperative Vermögenswerte
                     − Finanzschulden − Vorzugsansprüche − Minderheitsansprüche
Wert je Aktie = Stammaktionärswert / verwässerte Aktien
```

Drei Szenarien (vorsichtig, Basis, optimistisch) und eine WACC-/Wachstums-Sensitivitätsmatrix. Gerechnet wird mit `Decimal` ohne Zwischenrundung. Ungültige Annahmen wie `g ≥ WACC` oder ein negativer nachhaltiger Cashflow sperren das Ergebnis mit einem expliziten Grund, statt eine Zahl auszugeben. Ein dominanter Terminalwert wird gekennzeichnet. Der Vergleich mit dem Börsenkurs weist Abschlag und Abstand zum Modellwert getrennt aus. Der Bereich **Innerer Wert** unter **Fundamental** zeigt Kurs, drei Szenariowerte und beide Bezugsgrößen für Depot und Watchlist, auch Aktien ohne Bewertung mit Grund. Die Detail- und Annahmenansicht zeigt historische Geschäftszahlen mit Quelle und Periode, lässt den Besitzer die drei Szenarien, manuelle Ergänzungen und Normalisierungen mit Begründung pflegen (Vorschau bei Änderung, Speichern nur ausdrücklich, Konflikterkennung) und erklärt Rechenweg, Terminalwertanteil, Sensitivität und Zielpreis. Details: [Bewertungsübersicht](docs/VALUATION_OVERVIEW.md), [Detail- und Annahmenansicht](docs/VALUATION_DETAIL.md), [ADR 0010](docs/adr/0010-innerer-wert-fcff.md), [DCF-Rechner](docs/DCF_CALCULATION.md), [Kursvergleich](docs/PRICE_COMPARISON.md).

### 5. Datenqualität

Jede Position trägt einen Status, etwa *Kurs fehlt*, *FX-Kurs fehlt*, *Instrument nicht zugeordnet*, *Sheet-Wert, Kursstand unbekannt* oder *Historie unvollständig*. Teilabdeckung und Ersatzwerte werden direkt an der Depotsumme ausgewiesen. Erwartete Werte, Toleranzen und Rundungsregeln sind in den [fachlichen Regressionen](docs/DOMAIN_REGRESSIONS.md) festgelegt.

## Architektur und Qualitätssicherung

```mermaid
flowchart LR
    S[Google Sheet: Instrumente, Transaktionen, Kurse] --> P[Parser, Journal und FIFO]
    Q[Kursanbieter: Kurse, Historie, FX] --> C[Cache mit Zeitstempeln]
    P --> V[Bewertung und Renditen]
    C --> V
    V --> U[Streamlit: Treemap, Kennzahlen, Tabelle]
    L[Google-Login und Besitzerprüfung] --> U
```

- **Trennung von Fachlogik und Oberfläche:** Die Module unter `src/portfolio_dashboard` importieren weder Streamlit noch Datenanbieter. Ein Test prüft das in einem frischen Prozess mit gesperrtem Netzwerk.
- **Tests:** über 1.100 Pytest-Fälle, darunter Regressionstests mit festen Abnahmewerten. Netzwerkzugriffe sind in der Testumgebung gesperrt.
- **CI:** GitHub Actions führt bei jedem Pull Request gesperrte Installation (`uv.lock`), Ruff und Pytest aus.
- **Nachvollziehbare Entscheidungen:** zwölf [Architecture Decision Records](docs/adr/README.md) dokumentieren Produktumfang, Datenquellen, Rechenregeln, Zugriff und Betrieb.
- **Sicherheit:** OIDC-Login über Streamlit/Authlib. Vor jedem Datenzugriff prüft der Server erneut Issuer, Subject, Audience und Tokenlaufzeit. Secrets liegen ausschließlich in der Secret-Verwaltung des Hosts.

## Datenmodell im Google Sheet

Das Sheet wird wie eine kleine Datenbank geführt: ein Blatt pro Tabelle, Spaltennamen in Zeile 1, keine Formeln oder Summen in Eingabeblättern. Beschlossen und umgesetzt in [ADR 0012](docs/adr/0012-sheet-datenmodell.md): Die App liest `Instrumente`, `Transaktionen` und `Kurse_manuell` in einem Abruf.

```mermaid
erDiagram
    Instrumente ||--o{ Transaktionen : "isin"
    Instrumente ||--o{ Kurse_manuell : "isin"
    Instrumente ||--o| Watchlist : "isin"
    Transaktionen |o--o| Transaktionen : "bezug_txn_id (Umtausch)"

    Instrumente {
        text isin PK
        text name
        text typ "Aktie, ETF, Derivat"
        text aktienform "share oder adr"
        text anteilsklasse "nur ETF"
        text basiswert_isin "nur Derivat"
        text kategorie
        text google_symbol "nur Sheet-Formeln"
        text yahoo_symbol
        text yahoo_handelsplatz
        text waehrung
        date geprueft "setzt nur der Besitzer"
    }
    Transaktionen {
        text txn_id PK "T00001, fortlaufend"
        date datum
        text isin FK
        text art "Kauf, Sparplan, Verkauf, Einbuchung, Ausbuchung"
        decimal stueck "immer positiv"
        decimal kurs_eur
        decimal gebuehr_eur
        decimal steuern_eur
        decimal betrag_eur
        text bezug_txn_id FK
        text broker_ref UK "Auftragsnummer des Brokers"
        text notiz
    }
    Kurse_manuell {
        text isin PK, FK
        date datum PK
        decimal kurs_eur
    }
    Watchlist {
        text isin PK, FK
        text notiz
    }
```

- **Schlüssel:** Die ISIN identifiziert das Wertpapier, die `txn_id` die Transaktion. Positionen haben keine eigene ID, sie sind die Summe der Transaktionen je ISIN.
- **Abgeleitet statt gepflegt:** Stückzahl und Einstand der verbleibenden Stücke (FIFO) berechnet die App aus dem Journal; den realisierten Gewinn/Verlust rechnet das Journal mit, angezeigt wird er noch nicht. Ein Umtausch ist eine Ausbuchung plus eine verknüpfte Einbuchung, die den Einstand übernimmt.
- **Geprüfte Kurszuordnung:** Live-Kurse gibt es nur für Instrumente, bei denen der Besitzer `geprueft` gesetzt hat. Der Abgleich gegen die Antwort des Kursanbieters bleibt bestehen.
- **Ansichten:** Das bisherige Depotblatt bleibt als Formelansicht für den Menschen und wird von der App nicht gelesen. `Kurse_manuell` darf GOOGLEFINANCE-Formeln als Ersatzkurs enthalten. Die Agenten-Blätter hängen ebenfalls über die ISIN an `Instrumente`.

## Stand und Grenzen

| Bereich | Stand |
| --- | --- |
| Treemap, Kennzahlen, Filter, Tabelle, Datenstatus | umgesetzt, als Demo mit synthetischen Daten verfügbar |
| Google-Sheet-Import, Live-Kurse (yfinance), EUR-Bewertung, Renditen | umgesetzt; nur im privaten Modus mit Login |
| Login und Besitzerprüfung | umgesetzt |
| FCFF-DCF, Szenarien, Sensitivität, Kursvergleich | Rechenkern umgesetzt und getestet; Übersicht unter Fundamental › Innerer Wert und Detail- und Annahmenansicht (Editor, Rechenweg, Sensitivität) umgesetzt; echte Annahmen trägt der Besitzer bei Nutzung ein |
| Watchlist aus dem Sheet | Kursabruf, Ansicht und Heatmap umgesetzt |
| Sheet-Datenmodell mit Transaktionsjournal ([ADR 0012](docs/adr/0012-sheet-datenmodell.md)) | umgesetzt: Bestand und FIFO-Einstand aus dem Journal, Kurszuordnung aus `Instrumente` |
| Fundamentaldaten (yfinance) | Abdeckung geprüft, Abruf, Normalisierung und geschützter Cache umgesetzt; Bewertungsübersicht und Annahmenerfassung umgesetzt; dauerhafter Speicher für Szenarien im Live-Betrieb offen (Besitzerentscheidung) |

Kursdaten stammen aus `yfinance`, einer inoffiziellen Schnittstelle; Kurse können verzögert sein. Das Dashboard ist ein privates Analysewerkzeug und keine Anlageberatung.

## Schnellstart

Voraussetzungen: [uv](https://docs.astral.sh/uv/) und Python 3.12.

```bash
uv sync --locked
uv run --locked streamlit run app.py      # Demo, ohne Netzwerk, Secrets oder Login
uv run --locked ruff check .
uv run --locked pytest
```

## Weiterführende Dokumentation

- [Entwicklung, Betrieb und Konfiguration](docs/DEVELOPMENT.md): Betriebsmodi, Umgebungsvariablen, Kurszuordnung, Login, PR-Ablauf
- [Umsetzungsplan](PROJECT_PLAN.md) und [Backlog](docs/backlog/README.md)
- [Architekturentscheidungen](docs/adr/README.md)
- Datenvertrag: [Importschema](docs/DATA_SOURCE.md), [Fachmodelle](docs/DOMAIN_MODELS.md), [Sheet-Parser](docs/SHEET_PARSER.md), [Sheets-Adapter](docs/SHEETS_ADAPTER.md), [Instrumentzuordnung](docs/INSTRUMENT_MAPPING.md)
- Marktdaten und Rechenregeln: [Marktdaten](docs/MARKET_DATA.md), [EUR-Bewertung](docs/EUR_VALUATION.md), [Kursperioden](docs/PRICE_PERIODS.md), [Technische Kennzahlen](docs/TECHNICALS.md), [Persönliche Rendite](docs/PERSONAL_RETURNS.md), [Regressionen](docs/DOMAIN_REGRESSIONS.md)
- Innerer Wert: [Fundamentaldaten](docs/FUNDAMENTAL_MODELS.md), [Feldvertrag](docs/INTRINSIC_VALUE.md), [Abdeckung](docs/FUNDAMENTALS_COVERAGE.md), [Adapter und Normalisierung](docs/FUNDAMENTALS_PROVIDER.md), [SEC EDGAR](docs/FUNDAMENTALS_EDGAR.md), [Cache und Ladepfad](docs/FUNDAMENTALS_CACHE.md), [DCF-Rechner](docs/DCF_CALCULATION.md), [Kursvergleich](docs/PRICE_COMPARISON.md), [private Szenarien](docs/PRIVATE_SCENARIOS.md), [Ad-hoc-Analyse: Faktenbündel und LLM-Prüfung](docs/ADHOC_ANALYSIS.md)
- Oberfläche und Betrieb: [Handbuch und ⓘ-Hinweise](docs/HANDBOOK.md), [Treemap](docs/TREEMAP.md), [Watchlist-Ansicht](docs/WATCHLIST_VIEW.md), [Bewertungsübersicht (Fundamental › Innerer Wert)](docs/VALUATION_OVERVIEW.md), [Detail- und Annahmenansicht](docs/VALUATION_DETAIL.md), [Watchlist-Kurse](docs/WATCHLIST_QUOTES.md), [Mobile Bedienung](docs/MOBILE_ACCESSIBILITY.md), [Container](docs/CONTAINER.md), [Streamlit Community Cloud](docs/COMMUNITY_CLOUD.md)
