# Marktstimmung

Vier marktweite Kennzahlen im Bereich [Märkte](MARKETS_VIEW.md) der Web-App
([ADR 0016](adr/0016-marktstimmung.md), Epic #129). Sie beschreiben den Markt als Ganzes und
haben nichts mit dem Tab `Sentiment` einer einzelnen Aktie zu tun.

**Stand:** Umgesetzt sind das Fachmodell (`src/portfolio_dashboard/market_sentiment.py`, #343),
das Einlesen (`src/portfolio_dashboard/market_sentiment_parsers.py`, #344), Abruf und
Speicherung (`src/portfolio_dashboard/backend/market_sentiment_fetch.py`, #345) sowie die
[Anzeige](#anzeige) in der Web-App (#346). Die durchgehende Offline-Prüfung folgt mit #347.
Streamlit zeigt die Kennzahlen nicht.

**Keine Empfehlung:** Die Werte sind reine Information. Sie sind weder Anlageberatung noch ein
Kauf- oder Verkaufssignal; es gibt keinen Gesamtwert aus den vier Kennzahlen.

## Kennzahlen und Quellen

| Kennzahl (ID) | Einheit | Takt | Herkunft | Quellenangabe |
|---|---|---|---|---|
| Fear & Greed Index, USA (`fear_and_greed`) | 0–100 | täglich | nur manuell | [CNN Business](https://edition.cnn.com/markets/fear-and-greed) |
| VIX (`vix`) | Punkte | täglich | FRED-Reihe `VIXCLS` (nach Freigabe) oder manuell | [Cboe, abgerufen über FRED](https://fred.stlouisfed.org/series/VIXCLS) |
| VDAX-NEW (`vdax_new`) | Punkte | täglich | nur manuell | [STOXX](https://stoxx.com/index/DE000A0DMX99/) |
| High-Yield-Spread, USA (`high_yield_spread`) | % | täglich | FRED-Reihe `BAMLH0A0HYM2` (nach Freigabe) oder manuell | [ICE BofA (ICE Data Indices), abgerufen über FRED](https://fred.stlouisfed.org/series/BAMLH0A0HYM2) |

## Nutzungsrechte

- Aus dieser Tabelle folgt kein Recht zum Scraping oder zur kommerziellen Nutzung. Die Links
  dienen der Quellenangabe.
- Fear & Greed und VDAX-NEW werden nie abgerufen. Ohne manuellen Wert steht „n. v.“ mit Grund.
- Die FRED-Abrufe sind ausgeschaltet, bis der Betreiber die Nutzungsbedingungen der jeweiligen
  Reihe geprüft und sie einzeln freigegeben hat.

## Alter und Status

Das Alter zählt in Berliner Kalendertagen vom Beobachtungsdatum bis heute, Wochenenden und
Feiertage eingeschlossen. Bis einschließlich vier Tage gilt ein Wert als aktuell, ab fünf Tagen
als veraltet.

| Status | Bedeutung |
|---|---|
| `fresh` | höchstens vier Tage alt, aus dem freigegebenen Abruf |
| `manual_fallback` | höchstens vier Tage alt, manuell erfasst |
| `stale` | älter als vier Tage; Datum und Herkunft (auch „manuell“) bleiben sichtbar |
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

Je Kennzahl eine Karte in der Reihenfolge der Tabelle oben:

| Angabe | Inhalt |
|---|---|
| Plakette | „Aktuell“, „Veraltet“, „Manuell“ oder „n. v.“; ein veralteter manueller Wert trägt „Veraltet“ und „Manuell“ |
| Wert | deutsche Schreibweise mit zwei Nachkommastellen; „n. v.“ öffnet beim Antippen den Grund |
| Einheit, Einstufung | Einstufung nur, wenn der manuelle Eintrag sie nennt |
| Datenstand | Beobachtungsdatum, getrennt vom Abruf; ohne Wert entfallen beide Zeilen |
| Abruf | Zeitpunkt in UTC, zu dem der gezeigte Wert gelesen wurde |
| Hinweis | Grund des Ausfalls, wenn ein gemerkter Wert gezeigt wird |
| Quelle | Link mit dem Namen des Servers und die Quellenangabe; bei manuellen Werten die eingetragene Adresse und ohne den Zusatz „abgerufen über FRED“ |

Ein Snapshot mit Schema 2 hat keine Kennzahlen; statt der Karten steht dann „Der gespeicherte
Marktstand enthält noch keine Stimmungsindikatoren.“. Eine Zahl ab 10^15 wird als „n. v.“ mit
Grund gezeigt.

Prüfung: `uv run --locked pytest tests/test_web_markets.py tests/test_web_server.py
tests/test_web_js.py` (synthetisch, offline).

## Abruf und letzter gültiger Wert

Der Schritt `markets` des [Pi-Backends](PI_BACKEND.md) ermittelt alle vier Kennzahlen und legt
sie als `sentiment` im Marktstand ab. Beide Quellen sind ohne Konfiguration ausgeschaltet:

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
| `indicator_id` | ja | eine der vier IDs aus der Tabelle oben |
| `value` | ja | endliche Zahl, auch als Text (`"18.45"`); Fear & Greed 0–100 |
| `as_of` | ja | Beobachtungsdatum `JJJJ-MM-TT`, nicht in der Zukunft |
| `recorded_at` | ja | Erfassungszeit nach ISO 8601 mit Zeitzone, kein künftiger Tag |
| `source_url` | ja | `https://` mit Hostnamen, ohne Zugangsdaten und Leerzeichen |
| `label` | nein | Text, wird unverändert übernommen |

- Andere oder doppelte Felder machen den Eintrag ungültig.
- Jeder Eintrag wird einzeln geprüft; ein fehlerhafter Eintrag verwirft die übrigen nicht. Die
  Position und der Grund jedes abgelehnten Eintrags werden zurückgemeldet.
- Bei mehreren gültigen Einträgen einer Kennzahl gewinnt das jüngste `as_of`, dann das jüngste
  `recorded_at`.
- Ist die Datei keine JSON-Liste, steht bei allen vier Kennzahlen der Grund dafür.
