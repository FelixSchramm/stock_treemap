# Depot-Dashboard

**Ein privates Portfolio-Dashboard, das ein Wertpapierdepot nach Positionsgröße und Kursentwicklung als Treemap zeigt – mit nachvollziehbarer EUR-Bewertung, expliziter Datenqualität und einem geprüften FCFF-DCF-Rechenkern für den inneren Wert.**

**[Live-App öffnen](https://stocktreemap-analysis.streamlit.app/)** · Zugang nur für freigegebene Konten; der Screenshot unten zeigt den Demo-Modus mit synthetischen Beispieldaten

![Depot-Dashboard im Demo-Modus: Kennzahlen, Zeitraumwahl, Filter und Treemap](docs/images/dashboard-demo.png)

## Auf einen Blick

- **Problem:** Broker-Apps zeigen Positionen als Liste. Klumpenrisiken und die Verteilung von Gewinnen und Verlusten im Depot sind darin schwer zu erkennen.
- **Lösung:** Die Kachelfläche entspricht dem EUR-Wert der eigenen Position, die Farbe der Entwicklung im gewählten Zeitraum (Heute, Woche, Monat, Jahr, Seit Kauf). Kennzahlen, Tabelle und Datenstatus ergänzen die Karte.
- **Fachlicher Anspruch:** Jede Zahl ist auf eine dokumentierte Rechenregel zurückführbar. Fehlende Kurse, Wechselkurse oder Einstände werden nie stillschweigend zu null, sondern als „n. v.“ mit Grund ausgewiesen.
- **Technische Umsetzung:** Python 3.12, Streamlit und Plotly auf Basis eines vorab rechnenden [Pi-Backends](docs/PI_BACKEND.md), das alle Ergebnisse in einen privaten Cloudflare-R2-Bucket veröffentlicht. Die App liest ausschließlich den Snapshot (oder lokal ein Verzeichnis bzw. in der Demo den mitgelieferten synthetischen Snapshot). Die Fachlogik liegt in reinen, UI-unabhängigen Modulen und ist durch automatisierte Tests mit synthetischen Daten abgesichert.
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

## Web-App: Rendite und Risiko

Die [Web-App](docs/WEB_APP.md) zeigt denselben Snapshot wie Streamlit und zusätzlich unter **Depot**
die Bereiche **Rendite** (`#/depot/rendite`: Gesamtergebnis seit dem ersten Kauf, geld- und
zeitgewichtete Rendite, Vergleich mit fünf ETFs, Jahreswerte, Verkäufe) und **Risiko**
(`#/depot/risiko`: Klumpen, Hebelprodukte, Rückschläge, Schwankung, Haltedauer, Quartalszahlen), in der
Watchlist einen Filter „Unter Druck, nicht im Depot“. Alles berechnet der nächtliche Lauf in den
Schritten `depot-performance` und `depot-risk`; die Web-App rechnet nichts. Das optionale Sheet-Blatt
`Derivate` liefert die Hebeldaten, ohne es sind nur diese Zahlen „n. v.“.
Details: [Rendite und Risiko](docs/DEPOT_PERFORMANCE.md).

## Startseite vor dem Login

Ohne Anmeldung zeigt die Live-App die Anmeldeseite mit Google-Login und dem Hinweis „Marktdaten sind zurzeit nicht verfügbar“; sie liest vor dem Login weder Secrets noch R2 oder Yahoo Finance. Nach dem Login mit Besitzerprüfung zeigt der Bereich **Märkte** den vom Pi-Backend vorberechneten Marktstand (nicht im Demo-Modus). Der Marktstand umfasst die **Börsenuhr** (Tokio, Hongkong, Frankfurt, London, New York mit Status offen, Mittagspause oder geschlossen), **Nächste Termine USA & Europa** (siehe [Wirtschaftstermine](docs/ECONOMIC_CALENDAR.md)), die **Marktbreite**, gleich große Kacheln für **Weltindizes**, **Branchen USA** und **Branchen Europa** im Zeitraum Heute, Woche, Monat oder Jahr sowie Verlaufskacheln für **DAX, S&P 500, EUR/USD, Gold, Brent und Bitcoin**. Ein Klick auf eine Indexkachel öffnet die bis zu **50 größten Unternehmen** des Index aus `index_members.csv` (Stand 14.11.2026) mit Indexstand, Kennzahlen, Treemap nach Marktkapitalisierung und Liste; der URL-Parameter `?index=DAX` hält die Ansicht. Die Daten werden vollständig im [Pi-Backend](docs/PI_BACKEND.md) geladen und berechnet und über den Snapshot bereitgestellt.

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

## Web-App

Neben Streamlit gibt es eine Web-App für Handy (als „Depot“ auf dem Home-Bildschirm) und Desktop.
Sie läuft auf dem Pi, liest denselben Snapshot und ist ohne Login ausschließlich im Tailnet
erreichbar. Lokal mit synthetischen Daten: `uv run --locked python -m portfolio_dashboard.web --demo`.
Start, Betrieb und Fehlersuche: [Web-App](docs/WEB_APP.md).

Standardmäßig ausgeschaltet ist die **Ad-hoc-Analyse**: Sie zeigt zu einem beliebigen Aktienkürzel
datierte Fakten, eine DCF-Vorschau aus eigenen Bestätigungen und auf Wunsch die Einschätzung eines
Sprachmodells mit drei von der App gerechneten Szenarien. Alles gilt nur für die Browser-Sitzung und
wird nicht gespeichert. Mit dem optionalen Timer bearbeitet der Pi die Aufträge von selbst: Die Fakten
stehen meist nach etwa einer Minute da, die Einschätzung folgt nach der Zustimmung, höchstens fünf
am Tag. Einschalten, Grenzen und Abschalten:
[Ad-hoc-Analyse](docs/ADHOC_ANALYSIS.md#betrieb-342).

## Marktstimmung

Die Web-App zeigt am Ende von **Märkte** sechs marktweite Kennzahlen: Fear & Greed Index (0–100),
VIX (Punkte), VDAX-NEW (Punkte), High-Yield-Spread USA (%) und den Stressindex CISS der EZB für
den Euroraum und die USA (0–1). Sie sind keine Anlageberatung
und kein Handelssignal, einen Gesamtwert gibt es nicht. Streamlit zeigt sie nicht.

- **Quellen und Rechte:** Es wird nichts gescrapt. VIX und Spread kommen optional von FRED, je
  Reihe erst nach Prüfung der Nutzungsbedingungen durch den Betreiber (`DEPOT_FRED_SERIES`,
  Vorgabe aus). Fear & Greed und VDAX-NEW gibt es nur manuell. Der Stressindex kommt ohne
  Einstellung von der EZB, mit Quellenangabe.
- **Manueller Ersatz:** private JSON-Datei auf dem Pi (`DEPOT_MANUAL_SENTIMENT_PATH`). Ein
  aktueller Abrufwert geht vor, dann ein aktueller manueller, dann der jüngste gültige ältere
  Wert; sonst „n. v.“ mit Grund, nie 0.
- **Alter:** bis vier Berliner Kalendertage aktuell („Aktuell“ oder „Manuell“), ab fünf
  „Veraltet“; beim Stressindex bis 14 Tage.
- **Geprüfter Weg:** Pi-Lauf, Snapshot (mit und ohne Kennzahlen), `GET /api/markets` und Anzeige, offline
  mit synthetischen Daten; von den echten Anbietern ist nur der EZB-Abruf einmal von Hand geprüft.

Datei-Schema, Betrieb, Rollback und Prüfbefehle: [Marktstimmung](docs/MARKET_SENTIMENT.md).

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

Depotsummen verwenden für Wert und Einstand dieselbe Menge gültiger Positionen. Einzelrenditen werden nicht gemittelt. Realisierte Gewinne, Ausschüttungen und Steuern sind hier bewusst nicht enthalten; sie stehen unter [Depot › Rendite](docs/DEPOT_PERFORMANCE.md) der Web-App. Details: [Persönliche Rendite](docs/PERSONAL_RETURNS.md).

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
    S[Google Sheet: Instrumente, Transaktionen, Kurse] --> B[Pi-Backend: daily, live, poll]
    Q[Yahoo Finance & SEC EDGAR] --> B
    B --> DB[(SQLite-Hauptdatenbank)]
    DB --> R2[(Cloudflare R2: data/, inputs/, backup/)]
    R2 -->|Snapshot & Live-Daten| U[Streamlit-App]
    U -->|Aufträge & DCF-Annahmen| R2
    L[Google-Login und Besitzerprüfung] --> U
```

- **Pi-Backend → R2 → App:** Das [Pi-Backend](docs/PI_BACKEND.md) läuft auf dem Raspberry Pi (`daily`, `live`, `poll`), hält die SQLite-Hauptdatenbank und veröffentlicht versionierte Snapshots (`data/manifest.json`, `core-<sha12>.sqlite.gz`, `analysis/<key>-<sha12>.sqlite.gz`, `data/live/`) in einen privaten Cloudflare-R2-Bucket. Die Streamlit-App lädt ausschließlich diese vorberechneten Daten und legt Aufträge sowie gespeicherte DCF-Annahmen unter `inputs/` ab.
- **Betriebsmodi:**
  - `demo` (Standard): liest den mitgelieferten synthetischen Snapshot (`src/portfolio_dashboard/demo_snapshot/`), ohne Netzwerk, Secrets oder Login.
  - `local`: liest ein lokales Snapshot-Verzeichnis (`PORTFOLIO_SNAPSHOT_DIR`) auf Loopback ohne Login.
  - `production`: lädt den Snapshot nach Google-Login und serverseitiger Besitzerprüfung aus R2 (`[r2]`-Secret).
- **Protokolle und Laufstatus:** Backend-Protokolle auf dem Pi über `journalctl --user -u 'depot-*'` (`depot-daily.service`, `depot-live.service`, `depot-poll.service`, `depot-update.service`); Timer über `systemctl --user list-timers 'depot-*'`. Auftragsstatus liegt unter `data/status/<id>.json` in R2, Warnungen sendet das Backend per Telegram. Details: [Pi-Backend](docs/PI_BACKEND.md).
- **Trennung von Fachlogik und Oberfläche:** Die Fachmodule unter `src/portfolio_dashboard` importieren weder Streamlit noch Datenanbieter. Ein Test prüft das in einem frischen Prozess mit gesperrtem Netzwerk.
- **Tests und CI:** GitHub Actions führt bei jedem Pull Request gesperrte Installation (`uv.lock`), Ruff und Pytest aus. Netzwerkzugriffe sind in der Testumgebung gesperrt (`pytest-socket`).
- **Nachvollziehbare Entscheidungen:** Vierzehn [Architecture Decision Records](docs/adr/README.md) dokumentieren Produktumfang, Datenquellen, Rechenregeln, Zugriff und Betrieb (zuletzt [ADR 0014](docs/adr/0014-pi-backend-und-r2.md)).
- **Sicherheit:** OIDC-Login über Streamlit/Authlib. Vor jedem Datenzugriff prüft der Server erneut Issuer, Subject, Audience und Tokenlaufzeit. Secrets liegen ausschließlich in `~/.config/depot-backend.env` auf dem Pi bzw. in den Streamlit-Secrets.

## Datenmodell im Google Sheet

Das Sheet wird wie eine kleine Datenbank geführt: ein Blatt pro Tabelle, Spaltennamen in Zeile 1, keine Formeln oder Summen in Eingabeblättern. Beschlossen und umgesetzt in [ADR 0012](docs/adr/0012-sheet-datenmodell.md): Das Pi-Backend liest `Instrumente`, `Transaktionen` und `Kurse_manuell` in einem Abruf.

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
- **Abgeleitet statt gepflegt:** Stückzahl und Einstand der verbleibenden Stücke (FIFO) berechnet das Pi-Backend aus dem Journal; den realisierten Gewinn/Verlust zeigt die Web-App unter Depot › Rendite. Ein Umtausch ist eine Ausbuchung plus eine verknüpfte Einbuchung, die den Einstand übernimmt.
- **Optionales Blatt:** `Derivate` enthält die Hebeldaten für das Depotrisiko ([Spalten](docs/DATA_SOURCE.md#optionales-blatt-derivate)).
- **Geprüfte Kurszuordnung:** Live-Kurse gibt es nur für Instrumente, bei denen der Besitzer `geprueft` gesetzt hat. Der Abgleich gegen die Antwort des Kursanbieters bleibt bestehen.
- **Ansichten:** Das bisherige Depotblatt bleibt als Formelansicht für den Menschen und wird vom Pi-Backend nicht gelesen. `Kurse_manuell` darf GOOGLEFINANCE-Formeln als Ersatzkurs enthalten. Die Agenten-Blätter hängen ebenfalls über die ISIN an `Instrumente`.

## Stand und Grenzen

| Bereich | Stand |
| --- | --- |
| Treemap, Kennzahlen, Filter, Tabelle, Datenstatus | umgesetzt, als Demo mit synthetischen Daten verfügbar |
| Google-Sheet-Import, Live-Kurse (yfinance), EUR-Bewertung, Renditen | umgesetzt; nur im privaten Modus mit Login |
| Login und Besitzerprüfung | umgesetzt |
| FCFF-DCF, Szenarien, Sensitivität, Kursvergleich | Rechenkern umgesetzt und getestet; Übersicht unter Fundamental › Innerer Wert und Detail- und Annahmenansicht (Editor, Rechenweg, Sensitivität) umgesetzt; echte Annahmen trägt der Besitzer bei Nutzung ein |
| Watchlist aus dem Sheet | Kursabruf, Ansicht und Heatmap umgesetzt |
| Rendite und Risiko in der Web-App | umgesetzt und offline geprüft; der Abgleich der echten Werte beim Besitzer steht aus ([Checkliste](docs/DEPOT_PERFORMANCE.md#checkliste-für-den-abgleich-mit-dem-eigenen-report)) |
| Sheet-Datenmodell mit Transaktionsjournal ([ADR 0012](docs/adr/0012-sheet-datenmodell.md)) | umgesetzt: Bestand und FIFO-Einstand aus dem Journal, Kurszuordnung aus `Instrumente` |
| Fundamentaldaten (yfinance) | Abdeckung geprüft, Abruf, Normalisierung und geschützter Cache umgesetzt; Bewertungsübersicht und Annahmenerfassung umgesetzt; dauerhafte Speicherung für Szenarien im Pi-Backend umgesetzt (`inputs/assumptions/` → private Szenario-Ablage, Rückspielung über den Snapshot) |

Kursdaten stammen aus `yfinance`, einer inoffiziellen Schnittstelle; Kurse können verzögert sein. Das Dashboard ist ein privates Analysewerkzeug und keine Anlageberatung.

## Schnellstart

Voraussetzungen: [uv](https://docs.astral.sh/uv/) und Python 3.12.

```bash
uv sync --locked
uv run --locked streamlit run app.py      # Demo, ohne Netzwerk, Secrets oder Login
uv run --locked ruff check .
uv run --locked pytest                    # alle Tests, nicht auf dem Pi (Speicher reicht nicht)
```

## Weiterführende Dokumentation

- [Entwicklung, Betrieb und Konfiguration](docs/DEVELOPMENT.md): Betriebsmodi, Umgebungsvariablen, Kurszuordnung, Login, PR-Ablauf
- [Web-App](docs/WEB_APP.md) und [Rendite und Risiko](docs/DEPOT_PERFORMANCE.md): Ansichten, Rechenregeln, Kursquellen und Checkliste
- [Pi-Backend](docs/PI_BACKEND.md): Tageslauf, Live-Kurse, Aufträge, Snapshot-Export, R2-Veröffentlichung, Systemd-Betrieb und Protokolle
- [Snapshot-Quelle](docs/SNAPSHOT_SOURCE.md): wie die App den veröffentlichten Snapshot liest
- [Umsetzungsplan](PROJECT_PLAN.md) und [Backlog](docs/backlog/README.md)
- [Architekturentscheidungen](docs/adr/README.md)
- Datenvertrag: [Importschema](docs/DATA_SOURCE.md), [Fachmodelle](docs/DOMAIN_MODELS.md), [Sheet-Parser](docs/SHEET_PARSER.md), [Sheets-Adapter](docs/SHEETS_ADAPTER.md), [Instrumentzuordnung](docs/INSTRUMENT_MAPPING.md)
- Marktdaten und Rechenregeln: [Marktdaten](docs/MARKET_DATA.md), [EUR-Bewertung](docs/EUR_VALUATION.md), [Kursperioden](docs/PRICE_PERIODS.md), [Technische Kennzahlen](docs/TECHNICALS.md), [Persönliche Rendite](docs/PERSONAL_RETURNS.md), [Marktstimmung](docs/MARKET_SENTIMENT.md), [Regressionen](docs/DOMAIN_REGRESSIONS.md)
- Innerer Wert: [Fundamentaldaten](docs/FUNDAMENTAL_MODELS.md), [Feldvertrag](docs/INTRINSIC_VALUE.md), [Abdeckung](docs/FUNDAMENTALS_COVERAGE.md), [Adapter und Normalisierung](docs/FUNDAMENTALS_PROVIDER.md), [SEC EDGAR](docs/FUNDAMENTALS_EDGAR.md), [Cache und Ladepfad](docs/FUNDAMENTALS_CACHE.md), [DCF-Rechner](docs/DCF_CALCULATION.md), [Kursvergleich](docs/PRICE_COMPARISON.md), [private Szenarien](docs/PRIVATE_SCENARIOS.md), [Ad-hoc-Analyse: Faktenbündel und LLM-Prüfung](docs/ADHOC_ANALYSIS.md)
- Oberfläche und Betrieb: [Handbuch und ⓘ-Hinweise](docs/HANDBOOK.md), [Treemap](docs/TREEMAP.md), [Watchlist-Ansicht](docs/WATCHLIST_VIEW.md), [Märkte-Ansicht](docs/MARKETS_VIEW.md), [Start-Ansicht der Web-App](docs/START_VIEW.md), [Bewertungsübersicht (Fundamental › Innerer Wert)](docs/VALUATION_OVERVIEW.md), [Detail- und Annahmenansicht](docs/VALUATION_DETAIL.md), [Watchlist-Kurse](docs/WATCHLIST_QUOTES.md), [Mobile Bedienung](docs/MOBILE_ACCESSIBILITY.md), [Container](docs/CONTAINER.md), [Streamlit Community Cloud](docs/COMMUNITY_CLOUD.md)
