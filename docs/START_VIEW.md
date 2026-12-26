# Start-Ansicht der Web-App

`#/start` ([ADR 0015](adr/0015-web-app.md), #228) zeigt die Verlaufskacheln der
Streamlit-Startseite (`start_view`) und die nächsten Wirtschaftstermine. Unbekannte Adressen
öffnen ebenfalls diese Ansicht.

`GET /api/start` (`web/views/start.py`) baut das View-Model aus demselben Marktstand wie die
[Märkte-Ansicht](MARKETS_VIEW.md) und liefert je Kachel alle vier Zeiträume auf einmal. Eine
neuere Live-Datei liefert Kurse und `Heute`; die übrigen Zeiträume folgen dem Live-Kurs wie in der
Märkte-Ansicht. Ohne nutzbaren Snapshot oder ohne Marktstand darin antwortet der Endpunkt mit
`available: false` und `message`.

Von oben nach unten (`web/static/js/start.js`):

- **Sechs Kacheln:** DAX, S&P 500, EUR/USD, Gold, Öl (Brent) und Bitcoin, jede mit aktuellem
  Stand, Veränderung im gewählten Zeitraum, Sparkline und einem
  **eigenen** Umschalter `Heute` | `Woche` | `Monat` | `Jahr`, dessen Schalter zugleich die
  Veränderung ihres Zeitraums zeigen. Vorgabe ist `Jahr`, wie in
  den Streamlit-Kacheln. Die Wahl gilt nur für diese Kachel und bleibt, solange die Seite offen
  ist. Fehlende Werte stehen als „n. v.“; den Grund zeigt
  die Zeile über der Kurve, sobald der Zeitraum gewählt ist.
- **Tippen** auf die Kachel von DAX oder S&P 500 öffnet die
  [Indexdetailansicht](MARKETS_VIEW.md#indexdetail); die anderen Märkte haben keine.
- **Termine:** wie in der Märkte-Ansicht, je eine Spalte für USA und Europa.

## Sparkline

`web/static/kit/sparkline.js` zeichnet `market_overview.period_curve`, also wie Streamlit die
gespeicherten Tagesschlusskurse vom Vergleichskurs des Zeitraums bis zum angezeigten Stand. Die
Punkte liegen in gleichem Abstand, die Farbe folgt dem Vorzeichen der Veränderung. `Heute` verbindet
den letzten Schlusskurs davor mit dem angezeigten Stand, auch wenn eine Live-Datei schon den nächsten
Handelstag zeigt. Mit weniger als zwei Punkten steht „Keine Kurve für diesen Zeitraum“; das betrifft
bei Devisen, Rohstoffen und Bitcoin `Heute`, weil der Marktlauf dort keinen Vergleichstag speichert.

## Abweichungen von Streamlit

Jede Kachel hat einen eigenen Zeitraum (Streamlit zeigt fest ein Jahr). DAX und S&P 500 sind als
Linie statt als Fläche gezeichnet, und die Kurve hat keine Werte beim Zeigen. Börsenuhr,
Marktbreite und Treemap stehen in der [Märkte-Ansicht](MARKETS_VIEW.md). Die Termine stehen unter
den Kacheln, in Streamlit darüber.

## Prüfung

`uv run --locked pytest tests/test_web_start.py` (synthetisch, offline): View-Model, Textgleichheit
mit den Streamlit-Kacheln, fehlende Werte, Live-Datei, Sparkline und die Ansicht im DOM-Double.
