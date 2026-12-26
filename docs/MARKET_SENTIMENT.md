# Marktstimmung

Sechs marktweite Kennzahlen im Bereich [Märkte](MARKETS_VIEW.md) der Web-App
([ADR 0016](adr/0016-marktstimmung.md), Epic #129, Stressindex #412). Sie beschreiben den Markt als Ganzes und
haben nichts mit dem Tab `Sentiment` einer einzelnen Aktie zu tun.

**Stand:** Umgesetzt sind das Fachmodell (`src/portfolio_dashboard/market_sentiment.py`, #343),
das Einlesen (`src/portfolio_dashboard/market_sentiment_parsers.py`, #344), Abruf und
Speicherung (`src/portfolio_dashboard/backend/market_sentiment_fetch.py`, #345) sowie die
[Anzeige](#anzeige) in der Web-App (#346). Den ganzen Weg prüft die
[Offline-Prüfung](#offline-prüfung) (#347). Streamlit zeigt die Kennzahlen nicht.

**Keine Empfehlung:** Die Werte sind reine Information. Sie sind weder Anlageberatung noch ein
Kauf- oder Verkaufssignal; es gibt keinen Gesamtwert aus den Kennzahlen.

## Kennzahlen und Quellen

| Kennzahl (ID) | Einheit | Takt | Herkunft | Quellenangabe |
|---|---|---|---|---|
| Fear & Greed Index, USA (`fear_and_greed`) | 0–100 | täglich | nur manuell | [CNN Business](https://edition.cnn.com/markets/fear-and-greed) |
| VIX (`vix`) | Punkte | täglich | FRED-Reihe `VIXCLS` (nach Freigabe) oder manuell | [Cboe, abgerufen über FRED](https://fred.stlouisfed.org/series/VIXCLS) |
| VDAX-NEW (`vdax_new`) | Punkte | täglich | nur manuell | [STOXX](https://stoxx.com/index/DE000A0DMX99/) |
| High-Yield-Spread, USA (`high_yield_spread`) | % | täglich | FRED-Reihe `BAMLH0A0HYM2` (nach Freigabe) oder manuell | [ICE BofA (ICE Data Indices), abgerufen über FRED](https://fred.stlouisfed.org/series/BAMLH0A0HYM2) |
| Stressindex Euroraum (EZB) (`ciss_euro`) | 0–1 | Tageswerte, meist wöchentlich veröffentlicht | EZB-Reihe `CISS.D.U2.Z0Z.4F.EC.SS_CIN.IDX` oder manuell | [Quelle: EZB-Statistik (ECB statistics), New CISS](https://data.ecb.europa.eu/data/datasets/CISS/CISS.D.U2.Z0Z.4F.EC.SS_CIN.IDX) |
| Stressindex USA (EZB) (`ciss_us`) | 0–1 | Tageswerte, meist wöchentlich veröffentlicht | EZB-Reihe `CISS.D.US.Z0Z.4F.EC.SS_CIN.IDX` oder manuell | [Quelle: EZB-Statistik (ECB statistics), New CISS](https://data.ecb.europa.eu/data/datasets/CISS/CISS.D.US.Z0Z.4F.EC.SS_CIN.IDX) |

Der New CISS (Composite Indicator of Systemic Stress) der EZB misst die Anspannung an den
Finanzmärkten: 0 heißt ruhig, 1 heißt schwerer Stress. Die Zitatangabe nennt zusätzlich den
Schlüssel der Reihe.

## Nutzungsrechte

- Aus dieser Tabelle folgt kein Recht zum Scraping oder zur kommerziellen Nutzung. Die Links
  dienen der Quellenangabe.
- Fear & Greed und VDAX-NEW werden nie abgerufen. Ohne manuellen Wert steht „n. v.“ mit Grund.
- Die FRED-Abrufe sind ausgeschaltet, bis der Betreiber die Nutzungsbedingungen der jeweiligen
  Reihe geprüft und sie einzeln freigegeben hat.
- Die Bedingungen von FRED und Cboe erlauben das Speichern der Daten nicht ohne Zustimmung. Ohne
  sie bleiben die Abrufe aus, und VIX und High-Yield-Spread zeigen ohne manuellen Wert „n. v.“.
- Der Stressindex ist ohne Freigabe eingeschaltet. Nach der
  [Wiederverwendungsregel des ESZB](https://www.ecb.europa.eu/stats/ecb_statistics/governance_and_quality_framework/html/usage_policy.en.html)
  (geprüft am 2026-12-26) sind öffentliche ESZB-Statistiken frei nutzbar, wenn die Quelle genannt
  wird und die Daten samt Metadaten unverändert bleiben. Gespeichert wird der Wert genau wie
  geliefert; nur die Anzeige rundet, die Antwort der API trägt die Zahl selbst. Der Betreiber hat
  die Quelle am 2026-12-26 freigegeben.

## Alter und Status

Das Alter zählt in Berliner Kalendertagen vom Beobachtungsdatum bis heute, Wochenenden und
Feiertage eingeschlossen. Wie lange ein Wert als aktuell gilt, legt jede Kennzahl fest
(`stale_after_days`): beim Stressindex bis einschließlich 14 Tage, weil die EZB ihre Tageswerte
offenbar nur einmal je Woche veröffentlicht (beobachtet: am Montag bis zum Freitag davor), sonst
bis einschließlich vier Tage.

| Status | Bedeutung |
|---|---|
| `fresh` | innerhalb der Frist, aus dem Abruf |
| `manual_fallback` | innerhalb der Frist, manuell erfasst |
| `stale` | älter als die Frist; Datum und Herkunft (auch „manuell“) bleiben sichtbar |
| `unavailable` | kein Wert: „n. v.“ mit Grund, nie 0 |

## Auswahl zwischen Abruf und manuellem Wert

1. aktueller Wert aus dem Abruf,
2. sonst aktueller manueller Wert,
3. sonst der jüngste gültige ältere Wert mit Datum und Herkunft (bei gleichem Datum der Abruf),
4. sonst „n. v.“ mit Grund.

Keine Ersatzregel ändert ein Beobachtungsdatum. Eine Stufenbezeichnung wie „Extreme Fear“
erscheint nur, wenn der manuelle Eintrag sie mitliefert; aus dem Zahlenwert wird keine
abgeleitet.

## Anzeige

`GET /api/markets` liefert den Abschnitt `market_sentiment` (`web/views/markets.py`); die
Web-App zeigt ihn als **Marktstimmung** am Ende von [Märkte](MARKETS_VIEW.md), unabhängig von
Zeitraum und Ansicht, mit dem Hinweis „Stimmungsindikatoren sind keine Handelssignale.“. Gelesen
wird nur der Snapshot; der Browser fragt keinen Anbieter ab. Der Status wird beim Laden bestimmt.

Der Name jeder Kennzahl ist ein [antippbarer Begriff](HANDBOOK.md#begriffe-in-der-web-app), der zum Abschnitt
`#marktstimmung` des Handbuchs führt; beide Karten des Stressindex öffnen denselben Begriff. Je
Kennzahl eine Karte in der Reihenfolge der Tabelle oben, ein älterer Marktstand mit nur vier
Kennzahlen zeigt vier Karten:

| Angabe | Inhalt |
|---|---|
| Plakette | „Aktuell“, „Veraltet“, „Manuell“ oder „n. v.“; ein veralteter manueller Wert trägt „Veraltet“ und „Manuell“ |
| Wert | deutsche Schreibweise mit zwei Nachkommastellen, beim Stressindex mit drei (typische Werte liegen nahe 0,01); „n. v.“ öffnet beim Antippen den Grund |
| Einheit, Einstufung | Einstufung nur, wenn der manuelle Eintrag sie nennt |
| Datenstand | Beobachtungsdatum, getrennt vom Abruf; ohne Wert entfallen beide Zeilen |
| Abruf | Zeitpunkt in UTC, zu dem der gezeigte Wert gelesen wurde |
| Hinweis | Grund des Ausfalls, wenn ein gemerkter Wert gezeigt wird |
| Quelle | Link mit dem Namen des Servers und die Quellenangabe; bei manuellen Werten die eingetragene Adresse und ohne den Zusatz „abgerufen über FRED“. Das „Quelle:“ am Anfang der EZB-Angabe schreibt die Karte nur einmal |

Enthält der gespeicherte Marktstand keine Kennzahlen, steht statt der Karten „Der gespeicherte
Marktstand enthält noch keine Stimmungsindikatoren.“. Eine Zahl ab 10^15 wird als „n. v.“ mit
Grund gezeigt.

## Abruf und letzter gültiger Wert

Der Schritt `markets` des [Pi-Backends](PI_BACKEND.md) ermittelt alle Kennzahlen und legt
sie als `sentiment` im Marktstand ab.

Die EZB wird je Lauf genau einmal für beide Reihen gefragt, ohne Schlüssel, Konto und Einstellung,
mit 15 Sekunden Zeitlimit:
`https://data-api.ecb.europa.eu/service/data/CISS/D.U2+US.Z0Z.4F.EC.SS_CIN.IDX?lastNObservations=10&format=csvdata&detail=dataonly`

FRED und die Datei mit manuellen Werten sind ohne Konfiguration ausgeschaltet:

- `DEPOT_FRED_SERIES` nennt die freigegebenen FRED-Reihen, zum Beispiel `VIXCLS`. Jede
  freigegebene Reihe wird je Lauf einmal abgerufen, jede andere nie.
- `DEPOT_MANUAL_SENTIMENT_PATH` ist der Pfad zur Datei mit manuellen Werten.

Das Backend merkt sich je Kennzahl und Quelle den letzten gültigen Wert.

| Lage | Ergebnis |
|---|---|
| Abruf schlägt fehl oder liefert keinen gültigen Wert | letzter Wert dieser Quelle mit unverändertem Datum und dem Grund des Ausfalls |
| Datei fehlt, ist nicht lesbar oder der Eintrag ist ungültig | ebenso |
| Reihe nicht freigegeben, Pfad nicht gesetzt oder Eintrag aus der lesbaren Datei entfernt | die Quelle gilt als zurückgezogen, ihr gemerkter Wert wird gelöscht |
| eine Quelle fällt aus und die andere liefert nur einen veralteten Wert | der gewählte veraltete Wert nennt den Grund des Ausfalls |
| noch kein gültiger Wert vorhanden | „n. v.“ mit Grund |

Ein gültiger neuer Wert ersetzt den gemerkten immer, auch mit älterem Datum; so lässt sich ein
falscher manueller Eintrag berichtigen. Abgelehnte Einträge nennt das Protokoll mit Position und
Grund, ohne ihren Inhalt.

## Einlesen

Die Parser arbeiten nur auf übergebenen Dateiinhalten: kein Netz, kein Dateizugriff, Zahlen
exakt als `Decimal`. Beobachtungsdaten und `recorded_at` nach dem Berliner Tag des Abrufs werden
abgelehnt. Was abgelehnt wird, erscheint als „n. v.“ mit Grund, nie als 0.

### FRED-CSV

- Kopfzeile `DATE` oder `observation_date` und genau die erwartete Reihe (`VIXCLS` bzw.
  `BAMLH0A0HYM2`); sonst gilt die Datei als nicht lesbar.
- Zeilen mit `.` (fehlender Wert), ungültiger Zahl oder ungültigem Datum werden übersprungen.
- Es zählt die gültige Beobachtung mit dem jüngsten Datum.

### EZB-CSV

- Die Spalten `KEY`, `TIME_PERIOD` und `OBS_VALUE` werden am Namen erkannt; fehlt eine oder ist
  die Antwort keine CSV-Tabelle (etwa HTML), gilt sie für beide Reihen als nicht lesbar.
- Leere, nicht numerische, unendliche und künftige Zeilen sowie Werte außerhalb von 0 bis 1 werden
  übersprungen, nie als 0 gezeigt. Zeilen anderer Reihen zählen nicht.
- Je Reihe zählt die gültige Beobachtung mit dem jüngsten Datum. Fehlt nur eine Reihe, wird die
  andere trotzdem erneuert.

### Datei mit manuellen Werten

Eine JSON-Liste, die der Betreiber selbst pflegt. Beispiel mit erfundenen Werten:

```json
[
  {
    "indicator_id": "fear_and_greed",
    "value": 22,
    "as_of": "2026-12-23",
    "recorded_at": "2026-12-23T18:00:00+01:00",
    "source_url": "https://example.invalid/quelle",
    "label": "Extreme Fear"
  }
]
```

| Feld | Pflicht | Regel |
|---|---|---|
| `indicator_id` | ja | eine der sechs IDs aus der Tabelle oben |
| `value` | ja | endliche Zahl, auch als Text (`"18.45"`); Fear & Greed 0–100, Stressindex 0–1 |
| `as_of` | ja | Beobachtungsdatum `JJJJ-MM-TT`, nicht in der Zukunft |
| `recorded_at` | ja | Erfassungszeit nach ISO 8601 mit Zeitzone, kein künftiger Tag |
| `source_url` | ja | `https://` mit Hostnamen, ohne Zugangsdaten und Leerzeichen |
| `label` | nein | Text, wird unverändert übernommen |

- Andere oder doppelte Felder machen den Eintrag ungültig.
- Jeder Eintrag wird einzeln geprüft; ein fehlerhafter Eintrag verwirft die übrigen nicht. Die
  Position und der Grund jedes abgelehnten Eintrags werden zurückgemeldet.
- Bei mehreren gültigen Einträgen einer Kennzahl gewinnt das jüngste `as_of`, dann das jüngste
  `recorded_at`.
- Ist die Datei keine JSON-Liste, steht bei jeder Kennzahl ohne abgerufenen Wert der Grund dafür.

## Offline-Prüfung

Geprüfter Weg, nur mit synthetischen Daten: Pi-Schritt `markets` (`refresh_markets`) → SQLite
und `codec` → Snapshot-Export → `GET /api/markets` → `markets.js`.

| Fall | Erwartete Anzeige |
|---|---|
| VIX aus dem Abruf, vier Tage alt | „Aktuell“ |
| High-Yield-Spread, fünf Tage alt, letzter Abruf fehlgeschlagen | „Veraltet“, letzter Wert mit seinem Datum und dem Grund des Ausfalls |
| Fear & Greed aus der manuellen Datei | „Manuell“ mit mitgelieferter Einstufung |
| VDAX-NEW ohne Eintrag | „n. v.“ mit Grund |
| Stressindex aus der EZB, neun Tage alt | „Aktuell“, drei Nachkommastellen |
| Marktstand ohne Stimmungsindikatoren | Hinweis statt der Karten, übrige Ansicht unverändert |
| Demo-Snapshot | sechs Karten, ohne Netzwerkverbindung und bei jedem Aufruf gleich |

Wiederholen lässt sich die Prüfung ohne Zugangsdaten:

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked pytest
uv run --locked pytest tests/test_backend_markets.py tests/test_web_markets.py tests/test_web_js.py
uv run --locked python -m portfolio_dashboard.web --demo
```

`uv sync` lädt fehlende Pakete; die Tests selbst sperren IP-Verbindungen. Die Browsertests
brauchen `node` oder `bun` und werden sonst übersprungen. Die vierte Zeile führt nur die Dateien
des geprüften Wegs aus, die letzte startet die Demo unter `http://127.0.0.1:8505`.

Nicht Teil der Tests sind die echten Anbieter: Der FRED-Abruf lief nur gegen synthetische
Antworten. Der EZB-Abruf wurde am 2026-12-26 einmal von Hand geprüft: HTTP 200, beide Reihen
lesbar.

## Checkliste für den Betrieb

Alle Befehle laufen auf dem Pi. Die Variablen stehen in `~/.config/depot-backend.env` (Modus
`0600`). Vorher muss der Stand mit mindestens Snapshot-Schema 3 in der
[dort beschriebenen Reihenfolge](PI_BACKEND.md#snapshot-export) ausgerollt sein.

### Abrufe freigeben und einschalten

- [ ] Nutzungsbedingungen je Reihe auf der FRED-Seite prüfen (Links oben) und die Freigabe
  privat festhalten. Ohne Freigabe bleibt die Reihe aus.
- [ ] Nur freigegebene Reihen eintragen: `DEPOT_FRED_SERIES=VIXCLS` oder
  `DEPOT_FRED_SERIES=VIXCLS,BAMLH0A0HYM2`.
- [ ] Sofort anwenden, sonst gilt die Änderung ab dem nächsten Tageslauf. Werte mit
  Leerzeichen müssen in der Env-Datei in doppelten Anführungszeichen stehen; so lesen
  sie systemd und bash, ohne sie setzt `source` die Variable nicht:

  ```sh
  set -a && source ~/.config/depot-backend.env && set +a
  cd ~/.local/share/depot-backend/current
  uv run --frozen python -m portfolio_dashboard.backend daily markets
  uv run --frozen python -m portfolio_dashboard.backend publish
  ```

- [ ] In **Märkte** Wert, Datenstand und Quelle der Karte mit der FRED-Seite vergleichen.
- [ ] Widerruf: Reihe aus `DEPOT_FRED_SERIES` entfernen und erneut anwenden. Ihr gemerkter Wert
  wird dabei gelöscht. Die Zeile bleibt stehen (notfalls leer), sonst behält eine Shell mit
  schon geladener Env-Datei den alten Wert.

### Manuelle Werte pflegen

- [ ] Datei außerhalb des Repositorys anlegen, Modus `0600`, Aufbau wie unter
  [Datei mit manuellen Werten](#datei-mit-manuellen-werten); nur Werte eintragen, deren Nutzung
  die Quelle erlaubt.
- [ ] `DEPOT_MANUAL_SENTIMENT_PATH` auf die Datei setzen und wie oben anwenden.
- [ ] Ausgabe prüfen: Abgelehnte Einträge stehen dort mit Position (ab 0) und Grund, beim
  Tageslauf in `journalctl --user -u depot-daily.service`.
- [ ] Falschen Wert in der Datei berichtigen oder entfernen und erneut anwenden.

### Snapshot zurücksetzen

Kein Befehl spielt einen älteren Snapshot zurück. Zurück geht es über den früheren Code-Stand,
der den Marktstand neu schreibt:

- [ ] `systemctl --user disable --now depot-daily.timer`: Jeder Tageslauf rollt sonst zuerst
  wieder `origin/main` aus. Nur angehalten liefe der Timer nach einem Neustart wieder.
- [ ] Mit geladener Env-Datei im Verzeichnis `current` den früheren Commit ausrollen:
  `./scripts/backend_update.sh --ref <Commit>`, siehe
  [Geprüftes Code-Update](PI_BACKEND.md#geprüftes-code-update).
- [ ] Erneut `cd ~/.local/share/depot-backend/current`: Die Shell steht sonst noch im
  bisherigen Release und startet dessen Code.
- [ ] Sofort den vollen Tageslauf starten, denn der frühere Code liest den Marktstand mit
  Marktstimmung nicht: `uv run --frozen python -m portfolio_dashboard.backend daily` (mit
  geladener Env-Datei). Er veröffentlicht den neuen Snapshot.
- [ ] Mit `uv run --frozen python -m portfolio_dashboard.backend verify` prüfen.
- [ ] Die Ursache auf `main` zurücknehmen, erst danach
  `systemctl --user enable --now depot-daily.timer`.
