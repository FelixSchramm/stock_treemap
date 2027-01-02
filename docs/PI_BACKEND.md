# Pi-Backend

Betriebshandbuch zum [Depot-Dashboard](../README.md). Der Besitzer führt den Tageslauf mit dem leseberechtigten Google-Servicekonto aus.
Der Prozess liest das Depot-Journal und bei eingerichtetem Bereich die Watchlist.
Danach berechnet er die [Rendite](#rendite-im-tageslauf), das
[Risiko](#risiko-im-tageslauf) und die Bewertung,
aktualisiert die Analysedaten der registrierten Unternehmen, bereitet
die Marktübersicht vor, veröffentlicht den Snapshot und sichert die Hauptdatenbank.
Für die Kursabrufe gelten dieselben Zuordnungen und Qualitätsregeln wie im Dashboard.

```sh
uv run --locked python -m portfolio_dashboard.backend daily
uv run --locked python -m portfolio_dashboard.backend daily depot-watchlist
uv run --locked python -m portfolio_dashboard.backend daily depot-performance
uv run --locked python -m portfolio_dashboard.backend daily depot-risk
uv run --locked python -m portfolio_dashboard.backend daily analysis-data
uv run --locked python -m portfolio_dashboard.backend daily analysis-results
uv run --locked python -m portfolio_dashboard.backend daily markets
uv run --locked python -m portfolio_dashboard.backend fundamentals-drafts --out <Pfad>
```

`--only <Unternehmensschlüssel>` und `--limit N` mit positivem `N` begrenzen
den Analyseabruf und die Ergebnisberechnung. Der Schritt `depot-watchlist` verarbeitet den gesamten Depot- und
Watchlist-Stand. Vor dem Abruf liest er die gespeicherten abgeschlossenen
Schlusskurse (`Result("live", "", "closes")`) und ergänzt damit in
`backend/live_data.complete_history` fehlende abgeschlossene Handelstage der
Depot- und Watchlist-Historien vor Berechnung, Cache und `save_daily_closes`
(Regeln: [MARKET_DATA.md](MARKET_DATA.md#zeitpunkt-und-reguläre-sitzung)).
`save_daily_closes` aktualisiert je Listing (beim Ausfall eines Listings bleibt
sein Eintrag erhalten, bei falscher Zeitzone oder Einheit entfällt er, und
Einträge älter als 14 Tage entfallen überall). Ein Lauf schreibt bei Ergänzungen
genau eine Warnung mit Anzahlen (`Gespeicherte Schlusskurse ergänzt · Titel=<n> · Tage=<m>`),
der Laufstatus bleibt unverändert. Es gibt keine Schemaänderung; bei einer
Rückkehr zum vorherigen Code baut der nächste `daily depot-watchlist`-Lauf
`live/closes` wieder auf. `depot-performance` und
`depot-risk` führen vorher `depot-watchlist` aus, weil das Journal nicht gespeichert
wird und ihr Depotwert zum gespeicherten Depot passen muss. `analysis-data` und
`analysis-results` können mit der vorhandenen Firmenliste einzeln laufen.
Bei einer Datenbank aus Version 1 liefert `depot-watchlist` die für den
Analyseabruf erforderlichen geprüften Kursmetadaten nach.
Die einzelnen Schritte enden nach ihrer jeweiligen Berechnung. Veröffentlichung
und Sicherung gehören zum vollständigen `daily`-Lauf.

## Umgebung

Systemd kann die Variablen aus `~/.config/depot-backend.env` laden. Beim
manuellen Start müssen sie in der Prozessumgebung gesetzt sein. Das
Datenbankverzeichnis muss bereits existieren und dem Betreiber vorbehalten sein.

| Variable | Pflicht | Bedeutung |
|---|---|---|
| `DEPOT_DB_PATH` | Ja | Pfad zur SQLite-Hauptdatenbank, etwa `<privates Verzeichnis>/master.sqlite`. |
| `DEPOT_FETCH_PAUSE` | Nein | Sekunden zwischen einzelnen Yahoo-Abrufen im Analyseschritt. Standard ist 1. |
| `DEPOT_FRED_SERIES` | Nein | Freigegebene FRED-Reihen der [Marktstimmung](MARKET_SENTIMENT.md), durch Komma getrennt: `VIXCLS`, `BAMLH0A0HYM2`. Ohne Angabe findet kein Abruf statt. Erst nach Prüfung der Nutzungsbedingungen je Reihe setzen. |
| `DEPOT_MANUAL_SENTIMENT_PATH` | Nein | Pfad zur privaten JSON-Datei mit manuellen Werten der [Marktstimmung](MARKET_SENTIMENT.md#datei-mit-manuellen-werten). |
| `R2_ACCOUNT_ID` | Für `daily`, `publish`, `poll` und aktive `live`-Läufe | Cloudflare-Konto für den S3-Endpunkt `https://<R2_ACCOUNT_ID>.r2.cloudflarestorage.com`. |
| `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY` | Für `daily`, `publish`, `poll` und aktive `live`-Läufe | Zugangsdaten mit Schreib- und Leserechten für den privaten R2-Bucket. |
| `R2_BUCKET` | Für `daily`, `publish`, `poll` und aktive `live`-Läufe | Name des privaten Buckets. |
| `TELEGRAM_BOT_TOKEN` | Nein | Token des Telegram-Bots für Betriebswarnungen, etwa `<Telegram-Bot-Token>`. |
| `TELEGRAM_CHAT_ID` | Nein | Ziel-Chat für Betriebswarnungen, etwa `<Telegram-Chat-ID>`. |
| `DEPOT_SNAPSHOT_DIR` | Nein | Privates Zielverzeichnis für den lokalen Spiegel, mit `manifest.json` direkt im Verzeichnis. |
| `DEPOT_INPUTS_DIR` | Nein | Privates lokales Eingabeverzeichnis mit `requests/` für Aktualisierungsaufträge und `assumptions/` für DCF-Annahmen. Die Web-App legt ihre Aufträge hier ab und liest deren Status aus dem lokalen Spiegel (`DEPOT_SNAPSHOT_DIR`). `adhoc/` darin gehört der [Ad-hoc-Analyse](ADHOC_ANALYSIS.md#fakten-worker-340) mit dem eigenen Befehl `adhoc`. |
| `PORTFOLIO_SNAPSHOT_DIR` | Für die [Web-App](WEB_APP.md) | Snapshot-Verzeichnis, das sie liest; derselbe Pfad wie `DEPOT_SNAPSHOT_DIR`. |
| `DEPOT_WEB_HOST`, `DEPOT_WEB_PORT` | Nein | Adresse (Tailnet-Adresse des Pi, Vorgabe `127.0.0.1`) und Port (Vorgabe 8505) der [Web-App](WEB_APP.md). |
| `PORTFOLIO_SHEET_ID` | Für `google_sheets` | Kennung des Spreadsheets, etwa `<Sheet-ID>`. |
| `PORTFOLIO_SHEETS_CREDENTIALS_FILE` | Für `google_sheets` | Pfad zur JSON-Schlüsseldatei des leseberechtigten Servicekontos, etwa `<Pfad zur Schlüsseldatei>`. |
| `PORTFOLIO_WATCHLIST_RANGE` | Nein | A1-Bereich mit Kopfzeile, etwa `<Watchlist-Tab>!A1:K300`. Fehlt er, läuft nur das Depot. Die Bereiche der drei Journal-Tabellen sind fest vorgegeben. |
| `PORTFOLIO_PERFORMANCE_START` | Nein | Privates Startdatum der Renditeberechnung im Format `JJJJ-MM-TT`. Standardmäßig leer (gesamte Historie). Nach einer Änderung den Schritt `depot-performance` ausführen. |
| `PORTFOLIO_PRIVATE_DATA_DIR` | Nein | Pfad zur privaten Ablage, etwa `<privates Verzeichnis>`. Für spätere Schritte vorgesehen. |
| `PORTFOLIO_FUNDAMENTALS_FILE` | Nein | Pfad zur privaten Identitätskonfiguration, etwa `<Pfad zur TOML-Datei>`. Für spätere Schritte vorgesehen. |
| `PORTFOLIO_QUOTES_TTL_SECONDS` | Nein | Abruffrist für Kurse, standardmäßig 60 Sekunden. |
| `PORTFOLIO_HOLDINGS_TTL_SECONDS` | Nein | Abruffrist für Bestände, standardmäßig 300 Sekunden. |
| `PORTFOLIO_HISTORY_TTL_SECONDS` | Nein | Abruffrist für Kurshistorien, standardmäßig 21 600 Sekunden. |
| `PORTFOLIO_FUNDAMENTALS_TTL_SECONDS` | Nein | Abruffrist für Fundamentaldaten, standardmäßig 86 400 Sekunden. Für spätere Schritte vorgesehen. |
| `PORTFOLIO_SOURCE` | Nein | Standard ist `google_sheets`. `journal_db` erfordert `JOURNAL_DB_FILE` und liest Depot, Watchlist, Rendite, Risiko und Hebeldaten aus der [Journaldatenbank](JOURNAL_DB.md), ohne eine Google-Sitzung aufzubauen. |
| `JOURNAL_DB_FILE` | Für `journal_db` | Absoluter Pfad zur privaten [Journaldatenbank](JOURNAL_DB.md). |
| `JOURNAL_COMPARE_ENABLED` | Nein | Mit `1` vergleicht der Tageslauf nach der Veröffentlichung das Sheet mit der Journaldatenbank ([Nächtlicher Vergleich](JOURNAL_DB.md#nächtlicher-vergleich)). Standardmäßig aus. |
| `JOURNAL_SHEET_COPY_ENABLED` | Nein | Mit `1` aktualisiert die Anwendung bei aktivem `journal_db` die drei eigenen Lesereiter im Sheet ([Schreibgeschützte Kopie im Sheet](JOURNAL_DB.md#schreibgeschützte-kopie-im-sheet)). Standardmäßig aus. |
| `PORTFOLIO_PROVIDER` | Nein | Unterstützter Wert und Standard ist `yfinance`. |
| `SEC_USER_AGENT` | Nein | Kontaktkennung für SEC-Abrufe, etwa `<Name und Kontakt>`. |

Der Backend-Prozess verwendet die lokale Quellkonfiguration unabhängig von
`PORTFOLIO_MODE`. Er startet keinen Webserver. Der Tageslauf fordert frische
Daten an und berücksichtigt die Abrufpausen des Kursanbieters. Backend und
MCP-Dienst prüfen `PORTFOLIO_SOURCE` beim Start. Für `journal_db` verlangen
sie weder eine Sheet-ID noch einen Google-Schlüssel. Der MCP-Demomodus nutzt
synthetische Daten unabhängig von der eingestellten Journalquelle.

## Analyseabruf

Täglich werden die zehnjährigen Tageskurse, Stammdaten, Kursziele,
Empfehlungen, Inhaber, Insider, Optionen und Meldungen abgerufen.
Abschlüsse, Ergebnistermine, Schätzungen, Dividenden, historische
Bewertungskennzahlen und EDGAR-Fundamentaldaten kommen regulär sonntags hinzu
sowie für die jeweilige Firma am Tag nach einem gespeicherten Ergebnistermin.
An anderen Tagen wird ein solcher Wochendatensatz trotzdem nachgeholt, wenn
noch kein Abrufversuch vorliegt, der letzte Versuch mit einem vorübergehenden
Grund geendet hat (`yahoo_rate_limited`, `access_restricted`, `timeout`,
`provider_error`) oder mindestens sieben Berliner Kalendertage zurückliegt.
Dauerhafte Gründe wie `provider_empty` warten weiter auf den nächsten Sonntag,
einen Ergebnistermin oder die Sieben-Tage-Grenze.
Für den Lauf und die Sieben-Tage-Grenze zählt der Berliner Kalendertag, für
den Ergebnistermin das im Anbieterdatensatz angegebene lokale Datum.
Benchmarks und benötigte FX-Reihen werden einmal je Analyseschritt geladen.
Die ausgewählten Unternehmen werden zuerst für Depotwerte (Quelle `depot`),
dann für alle übrigen, jeweils zuerst ohne bisherigen oder mit dem ältesten
`info`-Abrufversuch und zuletzt nach Schlüssel abgerufen.

Zwischen Unternehmen liegen mindestens zwei Sekunden. Nach Yahoo-Drosselung
wird der einzelne Abruf nach 60 Sekunden einmal wiederholt. Fünf aufeinander-
folgende Drosselungsfehler oder drei Stunden im Analyseschritt beenden die
Phase. Offene Unternehmen erhalten den Abrufstatus `rate_limited`, der Lauf
endet mit `partial`. Andere Anbieterfehler werden als `failed` mit einem Grundcode gespeichert.
Fehlt ein optionaler Yahoo-Datensatz (`filings`, `actions`, `insiders`,
`recommendations`, `holders`, `major`, `targets`, `quarter_income`, `quarter_cash`,
`earnings`, `estimates`, `revenue_estimates`, `eps_trend`, `eps_revisions`) – leer oder
als HTTP 404 mit „No fundamentals data found“ –, wird er als `provider_empty` gespeichert und
in der Web-App angezeigt, macht den Lauf aber nicht zu `partial`. Ein Lauf
endet mit `partial`, wenn ein Abruf tatsächlich scheitert (z. B. HTTP 500,
Verbindungsfehler, Drosselung oder Budgetende) oder wenn `info`, `prices`,
ein Jahresabschluss oder `valuation` fehlt oder leer ist. Die Protokollzeile
je Unternehmen nennt geladene, übersprungene (einschließlich leerer optionaler
Datensätze) und fehlgeschlagene Datensätze.

`prices` hält die OHLCV-Tageswerte. `datasets` hält die Analysedatensätze,
einschließlich der vollständigen Kursrahmen im pandas-JSON-Format `split`
mit Indexzeitzone. Fehlgeschlagene Abrufe lassen die letzte erfolgreiche
Fassung samt Abrufzeitpunkt erhalten. `bundle_from_store` liest diesen
Stand aus SQLite für nachfolgende Berechnungen. Der Analyselauf entfernt
Abrufversuche, die bei Laufbeginn älter als 90 Tage sind, direkt nach dem
Analyseabruf.

### Fehlende Datensätze finden

Um ohne Code-Lektüre zu prüfen, welcher Aktie ein Datensatz fehlt und warum,
die Hauptdatenbank schreibgeschützt mit `sqlite3 -readonly "$DEPOT_DB_PATH"`
öffnen (z. B. `sqlite3 -readonly "$DEPOT_DB_PATH"` in der Shell starten und die
Abfrage ausführen):

```sql
SELECT c.key, n.name,
  (SELECT f.attempted_at || ' ' || COALESCE(f.reason,'ok') FROM fetches f
   WHERE f.key=c.key AND f.name=n.name
   ORDER BY f.attempted_at DESC LIMIT 1) AS letzter_versuch
FROM companies c
CROSS JOIN (SELECT 'info' AS name UNION SELECT 'income' UNION SELECT 'balance'
  UNION SELECT 'cash' UNION SELECT 'valuation' UNION SELECT 'earnings') n
LEFT JOIN datasets d ON d.key=c.key AND d.name=n.name
WHERE d.key IS NULL ORDER BY c.key, n.name;
```

Die Spalte `letzter_versuch` zeigt Zeitstempel und Grund des letzten Versuchs
(`ok`, falls der letzte Versuch erfolgreich war, oder `NULL` ohne bisherigen
Versuch).

| Grund | Bedeutung | Nächster Schritt |
| --- | --- | --- |
| Kein Versuch (`NULL`) | Noch kein Abrufversuch gespeichert (z. B. neue Aktie oder früherer Abbruch). | Nächsten Tageslauf abwarten; bei Bedarf `daily analysis-data --only <Schlüssel>` ausführen. |
| `yahoo_rate_limited` | Vorübergehend: Anbieter hat den Abruf gedrosselt. | Nächsten Tageslauf abwarten; Wochendatensätze werden ebenfalls nachgeholt. |
| `access_restricted` | Vorübergehend: Zugriff wurde eingeschränkt oder abgelehnt. | Nächsten Tageslauf abwarten; bei Dauerproblem Erreichbarkeit und Anbieterstatus prüfen. |
| `timeout` | Vorübergehend: Zeitüberschreitung beim Abruf. | Nächsten Tageslauf abwarten; Wochendatensätze werden ebenfalls nachgeholt. |
| `provider_error` | Vorübergehend: sonstiger Anbieter- oder Verbindungsfehler. | Nächsten Tageslauf abwarten; Wochendatensätze werden ebenfalls nachgeholt. |
| `metadata_mismatch` | Anbieter-Metadaten (Symbol, Handelsplatz, Währung oder Wertpapierart) weichen vom geprüften Listing ab. | Listing-Eintrag im Sheet (`Instrumente`) und Yahoo-Symbol prüfen. |
| `provider_empty` | Anbieter liefert für diesen Datensatz keine Daten. | Wochendatensätze warten bis Sonntag, einen gespeicherten Ergebnistermin oder die Sieben-Tage-Grenze; bei Pflichtdaten Yahoo-Symbol prüfen. |

## Kursreihen für die Rendite

`backend/performance_prices.py` liefert dem Rechenkern `performance.py` tägliche
EUR-Schlusskurse und Bruttodividenden aller je gehandelten Wertpapiere und der
fünf Vergleichs-ETFs ([ADR 0017](adr/0017-rendite-und-risiko.md)).

- `refresh_performance_prices` ruft ab und speichert je ISIN oder ETF-Symbol unter
  `name="performance_prices"` in `datasets`. Offene Positionen und ETFs werden in
  jedem Lauf vollständig geladen, für die Schwankung im [Risiko](#risiko-im-tageslauf)
  mindestens über das letzte Jahr, verkaufte Werte einmal für ihre Haltedauer und
  erneut nur, wenn sich der Zeitraum im Journal oder das Listing ändert. Es gelten
  Pause, Wiederholung und Abbruch des Analyseabrufs, aber höchstens eine Stunde.
  Ein Fehler oder eine zu früh endende Reihe behält die gespeicherte Reihe und
  ergibt `False` (Teilergebnis).
- `load_performance_prices` liest die Reihen ohne Abruf, schätzt Werte ohne
  Listing und nennt für jede fehlende Reihe einen Grund. Endet eine Reihe mehr als
  sieben Tage vor dem Stichtag oder dem Verkauf, fehlt sie ebenfalls.
- Auch im Depot zählen geprüfte US-Listings in USD (`local_source.DEPOT_VENUES`):
  Die Bewertung rechnet über `USDEUR=X` in EUR um, Kursperioden bleiben in der
  Handelswährung (USD), und ohne passenden Wechselkurs bleibt der EUR-Sheet-Wert
  („Wechselkurs fehlt“) erhalten.
- Das Protokoll nennt nur Anzahlen.

Liefert der Anbieter für ein geprüftes Listing dauerhaft nichts, etwa nach einem
Delisting, bleibt der Lauf ein Teilergebnis. Ohne Datum in `geprueft` wird der Wert
stattdessen geschätzt.

## Rendite im Tageslauf

Die Web-App zeigt das Ergebnis unter `#/depot/rendite`, das [Risiko](#risiko-im-tageslauf) unter
`#/depot/risiko`; ohne gespeicherte Zeile steht dort „noch nicht berechnet, nächster Tageslauf“.
Rechenregeln und Beispiele: [Rendite und Risiko](DEPOT_PERFORMANCE.md).

`depot-performance` folgt auf `depot-watchlist` (`backend/depot_performance.py`).
Der Schritt rechnet aus dem Journal desselben Sheet-Abrufs, den Werten des eben
gespeicherten Depot-Bundles und den Kursreihen das Ergebnis und speichert es als
`Result("depot", "", "performance")` in der Kerndatei. Der Wert des Stichtags ist
damit der Depotwert. Neben den Kennzahlen stehen darin die Namen aller gehandelten
Werte, die geschätzten Werte mit ihrem höchsten Depotanteil und der Grund je
fehlender Kursreihe. Ein Split während der Haltedauer macht alle Zahlen „n. v.“.

- Der Tageslauf ruft alle Kursreihen ab. Ein `full`-Auftrag lädt nur fehlende
  Reihen für das aktuelle Listing (und bei einem fehlenden US-Listing einmal
  `EURUSD=X`) und erneuert den letzten Punkt, damit Bestand und Rendite nach
  „Aktualisieren“ denselben Wert zeigen.
- Ist `PORTFOLIO_PERFORMANCE_START` (`JJJJ-MM-TT`) gesetzt, beginnen Kennzahlen,
  Kurven, Vergleiche, `names`, `estimated`, `largest_estimated_share_percent`
  und `missing` (außer Vergleichs-ETFs) an diesem Tag; das angewendete Datum
  steht in `DepotPerformance.start`. Nach einer Änderung den Schritt
  `depot-performance` ausführen.
- Scheitert ein Kursabruf oder der Schritt selbst, ist der Lauf ein Teilergebnis.
  Depot, weitere Schritte und Veröffentlichung laufen weiter. Kann der Schritt
  nichts speichern, bleibt das vorherige Ergebnis mit seinem Stichtag stehen.

## Risiko im Tageslauf

`depot-risk` folgt auf `depot-performance` (`backend/depot_risk.py`) und speichert
`Result("depot", "", "risk")` in der Kerndatei. Der Schritt rechnet aus dem Journal
und den Depotwerten desselben Laufs, den gespeicherten Kursreihen der Rendite und
dem optionalen Blatt [`Derivate`](DATA_SOURCE.md#optionales-blatt-derivate). Er ruft
keine Kurse ab. Regeln: [ADR 0017](adr/0017-rendite-und-risiko.md).

- **Blatt `Derivate`:** eigener Lesezugriff nach dem Depot, damit ein fehlendes Blatt
  das Depot nicht betrifft. Fehlt das Blatt, ist das kein Fehler. Sind Überschriften
  falsch oder scheitert der Abruf, ist der Lauf ein Teilergebnis. In allen drei Fällen
  sind nur die Hebelzahlen „n. v.“ mit Grund. Ungültige Zeilen betreffen nur ihr
  Produkt und stehen mit Zeilennummer in `leverage_warnings`.
- **Berichtstermine:** nächster Termin nach dem Stichtag aus den gespeicherten
  `earnings`-Daten des geprüften Listings, also vom Analyseabruf des Vortags; sonst
  „n. v.“ mit Grund.
- Scheitert der Schritt, ist der Lauf ein Teilergebnis und das vorherige Ergebnis
  bleibt mit seinem Stichtag stehen. Auch ein `full`-Auftrag führt den Schritt nach
  `depot-performance` aus und erneuert dabei auch die Watchlist-Korrelationen.

## Watchlist: Depotabgleich und Korrelation

Zwei zusätzliche Zeilen der Kerndatei für den Filter und die Spalten der
[Watchlist der Web-App](WATCHLIST_VIEW.md#web-app) (`backend/watchlist_risk.py`,
Regeln: [ADR 0017](adr/0017-rendite-und-risiko.md)). Beide rufen keine Kurse ab.

- `Result("watchlist", "", "held")`: ISINs und Yahoo-Symbole der gehaltenen Werte in
  einer Liste; ein älterer Stand nur mit Symbolen bleibt lesbar. Der Schritt
  `depot-watchlist` schreibt sie, also auch ein `full`-Auftrag.
- `Result("watchlist", "", "correlation")`: je Yahoo-Symbol die Korrelation über 49
  und 25 Wochen. `depot-risk` schreibt sie nach dem Risiko desselben Tages aus den
  Kurshistorien des Watchlist-Abrufs und den gespeicherten Wechselkursreihen. Ein
  Fehler ergibt ein Teilergebnis, das vorherige Ergebnis bleibt.

Ohne eingerichtete Watchlist entfallen beide Zeilen.

## Analyseergebnisse

`analysis-results` folgt im Tageslauf auf `analysis-data` und liest
ausschließlich die gespeicherten Datensätze. Die Tabelle `results` speichert
unter `scope="analysis"` und dem Unternehmensschlüssel diese Einträge:

- `theme:<Nummer>:<Variante>` enthält `ThemeData` als JSON-Text. Die Variante
  setzt sich aus den laut `THEME_CONTROLS` benötigten Teilen zusammen, etwa
  `EUR:total:12`. Bei `values` gehören die Fenster 6, 12, 36 und 60 Monate
  zur Variante. Bei `slice` wird einmal mit 60 Monaten gerechnet und später
  zugeschnitten. Ohne einen solchen Variantenbestandteil lautet die Variante
  `default`.
- `comparison:<EUR|USD>:<total|price>` enthält `ComparisonData` als
  JSON-Text. Aus diesen vier Varianten entstehen die Vergleichsthemen des
  einzelnen Unternehmens. Die Vergleichsdaten bleiben für die spätere
  Überlagerung mit anderen Unternehmen verfügbar.
- `signal_card` enthält `SignalCardData` als JSON-Text. `key_figures` enthält
  die vorbereiteten Kopfkennzahlen als typisierten JSON-Datensatz.

Fehlende Daten ergeben Einträge mit einem Grund. Die Ergebnisvarianten
eines Unternehmens werden gemeinsam ersetzt. Ihr `as_of` ist der Berliner
Tag des Rechenlaufs. Der Abrufstand bleibt an den Quelldatensätzen erhalten.
Der Schritt `depot-watchlist` entfernt die Analyseergebnisse ausgetragener
Unternehmen zusammen mit deren Einträgen in der Firmenliste.

## Marktübersicht

`markets` kann einzeln laufen und liest öffentliche Marktdaten. Im vollständigen
Tageslauf folgt der Schritt auf die Analyseergebnisse. Er schreibt den
gesamten Marktstand als typisiertes JSON nach `results` mit
`scope="markets"`, `key=""` und `name="bundle"`. Der Stichtag ist das
Berliner Datum beim Laufbeginn.

- Die Weltindizes, Branchen USA und Europa sowie Devisen und Rohstoffe
  enthalten Kurse, vier Zeiträume und die Marktbreite. Die Tagesschlusskurse
  bilden die Jahreskurve im Indexdetail. Die separate Kachelkurve reicht vom
  Referenzschlusskurs bis zum angezeigten Stand. Ein fehlender Kurs erhält
  `NA` mit Grund. Fehlende Zeiträume tragen ebenfalls einen Grund.
  Vor dem Abruf liest `refresh_markets` einmal die gespeicherten abgeschlossenen
  Schlusskurse (`Result("live", "", "closes")`) und ergänzt damit in
  `market_overview.load_quotes` und `IndexMarketData.fetch` über
  `backend/live_data.complete_listing_history` fehlende abgeschlossene
  Handelstage vor der Berechnung; danach speichert derselbe Schritt die
  ergänzten Historien in derselben Transaktion wie das Marktbündel über
  `save_listing_closes`. Lesen und Speichern laufen im Hauptthread, die
  Worker-Threads arbeiten nur im Speicher. Ausgenommen sind die vier
  rund um die Uhr gehandelten Märkte (`calendar is None`, `ASSETS`) und
  `DAILY_BAR_INDICES`: Ihre Schlusskurse werden weder ergänzt noch gespeichert.
  Bei Ergänzungen schreibt der Schritt genau eine Warnung mit Anzahlen
  (`Gespeicherte Schlusskurse ergänzt · Titel=<n> · Tage=<m>`). Eine
  Schemaänderung entsteht nicht; nach einer Rückkehr zum vorherigen Code
  baut der nächste Lauf `live/closes` wieder auf.
- Die festen Indizes enthalten jeweils bis zu 50 Mitglieder, Kennzahlen pro
  Zeitraum und Kachelgrößen. Vergleichbare Marktkapitalisierungen bestimmen
  die Fläche. Fehlt eine gemeinsame Währung, sind die Kacheln gleich groß.
- Die Börsenuhr erhält die regulären Öffnungs-, Schluss- und Pausenzeiten ab
  dem Stichtag für sieben Kalendertage. Eine belegte Schließung steht als
  `null` im Ergebnis. Unbekannte Tage fehlen. Verkürzte Sitzungen tragen ihren
  früheren Schluss wie in [PRICE_PERIODS.md](PRICE_PERIODS.md#verkürzte-handelstage).
- Der Wirtschaftskalender enthält die [Termine](ECONOMIC_CALENDAR.md) von
  7 Tagen vor bis einschließlich 28 Tage nach dem Laufbeginn, dazu je die
  nächsten zwei Fed- und EZB-Entscheide, auch wenn sie später liegen. Die Ansichten
  filtern beim Aufruf nach der aktuellen Zeit. Die Verfügbarkeit der
  Yahoo-Termine steht separat im Marktstand.
- Die [Marktstimmung](MARKET_SENTIMENT.md) enthält je Kennzahl einen Wert mit
  Datum und Herkunft oder einen Grund. Den Stressindex fragt jeder Lauf ohne
  Einstellung mit einem Aufruf bei `data-api.ecb.europa.eu` ab. Der letzte gültige Wert je Kennzahl und
  Quelle liegt in `datasets` unter `key="sentiment:<ID>"`, jeder Abrufversuch
  in `fetches`. Fällt eine eingeschaltete Quelle aus, bleibt der übrige
  Marktstand nutzbar. Trägt die gewählte Kennzahl deshalb einen Grund, endet
  der Lauf mit `partial`. Ausgeschaltete Quellen beeinflussen den Laufstatus
  nicht.

`demo_markets()` liefert dieselbe Datenstruktur für den Demo-Snapshot.
Kurse, Unternehmen und Termine für diese Ausgabe sind synthetisch.

## Live-Kurse

```sh
uv run --locked python -m portfolio_dashboard.backend live
```

Der vorgesehene Timer startet den Befehl montags bis freitags von 08:00 bis
22:15 Uhr (Europe/Berlin) alle 15 Minuten. Der Lauf richtet sich nach den
gespeicherten regulären Sitzungen und Mittagspausen. Asiatische Handelsplätze
liegen ganz oder teilweise außerhalb dieses Timerfensters und werden deshalb
nicht live aktualisiert; ihre Stände kommen aus dem Tageslauf. Bei belegter Backend-Sperre wartet der Befehl bis zu zwei Minuten; ist sie
danach noch belegt, protokolliert er eine Warnung und endet mit Status 0.
Ohne offene Sitzung endet er sofort mit Status 0. Ein aktiver Lauf hat
einschließlich Wartezeit ein Zeitlimit von vier Minuten.

Depot, Watchlist und Marktgruppen einschließlich Indexständen teilen sich den
Yahoo-Sammelabruf für offene Handelsplätze. Rund um die Uhr gehandelte
Marktsymbole werden während eines aktiven Laufs mit abgerufen und vergleichen
„Heute“ mit dem von Yahoo genannten Vortagesschluss
(`regularMarketPreviousClose`) derselben Antwort (ohne `reference_date`; fehlt
er oder ist er ungültig, steht „n. v.“ mit `missing_reference_close` ohne
Rückgriff auf den vorigen Tagesbalken). Euro Stoxx 50 und
STOXX Europe 600 folgen den Xetra-Zeiten, vergleichen „Heute“ aber weiter mit dem vorigen
Yahoo-Tagesbalken. Indexmitglieder
und Kurshistorien kommen weiterhin aus dem Tageslauf. Der Referenzschlusskurs
für „Heute“ stammt aus den gespeicherten Tagesdaten oder aus `prices`. Sein
Datum steht in Depot und Watchlist als `reference_date` neben der Veränderung.
Bei noch unvollständigem Referenzschlusskurs erscheint „Heute“ als „n. v.“.
Die Depotbewertung verwendet die zuletzt gespeicherten FX-Kurse. Fehlerhafte
oder verspätete Anbieterkurse lassen den letzten gültigen Wert samt Kurszeit
stehen. Tageswerte ohne belegte Uhrzeit behalten ihr Kursdatum, sofern es
vorliegt. Der Tageslauf räumt ältere Zeilen in `live_quotes` auf. Die
Hauptdatenbank behält die 50 jüngsten Live-Laufprotokolle.

R2 erhält unter `data/live/` je eine komprimierte JSON-Datei für `depot`,
`watchlist` und `markets` sowie zuletzt die `manifest.json`. Exakte Zahlen
stehen als Dezimaltexte in den Dateien. Die beiden jüngsten Objektgenerationen
bleiben lesbar. Ein konfigurierter lokaler Spiegel enthält dieselben Dateien
unter `DEPOT_SNAPSHOT_DIR/live/`.

Die Live-Dateien ordnen ihre Werte über Zeilennummern zu. Das Live-Manifest nennt
deshalb in `core_sha256` die Kerndatei, zu der diese Zeilen gehören; die Apps
ignorieren einen Live-Stand zu einer anderen Kerndatei. Vor dem Kursabruf vergleicht
der Lauf die gespeicherten Ergebnisse für Depot, Watchlist und Märkte mit der zuletzt
bestätigt veröffentlichten Kerndatei in `<Datenbankdatei>.snapshot`. Weichen sie ab
(etwa nach einem abgebrochenen Tageslauf oder einem einzeln gestarteten Schritt wie
`daily markets`) oder fehlt diese Datei, ruft er keine Kurse ab, lässt die
veröffentlichten Live-Dateien unverändert und endet mit `failed` und
„Keine Live-Kurse: Die gespeicherten Tagesdaten sind noch nicht veröffentlicht.“
Nach der nächsten erfolgreichen Veröffentlichung (`daily`, `publish` oder ein Auftrag)
erscheinen Live-Kurse von selbst wieder.

## Aktualisierungsaufträge

```sh
uv run --locked python -m portfolio_dashboard.backend poll
```

Ein Auftrag aus der Web-App startet `poll` sofort: Sie legt nach der Auftragsdatei die
leere Datei `poll` in `DEPOT_WAKE_DIR` ab, und `depot-poll.path` startet den Dienst, solange
es diese Datei gibt. Der Dienst löscht sie, bevor er nach Aufträgen sucht. Ein Auftrag
während eines Laufs legt sie neu an und löst danach einen weiteren Lauf aus; ein beim
Neustart des Pi wartender startet nach dem Boot. Der Timer bleibt als Reserve und holt
Aufträge aus R2 (gehostete Streamlit-App), die deshalb bis zu fünf Minuten warten.

Bei belegter Backend-Sperre wartet `poll` bis zu zwei Minuten, wenn ein lokaler Auftrag
vorliegt, etwa auf das Ende eines Live-Laufs; sonst und nach dieser Zeit endet der Befehl
mit Exitcode 0, und der Timer versucht es wieder. Er liest `inputs/requests/<uuid4>.json`
in R2 und optional `DEPOT_INPUTS_DIR/requests/<uuid4>.json`. Beide Eingänge
erwarten UTF-8-JSON mit höchstens 4 KiB und den Feldern `id`, `kind`,
`key` und `requested_at`. Die UUID4 entspricht dem Dateinamen.
`requested_at` ist ein ISO-Zeitstempel mit Zeitzone. Lokale Schreiber legen
die Dateien atomar unter dem endgültigen Namen ab.

| `kind` | `key` | Ablauf |
| --- | --- | --- |
| `full` | `null` | Depot und Watchlist, Rendite (nur fehlende Kursreihen), Risiko, Märkte, Bewertung |
| `company` | Registrierter Unternehmensschlüssel | Analysedaten und Analyseergebnisse für dieses Unternehmen |
| `valuation` | `null` | Bewertung |

Der älteste gültige Auftrag bestimmt den Lauf. Alle ausstehenden Aufträge
derselben Art mit demselben Schlüssel teilen sich einen Lauf. Danach folgt
der Snapshot-Export mit Veröffentlichung. Lokale `full`-Aufträge aus
MCP-Buchungen tragen zusätzlich `after_booking: true`. Der Poller
berücksichtigt sie erst nach einer Minute, damit der Lauf alle Buchungen
aus diesem Zeitfenster lesen kann. Der vorhandene Poll-Timer findet fällige
Aufträge. Warten noch fällige Aufträge anderer Art, startet gleich der nächste
Lauf. Dazwischen ist die Sperre frei. Pro Berliner Kalendertag starten
höchstens sechs `full`-Läufe, einschließlich fehlgeschlagener Läufe. Darüber
hinaus erhalten Aufträge `rate_limited`.

Der Status steht in R2 unter `data/status/<id>.json` und bei konfiguriertem
Spiegel unter `DEPOT_SNAPSHOT_DIR/status/<id>.json`. Die Datei enthält
`id` und `status` sowie je nach Phase `queued_at`, `started_at`, `finished_at`,
`run_id` und einen Grund in `reason`. Auf `queued` und `running` folgt
`done` oder `failed`. Ein veröffentlichter Teilstand erhält `done` mit
dem Grund aus dem Laufprotokoll. Ungültige Aufträge werden mit Grund als
`rejected` gemeldet und nach `inputs/rejected/` in R2 bzw. `rejected/`
im lokalen Eingabeverzeichnis verschoben. Bei ungültigem Dateinamen
erhalten Status und Quarantänedatei eine abgeleitete ID.

Erst nach erfolgreicher Statusmeldung entfernt `poll` den Eingabeauftrag.
Wenn die Statusmeldung ausfällt, wiederholt der nächste Aufruf die Meldung
eines abgeschlossenen Laufs. Ein unterbrochener Lauf erhält `failed`.
Statusdateien bleiben sieben Tage verfügbar. Ab 09:00 Uhr (Europe/Berlin)
prüft `poll` einmal täglich über `backend/alerts.py`, ob nach dem Vortag
(sofern dieser an `GER` oder `NYQ` ein Handelstag war) seit 23:15 Uhr ein
erfolgreicher `daily`-Lauf (`ok` oder `partial`) vorliegt. Fehlt er, sendet
das Backend die Telegram-Warnung „Depot-Daten veraltet“.

Zusätzlich verarbeitet `poll` vor der Auftragsausführung
`inputs/assumptions/<Identität>/<ISO-Zeit>.json` in R2 sowie optional unter
`DEPOT_INPUTS_DIR/assumptions/`. `<Identität>` ist der opake
Speicherschlüssel (`fundamentals_cache.store_key(subject.fetch_key)`), der
Dateiname enthält einen ISO-Zeitpunkt mit Zeitzone. Erwartet wird UTF-8-JSON
mit höchstens 64 KiB, den `scenario_codec`-Feldern `version` und `document`,
`base_revision` sowie optional einer kanonischen UUID4 `id` passend zu einem
begleitenden `valuation`-Auftrag. Nach Prüfung von Format, Identität und
`base_revision` wird die nächste Revision in der privaten Szenario-Ablage
gespeichert und anschließend eine `valuation`-Aktualisierung veröffentlicht.
Ablehnungen landen in `inputs/rejected/` bzw. `rejected/` mit Status
`rejected`, Grund und Code (`invalid`, `unknown_identity` oder `conflict`).
Bestehende Statusdateien anderer Auftragsarten oder bereits laufender bzw.
abgeschlossener Aufträge werden dabei nicht überschrieben.

## Snapshot-Export

`export --dir <Pfad>` liest ausschließlich die Hauptdatenbank (unter der
gemeinsamen Prozesssperre und im Nur-Lese-Modus) und schreibt den Snapshot in
das Zielverzeichnis. Der Befehl benötigt nur `DEPOT_DB_PATH` als
Quellkonfiguration.

- `core-<sha12>.sqlite.gz`: Firmenliste (`companies`), Ergebnisse aus den
  Bereichen `depot`, `watchlist`, `valuation` (inkl. gespeicherter Annahmen in
  den Details) und `markets`, die Analyse-Zusammenfassungen (`signal_card`,
  `key_figures`), die letzten Läufe (`runs`, letzte 50 sowie der jeweils letzte
  Lauf pro Laufart) und die Zeitpunkte der Tagesstände (`snapshots`) der letzten
  400 Tage ab dem jüngsten gespeicherten Tag einschließlich. Ihr Inhalt (`payload`)
  steht dort als `null`: Kein Leser braucht ihn, und die Kerndatei wüchse sonst mit
  jedem Tag. Die Hauptdatenbank und ihre Sicherungen behalten alle Tagesstände
  vollständig.
- `analysis/<key>-<sha12>.sqlite.gz`: Themen- (`theme:*`) und Vergleichsdaten
  (`comparison:*`) je Unternehmen. `<key>` ist das geprüfte Yahoo-Symbol mit
  Zeichen außerhalb `[A-Za-z0-9._-]` als `_`. Für registrierte Unternehmen
  ohne Analyseergebnisse ist die Ergebnistabelle leer und `as_of` ist `null`.
- `manifest.json`: enthält `snapshot_schema` (`SNAPSHOT_SCHEMA`, aktuell `5`),
  `generated_at`, `code_version` sowie pro logischer Datei Objektname
  (`object`), `sha256`, Dateigröße (`size`) und Stichtag (`as_of`).
  `generated_at` ist der jüngste Abschluss- oder Startzeitpunkt der
  exportierten Läufe oder der jüngste Schreibzeitpunkt der exportierten
  Tagesstände, je nachdem, welcher später liegt. Fehlen beide, steht dort
  `1970-01-01T00:00:00+00:00`.

Alle Dateien werden über temporäre Nachbardateien mit `fsync` und atomarem
Umbenennen geschrieben; `manifest.json` wird zuletzt geschrieben. Exakte Zahlen
(`Decimal`) bleiben als `TEXT` erhalten. Die SQLite-Dateien nutzen eine feste
Reihenfolge und `gzip` mit `mtime=0`, sodass ein unveränderter Stand identische
Objektnamen und Bytes liefert. Beim reinen Verzeichnisexport bleiben frühere
Hash-Dateien erhalten.

**Schemaregel:** Jede Änderung an den exportierten Tabellen oder Nutzdaten
(einschließlich `ThemeData`, `ComparisonData`, `MarketBundle` und der übrigen
Snapshot-Objekte) erhöht `SNAPSHOT_SCHEMA` in `portfolio_dashboard.backend.export`.
Das gilt auch für neue Grundcodes in `market_sentiment.REASON_TEXTS`, weil ältere
Leser unbekannte Codes ablehnen.

Keine neue Nummer braucht eine Änderung nur, wenn jeder Leser des aktuellen und des
vorherigen Schemas nachweislich beide Fassungen gleich versteht. Das gilt für den seit
dem 28.12.2026 leeren Inhalt der Tagesstände: Alle Leser fragen aus `snapshots` nur `day`,
`kind` und `written_at` ab. Neue und alte Leser zeigen deshalb alte und neue Dateien mit
denselben Werten, die Reihenfolge der Auslieferung ist beliebig, und nach einer Rückkehr
zum vorherigen Release schreibt der nächste Export die Inhalte wieder aus der
Hauptdatenbank in die Kerndatei. Schema bleibt 5.

**Reihenfolge bei einem neuen Schema (Leser zuerst):** Leser akzeptieren das aktuelle
und das vorherige Schema, ein alter Leser lehnt das neue ab. Für Schema 5
(ISIN der Watchlist-Einträge) gilt deshalb:

1. Zuerst die Streamlit-App mit dem neuen Code ausliefern und prüfen, dass sie den
   bisherigen Snapshot (Schema 4) weiter anzeigt. Schema 3 liest sie nicht mehr; der
   Pi muss also vorher Schema 4 veröffentlicht haben.
2. Danach auf dem Pi `./scripts/backend_update.sh` ausführen. Es veröffentlicht
   Schema 5 und startet anschließend die Web-App neu; bis dahin zeigt sie kurz
   „App und Daten passen nicht zusammen“. Ohne diesen Schritt holt der nächste
   Tageslauf um 23:15 Uhr den Stand aus `origin/main` selbst, Schritt 1 muss also
   vorher erledigt sein.
3. Mit `verify` aus dem neuen Release prüfen. Vor der ersten Veröffentlichung
   meldet es das bisherige Schema als unpassend.
4. Erst dann bei Bedarf `DEPOT_FRED_SERIES` und `DEPOT_MANUAL_SENTIMENT_PATH` setzen.

Der alte Code lehnt Schema 5 ab. Nach einer Rückkehr zum vorherigen Release
deshalb sofort `daily` ausführen, damit er den Stand neu schreibt und
veröffentlicht.

`export --demo <Pfad>` erzeugt denselben Dateisatz ohne Zugangsdaten oder
Netzwerk allein aus den synthetischen Demo-Fixtures (Depot, Rendite, Risiko, Watchlist,
Bewertung, `demo_markets()`, Analyse-Demo-Bündel für die Standardauswahl) mit
festem Zeitstempel. Der eingecheckte Stand liegt unter
`src/portfolio_dashboard/demo_snapshot/`.

```sh
uv run --locked python -m portfolio_dashboard.backend export --dir <Snapshot-Verzeichnis>
uv run --locked python -m portfolio_dashboard.backend export --demo src/portfolio_dashboard/demo_snapshot
```

## Snapshot-Prüfung

`verify` liest das Manifest eines lokalen Verzeichnisses (`--dir <Pfad>`) oder
ohne Option direkt aus R2 (`data/manifest.json`) und prüft:

- `snapshot_schema` entspricht `SNAPSHOT_SCHEMA` aus dem Code.
- `generated_at` ist ein gültiger ISO-Zeitstempel mit Zeitzone, liegt nicht in
  der Zukunft und ist jünger als 30 Stunden.
- Jedes im Manifest genannte Objekt existiert mit passender Dateigröße und
  passendem `sha256`-Hash.
- Jedes Unternehmen aus der Kerndatei (`companies` mit `yahoo_symbol`) besitzt
  eine Analysedatei im Manifest.

```sh
uv run --locked python -m portfolio_dashboard.backend verify
uv run --locked python -m portfolio_dashboard.backend verify --dir <Snapshot-Verzeichnis>
```

Der Befehl gibt eine deutsche Zusammenfassung aus und endet bei jedem Fehler
mit Exitcode `1`.

## Entwürfe für die Fundamentaldaten-Zuordnung

`fundamentals-drafts --out <Pfad>` liest die Hauptdatenbank schreibgeschützt und
erzeugt eine neue TOML-Datei (Modus `0600`) mit je einem `[[fundamental]]`-Entwurf
für aktive Depot-Aktien mit geprüftem Listing, die in `PORTFOLIO_FUNDAMENTALS_FILE`
noch fehlen. Bestehende Dateien werden nicht überschrieben; die Standardausgabe
nennt nur die Anzahl der Entwürfe. Details zu Feldern und `# TODO`-Markierungen
stehen in [FUNDAMENTALS_CACHE.md](FUNDAMENTALS_CACHE.md#entwürfe-für-die-zuordnung-erzeugen).

## Veröffentlichung und Sicherung

`uv run --locked python -m portfolio_dashboard.backend publish` wiederholt Export,
Veröffentlichung und Sicherung mit der vorhandenen Hauptdatenbank. Der Befehl
benötigt `DEPOT_DB_PATH` und die R2-Konfiguration.

Der Prozess schreibt die Snapshot-Objekte unter `data/` in den privaten Bucket
und danach `data/manifest.json`. Die Hauptdatenbank hält die beiden jüngsten
veröffentlichten Manifeste mit den ETags fest. Vor der Veröffentlichung prüft
der Prozess ETag und Größe der Objekte des letzten Manifests. Die Exportdateien
im privaten Verzeichnis `<Datenbankdatei>.snapshot` dienen zur Wiederherstellung.
Ein wiederhergestelltes Objekt erzeugt den Protokolleintrag `restored`.
Nach dem Manifestwechsel entfernt der Prozess die Snapshot-Dateien, die in
keinem der beiden Manifeste stehen. Bei gesetztem `DEPOT_SNAPSHOT_DIR` erhält
der lokale Spiegel dieselben Snapshot-Dateien. Auch dort wird das Manifest
nach den Datenobjekten atomar ersetzt.

Die tägliche Sicherung liegt unter
`~/.local/share/depot-backend/backups/master-<YYYY-MM-DD>.sqlite.gz` und in R2
unter `backup/` mit demselben Namen. Für das Datum gilt der Laufbeginn nach
Erwerb der Backend-Sperre in Europe/Berlin. Die Sicherung wird auch nach einem
Fehler bei der Snapshot-Veröffentlichung versucht.
Die komprimierte SQLite-Datei enthält die Tabellen `results` und `live_quotes`
ohne Zeilen. Beide werden in einer temporären Kopie geleert, aus der
`VACUUM INTO` die kompakte Sicherungsdatei erzeugt. Lokal bleiben die 14
neuesten Sicherungen. Ein weiterer Lauf am selben Tag verwendet die vorhandene
Datei und lädt sie bei einem fehlenden R2-Objekt erneut hoch.

Der Besitzer richtet im Cloudflare-Dashboard für `backup/master-` eine Lifecycle-Regel
zum Löschen nach 14 Tagen und eine Bucket-Lock-Regel mit 14 Tagen Mindestaufbewahrung
ein. Die Regeln gelten nur für diesen Präfix, damit der Manifestwechsel und die
Snapshot-Bereinigung unter `data/` möglich bleiben. Die Journalkopien unter
`backup/journal/` haben eine [eigene Aufbewahrung](JOURNAL_DB.md#verschlüsselte-sicherung)
und dürfen von keiner der beiden Regeln erfasst werden.
[Cloudflare-Dokumentation zu Bucket Locks](https://developers.cloudflare.com/r2/buckets/bucket-locks/)

## Ergebnisse und Laufstatus

- `results` enthält den aktuellen Stand pro Bereich (`depot` bzw. `watchlist`,
  jeweils `key=""` und `name="bundle"`). `snapshots` speichert dasselbe Bündel
  je Bereich und Kalendertag in Europe/Berlin. Ein erneuter Lauf ersetzt den
  Stand desselben Tags. Ohne konfigurierten Watchlist-Bereich entfernt der
  Tageslauf das aktuelle Watchlist-Ergebnis. Gespeicherte Tagesstände bleiben erhalten.
- `companies` enthält aktive Depot-Aktien mit geprüfter Yahoo-Zuordnung,
  Watchlist-Aktien mit bestätigtem Anbieterkurs und die Standardauswahl.
  Fehlt in der Watchlist-Zeile der Typ, übernimmt die Registrierung Typ und
  Aktienform vom eindeutigen geprüften Eintrag in `Instrumente` mit demselben
  Yahoo-Symbol, Handelsplatz und derselben Währung. ETFs, Derivate, fehlende,
  ungeprüfte oder mehrdeutige Einträge sowie abweichende Handelsplätze oder
  Währungen werden nicht registriert. Ein gesetzter Watchlist-Typ gilt weiter,
  wird aber nicht registriert, wenn er dem geprüften Eintrag widerspricht.
  Scheitert nur der Kursabruf einer bereits registrierten Watchlist-Aktie
  (ohne `metadata_mismatch`), bleiben Eintrag und gespeicherte Analyseergebnisse
  erhalten, solange Watchlist-Zeile und geprüfte Aktiengrundlage bestehen;
  entfernte Zeilen entfallen weiterhin.
  Gemeinsame Symbole haben einen Eintrag mit den beteiligten Quellen. Bei
  gemeinsamen Symbolen hat die Depot-Zuordnung Vorrang, gefolgt von Watchlist
  und Standardauswahl. Einträge ohne aktuelle Quelle entfallen.
- `runs` dokumentiert Status, Zeitpunkte, Paketversion und gegebenenfalls
  einen Fehlertext. `ok` und `partial` liefern Exitcode 0. Bei `partial`
  bleiben Ersatzwerte und fehlende Werte mit ihren Gründen im Bündel erhalten.
  `failed` liefert Exitcode 1. Ein fehlgeschlagener Depot- oder
  Watchlist-Schritt behält den letzten gemeinsamen Stand. Bereits erfolgreich
  gespeicherte Analysedatensätze bleiben auch bei einem späteren Fehler erhalten.
  Ein Fehler bei Veröffentlichung oder Sicherung beendet den Tageslauf mit
  `failed`. `publish` kann die Schritte mit den gespeicherten Daten wiederholen.
- Die gemeinsame Prozesssperre liegt als `<Datenbankdatei>.lock` neben der
  Hauptdatenbank. `daily` wartet bis zu 600 Sekunden. Bei Ablauf beendet sich der
  Prozess mit Exitcode 1, bevor er die Datenbank öffnet.

### Laufstatus im Spiegel

Ein Lauf, der vor der Veröffentlichung scheitert, erreicht die Kerndatei nicht.
Deshalb schreiben `daily`, `live` und die Aufträge von `poll` nach jedem Lauf
eine kleine Datei in `DEPOT_SNAPSHOT_DIR`, auch wenn die Veröffentlichung
fehlschlug: `run-daily.json`, `run-live.json` und `run-request.json`, jeweils
mit dem letzten Lauf dieser Art. Die Datei wird atomar ersetzt und enthält
`kind`, `status`, `started_at`, `finished_at` und in `reason` denselben festen
deutschen Text wie das Laufprotokoll (oder `null`), ohne Ausnahmetexte, Pfade
oder Schlüssel. Nach R2 gelangt sie nicht.

- Ein erfolgreicher Teillauf (`daily <Schritt>`) veröffentlicht nichts und
  schreibt keine Datei, damit er den Hinweis auf einen Fehlschlag nicht löscht.
- Ohne `DEPOT_SNAPSHOT_DIR` entsteht keine Datei. Ein Befehl, der vor dem
  Laufbeginn endet (Konfiguration, Sperre), und ein vom System abgebrochener
  Prozess schreiben ebenfalls nichts. Einen unterbrochenen Auftragslauf trägt
  der nächste `poll` nach.
- Scheitert das Schreiben, bleibt das Ergebnis des Laufs unverändert; im
  Protokoll steht „Laufstatus konnte nicht geschrieben werden.“

Die [Web-App](WEB_APP.md#fehlgeschlagene-läufe) liest diese Dateien.

### Kennzahlen für Laufzeit, Ausfälle und Wartezeit

`metrics` liest die Hauptdatenbank schreibgeschützt (`mode=ro`) ohne Prozesssperre
und fasst Läufe (`runs`) sowie Auftragswartezeiten (`request_queue`) für das
halboffene UTC-Zeitfenster `[since, until)` zusammen. Beide Parameter brauchen
einen ISO-8601-Zeitstempel mit Zeitzone (`since < until`).

```sh
uv run --locked python -m portfolio_dashboard.backend metrics \
  --since 2026-12-29T00:00:00+00:00 \
  --until 2026-12-30T00:00:00+00:00
```

Mit `--json` liefert derselbe Befehl eine maschinenlesbare Zusammenfassung mit
stabilen Feldnamen. Ein leeres Zeitfenster wird ausdrücklich gemeldet
(`"empty": true` bzw. „Keine Läufe oder Aufträge im gewählten Zeitraum.“).
Laufzeit- und Warteeinheiten sind Sekunden (`s`), Ausfallraten stehen sowohl
als Anteil (`failure_rate`) als auch als Bruch (`failure_ratio`, z. B. `1/3`).

| Kennzahl | Quelle / Zeitanker | Nenner und Abgrenzung |
| --- | --- | --- |
| `mean_runtime_s`, `max_runtime_s` | `runs` (`started_at` im Fenster) | Nur abgeschlossene Läufe (`ok`, `partial`, `failed`) mit gültigem `started_at` und `finished_at >= started_at`; `running` und ungültige Zeiten bleiben außen vor. |
| `failure_rate`, `failure_ratio` | `runs` (`started_at` im Fenster) | `failed_count / completed_count`; `partial` und `running` zählen getrennt und nicht als Ausfall. |
| `mean_total_wait_s`, `max_total_wait_s` | `request_queue` mit `runs.started_at` (Ersatzanker `queued_at`) | Nur gestartete Aufträge (`run_id IS NOT NULL`) mit bekannter gültiger Einreichungszeit `requested_at` und `runs.started_at >= requested_at`; fehlende oder ungültige Zeiten werden nie als `0 s` gewertet. |
| `mean_post_admission_wait_s`, `max_post_admission_wait_s` | `request_queue` mit `runs.started_at` (Ersatzanker `queued_at`) | Gestartete Aufträge mit gültigem `queued_at` und `runs.started_at >= queued_at`. Zwei zusammengeführte Aufträge zählen als zwei Wartezeiten und ein Lauf. |
| `rate_limited_count` | `request_queue` (`finished_at` im Fenster, Ersatzanker `queued_at`) | `run_id IS NULL AND finished_at IS NOT NULL`; nicht in `started_count` oder den Wartezeiten enthalten. |
| `pending_count` | `request_queue` (`queued_at` im Fenster, Ersatzanker `requested_at`) | `run_id IS NULL AND finished_at IS NULL`. |

Ältere Datenbanken ohne die optionale Spalte `request_queue.requested_at`
(vor Master-Schema 6) werden weiter schreibgeschützt ausgewertet; fehlende
Einreichungszeiten erscheinen unter `missing_submission_wait_count`.

Zusätzlich schreibt der Logger `portfolio_dashboard.backend.metrics` kompakte
Strukturereignisse mit dem Präfix `backend_metric`:

- `event=run_finished kind=daily|live|request status=ok|partial|failed duration_s=<s|invalid> count=1`
- `event=live_skipped kind=live reason=lock_busy wait_s=<s> count=1`
  (unterscheidet einen wegen belegter Sperre ausgelassenen Live-Lauf eindeutig
  von einem fehlgeschlagenen Lauf in `runs`; die bestehende Warnmeldung von
  `backend/live.py` bleibt erhalten)
- `event=request_started kind=full|company|valuation total_wait_s=<s>|total_wait=missing|invalid post_admission_wait_s=<s>|post_admission_wait=invalid count=1`
- `event=request_rate_limited kind=full|company|valuation count=<n>`

```sh
journalctl --user -u 'depot-*' --since '2026-12-29 00:00' --until '2026-12-30 00:00' \
  | grep 'backend_metric'
```

**Datenschutz:** Ausgaben und Ereignisse enthalten ausschließlich aggregierte
Dauern, Zähler sowie begrenzte Arten und Zustände (`other` für unbekannte
Werte). Lauf-IDs, Auftrags-IDs, Fehlertexte, Unternehmensschlüssel, Symbole,
Versionen und Dateipfade werden nicht ausgegeben.

**Aufbewahrung:** `runs` behält für `live` die letzten 50 Läufe
(`LAST_RUNS_LIMIT = 50`); `daily` und `request` werden derzeit nicht automatisch
gelöscht. `request_queue` löscht Einträge nach 7 Tagen (`poll`). Die
Protokollaufbewahrung von `backend_metric`-Zeilen richtet sich nach der
`journald`-Konfiguration des Hosts.

## Betrieb auf dem Raspberry Pi

### R2-Bucket und Zugangsdaten

Die gesamte Kommunikation zwischen Pi und App läuft über einen privaten
Cloudflare-R2-Bucket mit den drei Präfixen `data/`, `inputs/` und `backup/`.
Für die Trennung legt der Besitzer zwei getrennte API-Tokens an:

1. **Pi-Token (Backend):** Lese- und Schreibrechte für den privaten Bucket
   (schreibt `data/` und `backup/`, liest und löscht verarbeitete Aufträge in
   `inputs/`).
2. **App-Token (Streamlit / Web-App):** Leserechte für den Bucket zum Laden von
   `data/` und Schreibrechte für das Einlegen von Aufträgen und Annahmen unter
   `inputs/`.

Die Lifecycle-Regel zum Löschen nach 14 Tagen und die Bucket-Lock-Regel mit
14 Tagen Mindestaufbewahrung werden im Cloudflare-Dashboard ausschließlich für
`backup/master-` eingerichtet (siehe Abschnitt „Veröffentlichung und Sicherung“).

### Env-Vorlage

Die Laufzeitkonfiguration liegt ausschließlich auf dem Pi unter
`~/.config/depot-backend.env` mit Zugriffsrechten `0600`. Alle Werte im
folgenden Muster sind Platzhalter. Werte mit Leerzeichen brauchen doppelte
Anführungszeichen; so lesen systemd (`EnvironmentFile=`) und bash (`source`)
denselben Wert. Ohne sie setzt `source` die Variable nicht.

```dotenv
DEPOT_DB_PATH=<Pfad-zur-master.sqlite>
DEPOT_FETCH_PAUSE=<Sekunden-zwischen-Abrufen>
DEPOT_FRED_SERIES=<Optionale-freigegebene-FRED-Reihen>
DEPOT_MANUAL_SENTIMENT_PATH=<Optionaler-Pfad-zur-JSON-mit-manuellen-Werten>
R2_ACCOUNT_ID=<R2-Konto-ID>
R2_ACCESS_KEY_ID=<R2-Zugriffsschluessel-ID>
R2_SECRET_ACCESS_KEY=<R2-Geheimschluessel>
R2_BUCKET=<R2-Bucket-Name>
DEPOT_SNAPSHOT_DIR=<Optionaler-lokaler-Snapshot-Spiegel>
DEPOT_INPUTS_DIR=<Optionales-lokales-Eingabeverzeichnis>
PORTFOLIO_SNAPSHOT_DIR=<Web-App:-derselbe-Pfad-wie-DEPOT_SNAPSHOT_DIR>
DEPOT_WEB_HOST=<Web-App:-Tailnet-Adresse-des-Pi>
PORTFOLIO_SHEET_ID=<Google-Sheet-ID>
PORTFOLIO_SHEETS_CREDENTIALS_FILE=<Pfad-zur-Servicekonto-JSON>
PORTFOLIO_WATCHLIST_RANGE=<Optionaler-Watchlist-A1-Bereich>
PORTFOLIO_PERFORMANCE_START=<Optionales-Startdatum-JJJJ-MM-TT>
PORTFOLIO_PRIVATE_DATA_DIR=<Optionales-privates-Datenverzeichnis>
PORTFOLIO_FUNDAMENTALS_FILE=<Pfad-zur-Identitaets-TOML>
# Mit Leerzeichen in doppelten Anführungszeichen, etwa:
# SEC_USER_AGENT="Demo Name demo@example.invalid"
SEC_USER_AGENT=<SEC-Kontaktkennung>
TELEGRAM_BOT_TOKEN=<Telegram-Bot-Token>
TELEGRAM_CHAT_ID=<Telegram-Chat-ID>
```

### Installation und Timer

Voraussetzungen auf dem Pi sind `uv`, `git`, `linger` für den Benutzer
(`loginctl show-user "$USER" | grep Linger=yes`), ein Klon unter
`~/.local/share/depot-backend/repo` (bzw. ein initiales Release unter
`~/.local/share/depot-backend/current`) sowie die Env-Datei mit Modus `0600`.

```sh
chmod 600 ~/.config/depot-backend.env
./scripts/install_backend.sh
```

`scripts/install_backend.sh` prüft Existenz und Modus `0600` von
`~/.config/depot-backend.env`, kopiert die Units aus `deploy/systemd/` nach
`~/.config/systemd/user/`, lädt systemd neu und aktiviert Timer und Pfad-Units. Mit `--web` kommt
`depot-web.service` für die [Web-App](WEB_APP.md) hinzu, mit `--adhoc` die drei Units
für den [Ad-hoc-Lauf](ADHOC_ANALYSIS.md#betrieb-342) (beide Optionen sind kombinierbar).
Ein erneuter Aufruf bringt eine bestehende Installation auf den Stand der Units im Repo;
geänderte Timer gelten sofort. Nur die laufende Web-App braucht danach
`systemctl --user restart depot-web.service`:

- `depot-daily.timer`: täglich 23:15 Europe/Berlin (`Persistent=true`).
  `depot-daily.service` startet vorab `depot-update.service` per
  `ExecStartPre=-/usr/bin/systemctl --user start depot-update.service`, sodass
  ein fehlgeschlagenes Code-Update den Tageslauf auf der bisherigen Version
  nicht blockiert. Das Update läuft mit niedrigster Priorität (`Nice=19`,
  `IOSchedulingClass=idle`), damit die Testsuite die Apps auf dem Pi nicht bremst.
- `depot-live.timer`: montags bis freitags 08:00–22:15 Europe/Berlin alle
  15 Minuten. Asiatische Handelsplätze liegen außerhalb dieses Fensters und
  werden nicht live abgerufen.
- `depot-poll.path`: startet `depot-poll.service`, sobald die Web-App einen
  [Auftrag](#aktualisierungsaufträge) ablegt. Die Units setzen `DEPOT_WAKE_DIR` auf
  `~/.local/share/depot-backend/wake`; ohne die Variable, etwa beim Start von Hand,
  bleibt es beim Timer.
- `depot-poll.timer`: alle fünf Minuten als Reserve.
- `depot-adhoc.path` und `depot-adhoc.timer` (nur mit `--adhoc`): ebenso; starten
  `depot-adhoc.service` mit `TimeoutStartSec=5400` und eigenen Sperren unter
  `DEPOT_INPUTS_DIR/adhoc/`, sodass `poll` nicht blockiert wird.

Alle Services setzen `EnvironmentFile=%h/.config/depot-backend.env`,
`UMask=0077` und `WorkingDirectory=%h/.local/share/depot-backend/current`.
Allein `depot-adhoc.service` lädt zusätzlich optional
`EnvironmentFile=-%h/.config/claude-token.env` für `CLAUDE_CODE_OAUTH_TOKEN`; die Datei
muss Modus `0600` haben (`chmod 600 ~/.config/claude-token.env`). Prüfen und Abschalten
der optionalen Ad-hoc-Units:

```sh
systemctl --user list-timers 'depot-*'
journalctl --user -u depot-adhoc.service -n 100
systemctl --user disable --now depot-adhoc.timer depot-adhoc.path
```

Der optionale private [MCP-Dienst](MCP_SERVER.md) (nur lokal auf `127.0.0.1`,
Pfad `/mcp`) für Claude-Abfragen und Wertanalysen ist separat eingerichtet und
wird von `scripts/install_backend.sh` nicht automatisch installiert.

### Geprüftes Code-Update

```sh
./scripts/backend_update.sh [--ref <git-ref>]
```

Ohne `--ref` verwendet das Skript `origin/main`. Es holt den angegebenen
Stand nach `~/.local/share/depot-backend/releases/<sha>`, führt dort
`uv sync --frozen` und `uv run --frozen pytest -q` aus und schaltet den
Symlink `~/.local/share/depot-backend/current` erst bei grünen Tests atomar um.
Für pytest legt jeder Lauf ein eigenes Verzeichnis mit Modus `0700` direkt unter
`~/.local/share/depot-backend` an. Die Testdateien liegen damit auf dem
Datenträger außerhalb des Releases. Das Skript entfernt dieses Verzeichnis
nach erfolgreichen Tests, bei Testfehlern und beim Abbruch durch
`SIGHUP`, `SIGINT` oder `SIGTERM`.

Danach ruft es bei vorhandener Datenbank einmalig `publish` auf (Export inkl.
möglicherweise neuer `SNAPSHOT_SCHEMA`-Version, R2-Upload, Spiegel und
Sicherung). Es startet `depot-web.service` neu, falls die Unit installiert ist,
und `depot-mcp.service`, falls die Unit aktiv ist. Das gilt auch bei einem
Fehler in `publish`. Fehler beim Neustart oder bei `publish` führen zu einem
Fehlerstatus und einer Telegram-Warnung (`update_failed`). `current` zeigt
dabei weiter auf das neue Release. Nach den Dienstneustarts behält das Skript
die drei jüngsten Releases. Schlägt ein Schritt vor dem Umschalten fehl, bleibt
`current` unverändert, das unfertige Release wird entfernt und das Skript
sendet ebenfalls eine Warnung.

### Telegram-Warnungen

`src/portfolio_dashboard/backend/alerts.py` sendet deutsche Hinweise ohne
Bestände, Symbole, Beträge oder rohe Fehlertexte über `TELEGRAM_BOT_TOKEN` und
`TELEGRAM_CHAT_ID`:

- `run_failed`: fehlgeschlagener `daily`-, `live`- oder `request`-Lauf.
- `update_failed`: fehlgeschlagenes Code-Update.
- `stale_data`: ab 09:00 Uhr Europe/Berlin durch `poll`, wenn der Vortag an
  `GER` oder `NYQ` ein Handelstag war und seit 23:15 Uhr kein erfolgreicher
  `daily`-Lauf (`ok` oder `partial`) vorliegt („Depot-Daten veraltet“).
- `journal_compare_diff`: Abweichung im
  [nächtlichen Vergleich](JOURNAL_DB.md#nächtlicher-vergleich), nur mit Anzahlen und Codes.

Die Tabelle `alerts` begrenzt jede Warnungsart auf höchstens eine Nachricht pro
Berliner Kalendertag. Ohne gesetzte Zugangsdaten (oder mit Platzhaltern) bleibt
der Versand aus.

### Protokolle

```sh
journalctl --user -u 'depot-*'
journalctl --user -u depot-daily.service -n 100
journalctl --user -u depot-update.service -n 100
journalctl --user -u depot-adhoc.service -n 100
systemctl --user list-timers 'depot-*'
systemctl --user status depot-poll.path
```

Steht `depot-poll.path` auf `failed`, konnte der Dienst mehrmals schnell nacheinander nicht
starten, etwa ohne Env-Datei. Aufträge holt dann nur der Timer; nach der Behebung
`systemctl --user restart depot-poll.path` ausführen.

`daily` und `poll` blenden die Veraltungshinweise aus, die yfinance in seinem eigenen Code
auslöst (`DeprecationWarning`); alle anderen Warnungen bleiben im Protokoll, und die Testsuite
zeigt auch diese.

### Wiederherstellung aus einer Sicherung

Die täglichen Sicherungen enthalten `runs`, `companies`, `prices`, `datasets`,
`fetches`, `snapshots`, `alerts`, `request_queue` und die Publikationsstände;
`results` und `live_quotes` werden bei der Sicherung absichtlich geleert und
durch den nächsten `daily`-Lauf neu aufgebaut.

```sh
systemctl --user stop depot-daily.timer depot-live.timer depot-poll.timer depot-poll.path depot-daily.service depot-live.service depot-poll.service
umask 077
tmp_restore="$(mktemp "$(dirname "$DEPOT_DB_PATH")/.restore.XXXXXX")"
gunzip -c ~/.local/share/depot-backend/backups/master-<YYYY-MM-DD>.sqlite.gz > "$tmp_restore"
mv -f "$tmp_restore" "$DEPOT_DB_PATH"
chmod 0600 "$DEPOT_DB_PATH"
rm -f "${DEPOT_DB_PATH}-wal" "${DEPOT_DB_PATH}-shm"
systemctl --user start depot-daily.service
systemctl --user start depot-daily.timer depot-live.timer depot-poll.timer depot-poll.path
```

Liegt die Sicherung nur noch in R2, wird sie zuvor unter
`backup/master-<YYYY-MM-DD>.sqlite.gz` heruntergeladen.

#### Gemeinsame Wiederherstellung von Hauptdatenbank und privater DCF-Historie

Die automatische Tagessicherung (`master-<YYYY-MM-DD>.sqlite.gz`) umfasst
ausschließlich die Hauptdatenbank. Sie enthält **nicht** die separate private
SQLite-Ablage (`$PORTFOLIO_PRIVATE_DATA_DIR/private.sqlite3`) mit der
DCF-Szenariohistorie, manuellen Ergänzungen und den Replay-Belegen
(`scenario_request_receipts`). Ein vollständiger Wiederanlauf nach
Speicherverlust benötigt deshalb beide Artefakte aus einem zusammenpassenden
Stand.

| Artefakt | Erzeugung und Ablage | Inhalt / bewusste Lücke |
| --- | --- | --- |
| Kompakte Hauptdatenbank (`master-<YYYY-MM-DD>.sqlite.gz`) | Automatisch durch `daily` und `publish` (`backend/r2.py`), SQLite-sicher über `backup()` + `VACUUM INTO`, lokal 14 Tage (`0600`) und in R2 unter `backup/`. | Enthält `runs`, `companies`, `prices`, `datasets`, `fetches`, `snapshots`, `alerts`, `request_queue` und Publikationsstände. `results` und `live_quotes` sind absichtlich leer und werden beim nächsten `daily`-Lauf neu aufgebaut. |
| Separate private Ablage (`private.sqlite3`) | Getrennte, geschützte Sicherung durch den Besitzer (nicht automatisch in R2 `backup/`). Bei gestoppten Diensten per SQLite-Backup-API (`sqlite3 "$PORTFOLIO_PRIVATE_DATA_DIR/private.sqlite3" ".backup <ziel>"`) mit Modus `0600` anlegen. | Enthält `scenario_versions`, `scenario_request_receipts`, `fundamentals_cache` und weitere private Tabellen. **Wiederherstellungslücke:** Fehlt dieses Artefakt, sind alle DCF-Szenario-Revisionen, manuellen Ergänzungen und Replay-Belege unwiederbringlich verloren; die kompakte Hauptdatenbank ersetzt sie nicht. |

**Voraussetzungen und Schutzregeln für eine Probe (Dry-Run):**

- Alle Dienste bzw. Schreibzugriffe müssen vor dem Sichern und vor einem echten
  Zurückspielen gestoppt sein (`systemctl --user stop ...`).
- Probe immer in **leeren, neuen Verzeichnissen** (`umask 077`, Verzeichnis
  `0700`, Dateien `0600`) durchführen, damit Originale bei Fehlern unverändert
  bleiben. Keine echten Datenbanken oder Zugangsdaten in Tests, Repos, Issues
  oder PRs kopieren.
- **Nie** `PrivateDatabase.for_backend` bzw. App/Backend gegen ein leeres
  `PORTFOLIO_PRIVATE_DATA_DIR` starten, solange `private.sqlite3` noch nicht
  wiederhergestellt und geprüft ist: Fehlt die Datei, legt der Öffnungspfad
  stillschweigend eine neue, leere `private.sqlite3` an.
- `scripts/import_scenarios.py` kopiert ausschließlich Zeilen aus
  `scenario_versions` und **lässt `scenario_request_receipts` aus**. Für eine
  vollständige Wiederherstellung inklusive Replay-Zustand muss die gesamte
  `private.sqlite3` über ein SQLite-sicheres Backup zurückgespielt werden.

**Konsistenz zwischen beiden Sicherungen und Prüfschritte vor einer Umstellung:**

1. **Beide Sicherungen zum selben Zeitpunkt erstellen** (oder beide Stände mit
   demselben Sicherungsdatum/Wartungsfenster versehen), damit die
   Wiederherstellungspunkte zusammenpassen.
2. **In leere Zielverzeichnisse entpacken bzw. kopieren** (`gunzip` für die
   Hauptdatenbank, `sqlite3 ... ".backup ..."` für `private.sqlite3`, jeweils
   Modus `0600`, Elternverzeichnis `0700`).
3. **Integrität und Schema beider Kopien schreibgeschützt prüfen:**
   - Hauptdatenbank: `PRAGMA integrity_check;` liefert `ok`,
     `PRAGMA foreign_key_check;` liefert keine Zeilen; `results` und
     `live_quotes` sind erwartungsgemäß leer (`0` Zeilen), während `runs`,
     `companies`, `prices`, `datasets`, `fetches`, `snapshots`, `alerts` und
     `request_queue` befüllt sind.
   - Private Ablage: `PRAGMA integrity_check;` liefert `ok`,
     `PRAGMA foreign_key_check;` liefert keine Zeilen, `PRAGMA application_id;`
     und `PRAGMA user_version;` entsprechen der laufenden App-Version (Schema
     `4`). Fehlen oder sind Bytes beschädigt, gilt die Wiederherstellung als
     **unvollständig** – abbrechen, Originale unangetastet lassen.
4. **Wiederherstellungspunkt abgleichen:** Bekannte IDs früherer
   Annahmen-Einreichungen aus `request_queue` (`kind = 'valuation'`) gegen
   `scenario_request_receipts` in der privaten Sicherung prüfen (Hinweis: reine
   `valuation`-Aktualisierungen ohne Annahmenänderung erzeugen keinen Beleg,
   und `request_queue` löscht Einträge nach 7 Tagen). Fehlt ein erwarteter
   Beleg, ist die private Sicherung älter als die Hauptdatenbank.
5. **Wiederaufbau und Replay prüfen:** Auf den wiederhergestellten Kopien
   `depot-watchlist` und `valuation` ausführen, den Export mit `verify` prüfen
   und kontrollieren, dass der exportierte innere Wert zur wiederhergestellten
   Szenario-Revision passt. Ein wiederholtes Einreichen eines bereits
   committeten Belegs darf keine zweite Revision erzeugen (Abweichungen müssen
   mit `ScenarioConflict` abgelehnt werden).

**Reproduzierbare Offline-Probe (synthetisch, ohne Netzwerk):**

```sh
uv run --locked pytest -q tests/test_backend_r2.py tests/test_backend_verify.py
```

Die zugehörigen Tests sichern beide Datenbanken SQLite-sicher unter
isolierten `tmp_path`-Verzeichnissen (inklusive `HOME`), prüfen leere
`results`/`live_quotes` nach dem Entpacken, den Wiederaufbau mit Fake-Providern,
den Exportvergleich gegen die wiederhergestellte Revision, fehlende/beschädigte
sowie zeitlich unpassende private Sicherungen, den Replay-Schutz und die Grenze
von `scripts/import_scenarios.py`. Auf dem Pi vor Änderungen zusätzlich
`uv run --locked ruff check .` und `uv run --locked pytest -q --disable-warnings -n 3`
ausführen (jeweils nur eine Suite gleichzeitig).

### Umzug von `DEPOT_DB_PATH` auf die SSD

```sh
systemctl --user stop depot-daily.timer depot-live.timer depot-poll.timer depot-poll.path depot-daily.service depot-live.service depot-poll.service
mkdir -p <SSD-Verzeichnis>
chmod 0700 <SSD-Verzeichnis>
umask 077
python3 -c 'import sqlite3, sys; s=sqlite3.connect(sys.argv[1]); d=sqlite3.connect(sys.argv[2]); s.backup(d); d.close(); s.close()' \
  "<alter-Pfad>/master.sqlite" "<SSD-Verzeichnis>/master.sqlite"
chmod 0600 "<SSD-Verzeichnis>/master.sqlite"
# DEPOT_DB_PATH in ~/.config/depot-backend.env auf <SSD-Verzeichnis>/master.sqlite ändern
systemctl --user start depot-daily.timer depot-live.timer depot-poll.timer depot-poll.path
```

Nach einem erfolgreichen Tageslauf auf dem neuen Pfad kann die alte Datei
archiviert oder entfernt werden. Die zugehörigen Verzeichnisse
`<Datenbankdatei>.snapshot` und `<Datenbankdatei>.live` werden beim nächsten
Export und Live-Lauf am neuen Ziel automatisch neu angelegt. Bis zum ersten Export
am neuen Ziel pausieren die Live-Kurse; `publish` holt ihn sofort nach.

## Umstellung

Die Umstellung erfolgt in dieser Reihenfolge durch den Besitzer:

1. **R2 und Env-Datei einrichten:** Privaten R2-Bucket mit getrennten
   API-Tokens für Pi und App sowie Lifecycle-/Bucket-Lock-Regel für `backup/master-`
   anlegen (siehe „R2-Bucket und Zugangsdaten“). `~/.config/depot-backend.env`
   mit Modus `0600` nach der Env-Vorlage anlegen; falls bereits DCF-Szenarien
   vorliegen, vorab gemäß Abschnitt „DCF-Szenarien übernehmen“ importieren.
2. **Backend-Release holen und testen:**
   ```sh
   ./scripts/backend_update.sh --ref agents/pi-backend
   ./scripts/install_backend.sh
   ```
3. **Ersten Tageslauf ausführen:** Werte mit Leerzeichen müssen in der Env-Datei in
   doppelten Anführungszeichen stehen ([Env-Vorlage](#env-vorlage)); das gilt für
   systemd und bash.
   ```sh
   set -a && source ~/.config/depot-backend.env && set +a
   cd ~/.local/share/depot-backend/current
   uv run --frozen python -m portfolio_dashboard.backend daily
   ```
4. **Veröffentlichten Snapshot in R2 prüfen:**
   ```sh
   uv run --frozen python -m portfolio_dashboard.backend verify
   ```
   Erst fortfahren, wenn Exitcode `0` und „Snapshot-Prüfung bestanden“ erscheinen.
5. **App lokal gegen R2 starten und prüfen:** Alle Bereiche (Depot, Watchlist,
   Märkte, Technik, Fundamental, Sentiment, Innerer Wert) mit lokal gesetzten
   R2-Zugangsdaten gegen den veröffentlichten Snapshot kontrollieren.
6. **Streamlit-Secrets `[r2]` setzen:** In den Streamlit-Secrets das
   App-Token (Lesezugriff auf `data/`, Schreibzugriff auf `inputs/`) hinterlegen.
   Alle Werte im Muster sind Platzhalter:
   ```toml
   [r2]
   account_id = "<R2-Konto-ID>"
   access_key_id = "<App-Zugriffsschluessel-ID>"
   secret_access_key = "<App-Geheimschluessel>"
   bucket = "<R2-Bucket-Name>"
   ```
7. **In `main` mergen:** Erst nach erfolgreicher Prüfung in Schritt 4–6 den
   Branch `agents/pi-backend` in `main` übernehmen und den regulären Betrieb
   auf `--ref origin/main` belassen.

### DCF-Szenarien übernehmen

Der Produktionsspeicher der bisherigen Streamlit-App auf Community Cloud ist
flüchtig ([VALUATION_DETAIL.md](VALUATION_DETAIL.md)). Bestehende Szenarien
werden deshalb vor der Umstellung gesichert und in die private Ablage des Pi
(`PORTFOLIO_PRIVATE_DATA_DIR/private.sqlite3`) übernommen:

1. **Export aus der bisherigen App:**
   - Aus einer lokalen Installation: die Datei
     `<PORTFOLIO_PRIVATE_DATA_DIR>/private.sqlite3` konsistent kopieren
     (z. B. mit `sqlite3 "$PORTFOLIO_PRIVATE_DATA_DIR/private.sqlite3" ".backup /pfad/export-private.sqlite3"`).
   - Aus der laufenden Community-Cloud-Instanz: solange der Container noch läuft,
     die Datei `private.sqlite3` aus dem konfigurierten
     `PORTFOLIO_PRIVATE_DATA_DIR` über eine private Sitzung sichern; ist die
     Instanz bereits neu gestartet, existieren dort keine gespeicherten Szenarien
     mehr und sie werden nach der Umstellung im Editor neu angelegt.
2. **Import auf den Pi:** Auch hier gilt: Werte mit Leerzeichen stehen in der
   Env-Datei in doppelten Anführungszeichen ([Env-Vorlage](#env-vorlage)).
   ```sh
   set -a && source ~/.config/depot-backend.env && set +a
   chmod 600 /pfad/export-private.sqlite3
   uv run --frozen python scripts/import_scenarios.py /pfad/export-private.sqlite3
   ```
   Das Skript öffnet die Exportdatei schreibgeschützt, prüft Schema und
   Dokumente, kopiert alle fehlenden Revisionen unverändert in einer Transaktion
   und überspringt bereits identisch vorhandene Revisionen. Ein erneuter Lauf
   mit derselben Datei verändert nichts; abweichende Inhalte für eine bereits
   vorhandene Revision brechen den Import ohne Änderungen ab.
3. **Exportdatei sicher entfernen**, sobald der Import und ein anschließender
   `daily`- oder `valuation`-Lauf die übernommenen Annahmen bestätigen.
