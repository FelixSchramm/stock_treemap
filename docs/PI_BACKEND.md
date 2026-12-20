# Pi-Backend

Der Besitzer führt den Tageslauf mit dem leseberechtigten Google-Servicekonto aus.
Der Prozess liest das Depot-Journal und bei eingerichtetem Bereich die Watchlist.
Danach aktualisiert er die Analysedaten der registrierten Unternehmen. Für die
Kursabrufe gelten dieselben Zuordnungen und Qualitätsregeln wie im Dashboard.

```sh
uv run --locked python -m portfolio_dashboard.backend daily
uv run --locked python -m portfolio_dashboard.backend daily depot-watchlist
uv run --locked python -m portfolio_dashboard.backend daily analysis-data
```

`--only <Unternehmensschlüssel>` und `--limit N` mit positivem `N` begrenzen
den Analyseabruf. Der Schritt `depot-watchlist` verarbeitet den gesamten Depot-
und Watchlist-Stand. `analysis-data` allein nutzt die vorhandene Firmenliste.
Bei einer Datenbank aus Version 1 liefert `depot-watchlist` die für den
Analyseabruf erforderlichen geprüften Kursmetadaten nach.

## Umgebung

Systemd kann die Variablen aus `~/.config/depot-backend.env` laden. Beim
manuellen Start müssen sie in der Prozessumgebung gesetzt sein. Das
Datenbankverzeichnis muss bereits existieren und dem Betreiber vorbehalten sein.

| Variable | Pflicht | Bedeutung |
|---|---|---|
| `DEPOT_DB_PATH` | Ja | Pfad zur SQLite-Hauptdatenbank, etwa `<privates Verzeichnis>/master.sqlite`. |
| `DEPOT_FETCH_PAUSE` | Nein | Sekunden zwischen einzelnen Yahoo-Abrufen im Analyseschritt. Standard ist 1. |
| `PORTFOLIO_SHEET_ID` | Ja | Kennung des Spreadsheets, etwa `<Sheet-ID>`. |
| `PORTFOLIO_SHEETS_CREDENTIALS_FILE` | Ja | Pfad zur JSON-Schlüsseldatei des leseberechtigten Servicekontos, etwa `<Pfad zur Schlüsseldatei>`. |
| `PORTFOLIO_WATCHLIST_RANGE` | Nein | A1-Bereich mit Kopfzeile, etwa `<Watchlist-Tab>!A1:J300`. Fehlt er, läuft nur das Depot. Die Bereiche der drei Journal-Tabellen sind fest vorgegeben. |
| `PORTFOLIO_PRIVATE_DATA_DIR` | Nein | Pfad zur privaten Ablage, etwa `<privates Verzeichnis>`. Für spätere Schritte vorgesehen. |
| `PORTFOLIO_FUNDAMENTALS_FILE` | Nein | Pfad zur privaten Identitätskonfiguration, etwa `<Pfad zur TOML-Datei>`. Für spätere Schritte vorgesehen. |
| `PORTFOLIO_QUOTES_TTL_SECONDS` | Nein | Abruffrist für Kurse, standardmäßig 60 Sekunden. |
| `PORTFOLIO_HOLDINGS_TTL_SECONDS` | Nein | Abruffrist für Bestände, standardmäßig 300 Sekunden. |
| `PORTFOLIO_HISTORY_TTL_SECONDS` | Nein | Abruffrist für Kurshistorien, standardmäßig 21 600 Sekunden. |
| `PORTFOLIO_FUNDAMENTALS_TTL_SECONDS` | Nein | Abruffrist für Fundamentaldaten, standardmäßig 86 400 Sekunden. Für spätere Schritte vorgesehen. |
| `PORTFOLIO_SOURCE` | Nein | Unterstützter Wert und Standard ist `google_sheets`. |
| `PORTFOLIO_PROVIDER` | Nein | Unterstützter Wert und Standard ist `yfinance`. |
| `SEC_USER_AGENT` | Nein | Kontaktkennung für SEC-Abrufe, etwa `<Name und Kontakt>`. |

