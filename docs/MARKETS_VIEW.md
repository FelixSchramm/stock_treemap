# Märkte-Ansicht

Der Bereich **Märkte** zeigt den vom Pi-Backend gespeicherten Marktstand
([PI_BACKEND.md](PI_BACKEND.md#marktübersicht)): Börsenuhr, Wirtschaftstermine
([ECONOMIC_CALENDAR.md](ECONOMIC_CALENDAR.md)), Marktbreite, Weltindizes, Branchen USA und
Europa sowie Devisen und Rohstoffe. In Streamlit zeichnet ihn `start_view.render_markets`.

## Web-App

`#/maerkte` der Web-App ([ADR 0015](adr/0015-web-app.md), #226) liest denselben Stand.
`GET /api/markets?period=heute|woche|monat|jahr` (`web/views/markets.py`) baut das View-Model;
Vorgabe ist `heute`, eine neuere Live-Datei liefert Kurse und `Heute`. Uhr, Termine, Preise und
Prozentwerte kommen aus den Funktionen, die auch Streamlit nutzt (`backend.markets.venue_clocks`,
`economic_calendar.event_texts`, `market_overview.price_label`). Ein anderer `period` ergibt 422,
ohne nutzbaren Snapshot oder ohne Marktstand darin antwortet der Endpunkt mit
`available: false` und `message`.

Von oben nach unten (`web/static/js/markets.js`):

- **Börsenuhr:** Ortszeit und Status je Platz aus den gespeicherten Sitzungszeiten, berechnet
  beim Laden. Ein Wechsel des Zeitraums oder des Bereichs lädt neu. Tage außerhalb der
  gespeicherten Sitzungen ergeben „unbekannt“.
- **Termine:** je eine Spalte für USA und Europa, darunter eingeklappt „Zuletzt veröffentlicht“.
- **Ansicht** (`Weltindizes` | `Branchen USA` | `Branchen Europa`): Marktbreite („Im Plus x von
  y“, stärkster und schwächster Wert), Treemap mit gleich großen Kacheln und Tabelle mit Kurs und
  allen vier Zeiträumen. Ein Index mit hinterlegten Mitgliedern führt per Kachel oder Name zu
  `#/maerkte/<Index>` (Name URL-kodiert). Die Detailansicht folgt mit #227.
- **Devisen & Rohstoffe:** Tabelle mit Kurs und allen vier Zeiträumen.

Fehlende Werte stehen als „n. v.“ mit Grund.

Abweichungen von Streamlit: Die Treemap ist nicht nach Regionen verschachtelt (die Region steht
auf der Kachel), es gibt keine Verlaufskurven für DAX, S&P 500, Devisen und Rohstoffe, und die
Auswahl „Index öffnen“ entfällt, weil Kacheln und Namen verlinkt sind.

## Grenzen

Der Snapshot enthält nur Termine vom Laufbeginn bis 14 Tage danach. „Zuletzt veröffentlicht“
bleibt deshalb in beiden Oberflächen leer, und ein späterer Zinsentscheid fehlt.

## Prüfung

`uv run --locked pytest tests/test_web_markets.py tests/test_start_view.py` (synthetisch,
offline): View-Model, Textgleichheit mit Streamlit, Börsenuhr und Termine mit fester Uhrzeit,
fehlende Werte und die Ansicht im DOM-Double.
