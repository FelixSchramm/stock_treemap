# Märkte-Ansicht

Der Bereich **Märkte** zeigt den vom Pi-Backend gespeicherten Marktstand
([PI_BACKEND.md](PI_BACKEND.md#marktübersicht)): Börsenuhr, Wirtschaftstermine
([ECONOMIC_CALENDAR.md](ECONOMIC_CALENDAR.md)), Marktbreite, Weltindizes, Branchen USA und
Europa sowie Devisen und Rohstoffe. In Streamlit zeichnet ihn `start_view.render_markets`.

## Web-App

`#/maerkte` der Web-App ([ADR 0015](adr/0015-web-app.md), #226) liest denselben Stand.
`GET /api/markets?period=heute|woche|monat|jahr` (`web/views/markets.py`) baut das View-Model;
Vorgabe ist `heute`, eine neuere Live-Datei liefert Kurse und `Heute`. Mit Live-Kurs rechnen
auch `Woche`, `Monat` und `Jahr` samt Marktbreite neu: Live-Kurs gegen den gespeicherten
Schlusskurs am Zeitraumanfang des Tageslaufs (#315). Fehlt dieser, steht „n. v.“ mit Grund. Das
gilt ebenso in Streamlit und in der [Start-Ansicht](START_VIEW.md). Uhr, Termine, Preise und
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
  allen vier Zeiträumen. Für Symbole mit Handelskalender außer `DAILY_BAR_INDICES` sowie für
  Indexmitglieder ergänzt der Marktschritt fehlende abgeschlossene Handelstage aus den
  gespeicherten Schlusskursen (`live/closes`), damit „Heute“ nach der Eröffnung nicht unnötig
  auf „n. v.“ fällt. Ein Index mit hinterlegten Mitgliedern führt per Kachel oder Name zu
  `#/maerkte/<Index>` (Name URL-kodiert), der [Indexdetailansicht](#indexdetail).
- **Devisen & Rohstoffe:** Tabelle mit Kurs und allen vier Zeiträumen. Für „Heute“ gilt der von
  Yahoo genannte Vortagesschluss (`regularMarketPreviousClose`) aus derselben Kursantwort; im
  Marktschritt ersetzt ein Kurs desselben lokalen Tags den Schlusskurs des letzten Tagesbalkens.
  Fehlt ein nutzbarer Kurs oder Vortagesschluss oder weichen die Tage ab, steht „n. v.“
  (`missing_reference_close`) ohne Rückgriff auf den vorigen Balken.
- **Marktstimmung:** nach der Quellenzeile der Kurse sechs Karten mit eigenen Quellen und Daten,
  darunter der Stressindex der EZB für den Euroraum und die USA, siehe
  [Marktstimmung](MARKET_SENTIMENT.md#anzeige). Streamlit zeigt sie nicht.

Fehlende Werte stehen als „n. v.“ mit Grund. Überschriften, Kennzahlen, Zeitraumspalten und die Namen der
Stimmungsindikatoren sind [antippbare Begriffe](HANDBOOK.md#begriffe-in-der-web-app), ebenso im Indexdetail
Indexstand, Marktkapitalisierung, Unternehmen, Anteil und Kursentwicklung.

Abweichungen von Streamlit: Die Treemap ist nicht nach Regionen verschachtelt (die Region steht
auf der Kachel), die Verlaufskurven für DAX, S&P 500, Devisen und Rohstoffe stehen nicht hier,
sondern auf der [Startseite](START_VIEW.md), und die Auswahl „Index öffnen“ entfällt, weil Kacheln
und Namen verlinkt sind.

## Indexdetail

`#/maerkte/<Index>` (#227) zeigt, was Streamlit beim Öffnen eines Index zeigt.
`GET /api/markets/index/<Name>?period=heute|woche|monat|jahr` baut das View-Model; der Zeitraum ist
derselbe wie in der Übersicht. Ein Index ohne hinterlegte Mitglieder ergibt 404, ein anderer
`period` 422. Hat kein Mitglied irgendeine Kursentwicklung, steht nur der Hinweis „Marktdaten sind
zurzeit nicht verfügbar“ da.

Von oben nach unten:

- **Indexstand** mit Veränderung im Zeitraum und Ein-Jahres-Kurve aus dem Weltindizes-Stand; nur
  hier wirkt die Live-Datei. Ohne aktuellen Stand entfällt der Block, ohne Schlusskurse die Kurve.
- **Vier Kennzahlen:** Marktkapitalisierung, größter Gewinner, größter Verlierer, Unternehmen.
- **Treemap der Mitglieder** (höchstens 50), Fläche nach Marktkapitalisierung; ohne gemeinsame
  Währung gleich große Kacheln.
- **Unternehmen im Index:** Kursentwicklung, Kurs, Marktkapitalisierung, Anteil, Yahoo-Ticker,
  Kursstand und Status in gespeicherter Reihenfolge. Fehlende Werte stehen als „n. v.“ mit Grund;
  die Status-Texte sind die von Streamlit und schreiben dort „NA“.

Abweichungen von Streamlit: Kurs und Marktkapitalisierung tragen ihre Währung in derselben Spalte,
die Spalten lassen sich nicht sortieren, die Kurve hat Achsen statt einer Fläche, und statt der
Auswahlliste „Index“ führt „Zurück zur Übersicht“ zurück.

## Liniendiagramm

`web/static/kit/line.js` ist das Liniendiagramm des SVG-Kits, auf dem spätere Diagramme aufbauen.
Die Eingabe hat die Form eines gespeicherten Panels (`exploration/theme_data.py`):

- **Zeitachse** mit deutschen Beschriftungen (bis ein Quartal `TT.MM.`, bis drei Jahre `Mär 26`,
  darüber das Jahr); Punkte liegen nach Datum, Lücken (`null`) unterbrechen die Linie.
- **Achsen und Felder:** `y` und `y2`, zwei Felder übereinander (`pane`, `pane_heights`).
- **Farben** sind die CI-Namen der Themen-Daten, gezeichnet mit den Variablen aus `tokens.css`.
- **Overlays:** `hline`, `zone`, `band` (zwischen zwei Serien) und `marker`; außer dem Band liegen
  sie auf der `y`-Achse des ersten Felds.
- **Ablesen:** Tippen, Zeigen oder Pfeiltasten wählen das nächste Datum; die Zeile über dem Diagramm
  nennt Datum und Werte. Ohne Auswahl steht dort der letzte Stand.

Eine Legende zeichnet das Kit noch nicht.

## Grenzen

Der Snapshot enthält die Termine von 7 Tagen vor bis 28 Tagen nach dem Laufbeginn und je die
nächsten zwei Fed- und EZB-Entscheide. Beide Oberflächen filtern beim Aufruf nach der aktuellen Zeit.
„Zuletzt veröffentlicht“ zeigt nur Werte, die beim Lauf schon vorlagen.

## Prüfung

`uv run --locked pytest tests/test_web_markets.py tests/test_web_index_detail.py
tests/test_web_line.py tests/test_start_view.py` (synthetisch, offline): View-Models,
Textgleichheit mit Streamlit, Börsenuhr und Termine mit fester Uhrzeit, fehlende Werte, Skalen und
Overlays des Liniendiagramms und die Ansichten im DOM-Double.