Der Backend-Prozess verwendet die lokale Quellkonfiguration unabhängig von
`PORTFOLIO_MODE`. Er startet keinen Webserver. Der Tageslauf fordert frische
Daten an und berücksichtigt die Abrufpausen des Kursanbieters.

## Analyseabruf

Täglich werden die zehnjährigen Tageskurse, Stammdaten, Kursziele,
Empfehlungen, Inhaber, Insider, Optionen und Meldungen abgerufen.
Abschlüsse, Ergebnistermine, Schätzungen, Dividenden, historische
Bewertungskennzahlen und EDGAR-Fundamentaldaten kommen sonntags hinzu sowie
für die jeweilige Firma am Tag nach einem gespeicherten Ergebnistermin.
Für den Lauf zählt der Berliner Kalendertag beim Start, für den
Ergebnistermin das im Anbieterdatensatz angegebene lokale Datum.
Benchmarks und benötigte FX-Reihen werden einmal je Analyseschritt geladen.

Zwischen Unternehmen liegen mindestens zwei Sekunden. Nach Yahoo-Drosselung
wird der einzelne Abruf nach 60 Sekunden einmal wiederholt. Fünf aufeinander-
folgende Drosselungsfehler oder drei Stunden im Analyseschritt beenden die
Phase. Offene Unternehmen erhalten den Abrufstatus `rate_limited`, der Lauf
endet mit `partial`. Andere Anbieterfehler werden als `failed` mit einem
Grundcode gespeichert. Die Protokollzeile je Unternehmen nennt geladene,
übersprungene und fehlgeschlagene Datensätze.

`prices` hält die OHLCV-Tageswerte. `datasets` hält die Analysedatensätze,
einschließlich der vollständigen Kursrahmen im pandas-JSON-Format `split`
mit Indexzeitzone. Fehlgeschlagene Abrufe lassen die letzte erfolgreiche
Fassung samt Abrufzeitpunkt erhalten. `bundle_from_store` liest diesen
Stand aus SQLite für nachfolgende Berechnungen. Der Analyselauf entfernt
Abrufversuche, die bei Laufbeginn älter als 90 Tage sind.

## Ergebnisse und Laufstatus

- `results` enthält den aktuellen Stand pro Bereich (`depot` bzw. `watchlist`,
  jeweils `key=""` und `name="bundle"`). `snapshots` speichert dasselbe Bündel
  je Bereich und Kalendertag in Europe/Berlin. Ein erneuter Lauf ersetzt den
  Stand desselben Tags. Ohne konfigurierten Watchlist-Bereich entfernt der
  Tageslauf das aktuelle Watchlist-Ergebnis. Gespeicherte Tagesstände bleiben erhalten.
- `companies` enthält aktive Depot-Aktien mit geprüfter Yahoo-Zuordnung,
  Watchlist-Aktien mit bestätigtem Anbieterkurs und die Standardauswahl.
  Gemeinsame Symbole haben einen Eintrag mit den beteiligten Quellen. Bei
  gemeinsamen Symbolen hat die Depot-Zuordnung Vorrang, gefolgt von Watchlist
  und Standardauswahl. Einträge ohne aktuelle Quelle entfallen.
- `runs` dokumentiert Status, Zeitpunkte, Paketversion und gegebenenfalls
  einen Fehlertext. `ok` und `partial` liefern Exitcode 0. Bei `partial`
  bleiben Ersatzwerte und fehlende Werte mit ihren Gründen im Bündel erhalten.
  `failed` liefert Exitcode 1. Ein fehlgeschlagener Depot- oder
  Watchlist-Schritt behält den letzten gemeinsamen Stand. Bereits erfolgreich
  gespeicherte Analysedatensätze bleiben auch bei einem späteren Fehler erhalten.
- Die gemeinsame Prozesssperre liegt als `<Datenbankdatei>.lock` neben der
  Hauptdatenbank. `daily` wartet bis zu 600 Sekunden. Bei Ablauf beendet sich der
  Prozess mit Exitcode 1, bevor er die Datenbank öffnet.
