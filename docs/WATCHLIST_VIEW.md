# Watchlist-Ansicht

Umsetzung von Issue #85 (Epic #82) nach [ADR 0011](adr/0011-watchlist.md) und
[ADR 0008](adr/0008-treemap-und-bedienung.md). Die Ansicht zeigt reine Kursentwicklung in
Handelswährung (Kursabruf: [WATCHLIST_QUOTES.md](WATCHLIST_QUOTES.md)); sie kennt keine
Stückzahlen, keinen Einstand und keine Verknüpfung mit dem Depot. Die Heatmap mit gleich großen Kacheln (#86) steht über der Tabelle.

Die Bewertungsübersicht für Depot und Watchlist ist der Bereich **Innerer Wert** unter **Fundamental** ([VALUATION_OVERVIEW.md](VALUATION_OVERVIEW.md), #79); sie nutzt das Watchlist-Bundle dieser Ansicht, ändert sie aber nicht.

## Bausteine

| Modul | Inhalt |
| --- | --- |
| `watchlist_view` | rein fachlich (ohne Streamlit): Filter, Sortierung, Kennzahlen, Tabellenzeilen, Detailzeilen, Statushinweise, `build_watchlist_treemap` (Heatmap-Modell) |
| `watchlist_session.session_loader` | baut den Lader (Koordinator oder Demo-Lader) einmal je Sitzung und Kalendertag |
| `ui.render_watchlist` und `render_watchlist_*` (u. a. `render_watchlist_heatmap`) | Streamlit-Darstellung; Ansichtssteuerung `render_area_control` |
| `demo.DemoWatchlist` | statischer Lader mit `demo.demo_watchlist_bundle()` |
| `app.py` | übergibt die Lader-Fabrik (`build_local_watchlist_coordinator`, `build_production_watchlist_coordinator`, `DemoWatchlist`) an `render_dashboard(watchlist=...)` |

Die Heatmap (#86) baut auf denselben Bausteinen auf: `watchlist_view.build_rows(entries,
period, criteria)` liefert die gefilterten `WatchlistRow`, `sort_rows` die Reihenfolge und
`build_watchlist_treemap(rows)` das Modell; das Bundle liegt in
`st.session_state[ui.WATCHLIST_BUNDLE_KEY]` und wird nicht erneut geladen.

## Bedienung

- **Ansicht** (`Depot` | `Watchlist`, Schlüssel `dashboard.area`) steht über dem Inhalt. Im
  Depot bleiben `Kursentwicklung` (Zeitraum `Heute` bis `Jahr`) und `Meine Entwicklung`
  (Zeitraum `Seit Kauf`) wie seit #102 aus dem Zeitraum abgeleitet; ein eigener
  Ansichts-Umschalter dafür kehrt nicht zurück. Jede neue Sitzung startet mit
  `Kursentwicklung / Heute` im Depot.
- **Zeitraum** (`dashboard.course_period`) gilt für beide Ansichten; die Watchlist bietet nur
  `Heute`, `Woche`, `Monat`, `Jahr`. Ist im Depot `Seit Kauf` gewählt, zeigt die Watchlist
  `Heute` mit Hinweis, **ohne** die gemerkte Auswahl zu ändern: zurück im Depot ist
  `Seit Kauf` wieder aktiv. Wählt man in der Watchlist selbst einen Zeitraum, ersetzt er die
  gemerkte Auswahl auch für das Depot.
- Suche, Typ-, Kategorie- und Sortierauswahl haben je Ansicht eigene Sitzungsschlüssel
  (`watchlist.*` bzw. `dashboard.*`) und bleiben beim Wechsel erhalten (Streamlit verwirft
  sonst den Zustand nicht gezeichneter Widgets; `_keep_state` schreibt ihn zurück).
- **Aktualisieren** wirkt nur auf die angezeigte Ansicht; die andere behält ihren geladenen
  Stand.

## Laden

- Die Lader-Fabrik wird **erst beim ersten Öffnen der Watchlist** aufgerufen, im Produktivmodus
  also nach bestandener Besitzerprüfung (wie das Depot) und nie in der Depot-Ansicht. Der
  Lader lebt in `st.session_state` und wird bei **Datumswechsel neu gebaut**, weil der
  Handelskalender beim Bau mit `date.today()` entsteht (Cache und gemerktes Bundle gehen
  dabei verloren; der nächste Lauf lädt hinter dem Spinner neu).
- `load()` läuft nie ungeschützt: Kaltstart und `Aktualisieren` zeigen einen Spinner mit dem
  Hinweis, dass der erste Abruf bei vielen Einträgen mehrere Minuten dauern kann. Das Bundle
  wird in der Sitzung gehalten; Periodenwechsel, Filter und Sortierung laden nicht neu. Ein
  Zeitbudget je Durchgang gibt es nicht. Parallele Sitzungen warten auf die Sperre des
  jeweiligen Koordinators (jede Sitzung baut ihren eigenen).
- Ohne `PORTFOLIO_WATCHLIST_RANGE` (lokal und produktiv) zeigt die Ansicht einen
  Konfigurationshinweis statt eines Fehlers und baut keinen Lader; das Depot ist unberührt.
  Die Demo zeigt die synthetische Watchlist und ignoriert die Einstellung.
- `available=False` ergibt eine Fehlermeldung (nichts weiter), `using_cached_stand` eine
  Warnung mit der Meldung des Koordinators (Alter des früheren Stands).

## Inhalt

Kopfkennzahlen (ungefilterter Gesamtbestand, gewählte Periode): beobachtete Werte,
Datenabdeckung (`n von m mit Kennzahl`, mit Hinweis auf Sheet-Ersatzwerte, zwischengespeicherte
oder Demo-Werte), größter Gewinner und größter Verlierer (Prozentwert groß, Ticker oder Name
darunter, `· Sheet-Wert` bei Ersatzwerten). Sheet-Ersatzwerte zählen als Werte, sind aber
überall benannt.

Filter: Suche (Name, Ticker, Yahoo-Symbol, Kategorie), Typ (`Alle`, `Aktie`, `ETF`, `Derivat`,
`Nicht angegeben`; `Derivat` ergänzt die vier Optionen des Issues, damit Derivat-Zeilen
filterbar bleiben), Kategorie (inkl. `Ohne Kategorie`). Sortierung: `Kursentwicklung (%)`
(Standard, absteigend), `Name`, `Ticker`, mit Reihenfolge; fehlende Werte (`n. v.`, kein
Ticker) stehen immer zuletzt, Gleichstände nach Name und Blattzeile.

Tabelle: `Name`, `Kursentwicklung (%)`, `SMA200`, `Kursmomentum 12–1 (%)`, `Abstand 52W-Hoch (%)`, `Ticker`, `Typ`, `Kategorie`, `Handelsplatz`,
`Kurs` (Handelswährung; EUR mit
Zusatz `(Sheet)` beim Sheet-Wert), `Quelle`, `Referenzdatum`,
`Kursstand`, `Status`. **Details ohne Hover** (`Watchlist-Details ohne Hover (n)`) zeigt je
Eintrag alle Felder, alle vier Perioden mit Herkunft und Referenzdatum, den Status, Hinweise
und die Blattzeile als umbrechenden Text in einem einzigen Markdown-Element (200+ Einträge
bleiben schnell). `Datenstatus & Hinweise (n)` listet Import-Hinweise und alle Einträge, die
nicht frische Anbieterdaten zeigen.

## Heatmap

`Watchlist-Heatmap · <Zeitraum>` steht unter den Filtern und über der Tabelle und zeigt
genau die Zeilen, die auch die Tabelle zeigt: Suche, Typ, Kategorie, Zeitraum, Sortierung und
Reihenfolge wirken auf beide gleichzeitig (die Kopfkennzahlen bleiben ungefiltert).

- **Fläche:** jede Kachel hat dasselbe Gewicht (`1`), da Watchlist-Werte keinen EUR-Positionswert
  haben. Auch `n. v.` behält seine Kachel (grau, `MISSING_COLOR`); nichts wird weggelassen.
  Die Kachelreihenfolge folgt der Tabelle (Standard: Gewinner zuerst, `n. v.` zuletzt); die
  Anordnung selbst bestimmt das Treemap-Layout, sie ist daher nicht streng zeilenweise.
- **Farbe:** Skala, Begrenzung und Farben stammen aus `treemap.py` (`color_scale`, `color_for`)
  wie im Depot: symmetrisch um 0 %, Spannweite aus den **sichtbaren** Werten (mindestens 1 %,
  höchstens 50 %); größere Werte sind nur farblich begrenzt, Kachel und Tooltip zeigen die
  ungekürzte Zahl. Die Legende nennt „Fläche: gleich gewichtet je Watchlist-Wert. Farbskala
  symmetrisch um 0 %“ und das graue `n. v.`.
- **Kachel:** Name, Ticker, Kursentwicklung mit Vorzeichen oder `n. v.`; ein Sheet-Ersatzwert
  trägt `Sheet-Wert`, ein zwischengespeicherter Wert `zwischengespeichert` als Text in der
  Kachel (frische Anbieter- und Demo-Werte brauchen keine Kennzeichnung). Die Herkunft ist
  nie nur farbig kodiert.
- **Tooltip:** Name, Ticker, Typ, Handelsplatz, Kurs in Handelswährung (EUR mit `(Sheet)`
  beim Sheet-Wert), Kursentwicklung, Quelle, Referenzdatum und Kursstand. Auf Touch-Geräten
  und per Tastatur stehen dieselben Werte in Tabelle und `Watchlist-Details ohne Hover`.
- **Viele Einträge:** die Höhe wächst von 480 px (bis 24 Kacheln) um 4 px je weiterer Kachel bis
  höchstens 1400 px (`ui.heatmap_height`). Text, der kleiner als 10 px würde, wird
  ausgeblendet statt unleserlich verkleinert (`uniformtext`); das betrifft 200+ Einträge und
  schmale Bildschirme. Die Kacheln bleiben, die Werte stehen im Tooltip, in der Tabelle und in
  den Details. Die Heatmap wird aus den bereits erzeugten Zeilen gebaut (kein zusätzlicher Abruf).
- Ein Klick auf den Spaltenkopf `Kursmomentum 12–1 (%)` oder `Abstand 52W-Hoch (%)` sortiert die Tabelle numerisch (fehlende Werte und zu kurze Historien am Ende); die Auswahl `Sortierung` ordnet Tabelle und Heatmap numerisch für `Kursentwicklung (%)`, `Kursmomentum 12–1 (%)` und `Abstand 52W-Hoch (%)` (Methodikhinweise unter der Tabelle).

## Kennzeichnung

| Fall | Anzeige |
| --- | --- |
| `Heute` aus dem Blatt (`SHEET`) | Quelle und Status `Sheet-Wert, Kursstand unbekannt`; Kurs mit `(Sheet)`; Kursstand `Kursstand unbekannt` |
| Fehlende Periode | `n. v.` in der Spalte, Grund in `Quelle` (z. B. `keine Yahoo-Zuordnung im Blatt`), **nie** `0,00 %`; `0,00 %` erscheint nur bei echter Veränderung 0 |
| `CACHED` | Quelle `Anbieter, zwischengespeichert (vor 2 Std.)`, Status mit `Alter`, Kursstand mit Alter |
| Gemischte Zeile (`Heute` Sheet, Rest Anbieter) | Herkunft je Periode in `Quelle` (gewählte Periode) und in den Details; Status ergänzt `; Heute: Sheet-Wert, Kursstand unbekannt` |
| Anbieterausfall / Metadaten-Konflikt | Status mit festem Grundtext (z. B. `Kursanbieter nicht erreichbar`); unbekannte Codes werden nie ausgegeben |

Texte aus dem Blatt (Namen, Kategorien) werden für Markdown und HTML maskiert.

## Mobil und Barrierefreiheit

Die Ansicht nutzt dieselben Bedienelemente wie das Depot (Radio, Auswahlfelder,
Textfeld, Expander) und damit die Touch-Ziele (`>= 44 px`), den Umbruch unter `640 px` und den
Fokusring aus `MOBILE_ACCESSIBILITY_CSS`. Alle Werte stehen ohne Hover im Detailbereich;
Richtung steht als Vorzeichen und Text (`Gewinn (+)`, `Verlust (−)`), nie nur als Farbe. Die
11-spaltige Tabelle scrollt auf schmalen Viewports horizontal, die Details ersetzen sie dort.

## Web-App

`#/watchlist` der Web-App ([ADR 0015](adr/0015-web-app.md), #225) zeigt dieselben Zeilen,
Kennzahlen, Filter, Sortierungen und Statushinweise wie Streamlit. `GET /api/watchlist?period=`
(`web/views/watchlist.py`) baut das View-Model aus `build_rows`, `build_kpis`,
`build_watchlist_treemap`, `build_status_notes` und `available_categories`. Vorgabe ist `heute`.
Eine neuere Live-Datei liefert wie in Streamlit den Wert für `Heute` und in jedem Zeitraum Kurs,
Kursstand und Status. Ein anderer `period` ergibt 422, ohne nutzbaren Snapshot oder ohne Watchlist
darin antwortet der Endpunkt mit `available: false` und `message`.

Der Browser (`web/static/js/watchlist.js`) filtert und sortiert wie `matches` und `sort_rows`;
Heatmap und Tabelle zeigen immer dieselben Zeilen in derselben Reihenfolge; die Tabelle zeichnet bei
mehr als 20 Zeilen zuerst 20 und den Rest nach **Alle anzeigen**, das bis zum Neuladen gemerkt bleibt.
Suche, Filter und Sortierung gelten für alle Zeilen, nur „Auf der Seite suchen“ des Browsers findet
nicht gezeichnete Zeilen nicht. Ein Tipp auf Kachel
oder Zeile öffnet das Detail-Sheet mit den Zeilen aus `Watchlist-Details ohne Hover`, je als
`{label, text, term}`. Statt „Im Handbuch: …“ sind Spaltenköpfe, Zeilennamen im Sheet, die
Kennzahl „Datenabdeckung“ und der Filtername in der Regelzeile unter dem Schalter antippbar
([Begriffe](HANDBOOK.md#begriffe-in-der-web-app)). Die Methodik-Absätze unter der Tabelle stehen
im Handbuch (2.2, 4.3, 4.4) und in den Begriffen.

Nur die Web-App hat (#366, [ADR 0017](adr/0017-rendite-und-risiko.md)):

- den Schalter **Unter Druck, nicht im Depot**: mindestens 20 % unter dem 52-Wochen-Hoch,
  Kursmomentum 12–1 unter 0 %, beide Werte vorhanden und nicht im Depot. Der Server markiert die
  Zeilen (`candidate`), der Browser filtert nur, zusammen mit Suche, Typ und Kategorie. Eine
  Zeile unter dem Schalter nennt die Regel und wie vielen Einträgen die Daten dafür fehlen. Der
  Filter ist eine Auswahlregel, keine Empfehlung. „Im Depot“ wird an der ISIN der Zeile
  (optionale Spalte `ISIN`) oder am Yahoo-Symbol aus `Instrumente` erkannt; ein Treffer genügt.
  Die ISIN wird weder angezeigt noch an den Browser gesendet.
- die Spalten **Korrelation Depot 49 W** und **25 W** hinter dem Abstand zum 52-Wochen-Hoch,
  aus wöchentlichen EUR-Renditen gegen das Depot mit heutigen Gewichten. „n. v.“ nennt den
  Grund, etwa zu wenige Wochen oder eine Währung ohne gespeicherte Wechselkurs-Historie.

Ein Snapshot ohne diese Ergebnisse zeigt die Watchlist wie bisher; die Spalten sind dann „n. v.“
und der Filter trifft keinen Eintrag. Berechnung:
[PI_BACKEND.md](PI_BACKEND.md#watchlist-depotabgleich-und-korrelation).

Abweichungen von Streamlit: Der Zeitraum gilt nur für die Watchlist (nicht gemeinsam mit dem
Depot), und Spaltenköpfe sortieren nicht (dafür
`Sortierung` und `Reihenfolge`). Die Kachel zeigt Name und Prozentwert, darunter – soweit
Platz ist – `Sheet-Wert` bzw. `zwischengespeichert`; der Ticker steht im Tooltip und in der
Tabelle. Die Heatmap ist so hoch wie in Streamlit; passt der Prozentwert nicht in eine Kachel
(200+ Einträge auf dem Handy), zeigt sie nur den gekürzten Namen.

## Prüfung

`uv run --locked pytest tests/test_watchlist_view.py tests/test_watchlist_ui.py tests/test_auth.py tests/test_web_watchlist.py`
(synthetisch, offline): Navigation, Periodenerhalt und `Seit Kauf`-Rückfall, Filter,
Sortierung, Heatmap (gleiche Gewichte, Farben, Tooltips, Filter-Gleichlauf, 250 Kacheln), 250 Zeilen mit und ohne Zusatzspalten, Konfigurationshinweis, Lader pro Sitzung
und Tag, Besitzerprüfung vor dem Lader, Kennzeichnung von Sheet-Wert, Cache und `n. v.`.
