# Handbuch der Analysewerkzeuge

Die Ansicht **Handbuch** steht in beiden Betriebsarten am Ende der Navigation. Im Demo-Modus
folgt sie auf **Sentiment**, im Live-Modus auf **Märkte**. Sie zeigt das ganze Handbuch mit
Inhaltsverzeichnis: Definitionen, Formeln und die Umsetzung in Python mit Datei und
Zeile. Quelle ist allein [`src/portfolio_dashboard/handbook.md`](../src/portfolio_dashboard/handbook.md);
GitHub zeigt dieselbe Datei als Dokument.

## Hinweise mit ⓘ

Neben komplexen Kennzahlen steht ein kleines, gedämpftes ⓘ. Ein Tipp öffnet ein
Popover mit Definition und Kernformel des passenden Abschnitts und der Schaltfläche
**Im Handbuch: …**. Sie wechselt in die Ansicht **Handbuch** und springt genau zu diesem
Abschnitt; dort führt **Zurück zu …** in die vorherige Ansicht. Der Knopf bleibt, solange
das Handbuch offen ist; wer die Ansicht über **Ansicht** wechselt, braucht ihn nicht mehr.
Zeitraum, Filter, Unternehmensauswahl und Bereich in Technik, Fundamental und Sentiment sowie
ungespeicherte Eingaben der Detail- und Annahmenansicht bleiben dabei erhalten. Fasst ein ⓘ
mehr als zwei Abschnitte zusammen, etwa die technischen Spalten der Positionsübersicht,
listet es nur die Sprünge.

| Ansicht | Stelle | Abschnitte |
| --- | --- | --- |
| Depot | Überschrift „Kursentwicklung · …“ bzw. „Meine Entwicklung · Seit Kauf“ | 2.1 bzw. 3.2 |
| Depot | Zeile „… über dem SMA200“ | 4.2 |
| Depot | „Positionsübersicht“ | 4.1 bis 4.8 |
| Watchlist | Überschrift „Watchlist · …“ | 2.1 |
| Watchlist | „Watchlist-Übersicht“ | 4.2, 4.3, 4.4 |
| Fundamental › Innerer Wert | Hinweis zur Modellschätzung | 5.1 |
| Fundamental › Innerer Wert | Zwei Bezugsgrößen und Zielpreis | 5.3, 5.4 |
| Fundamental › Innerer Wert | „DCF-Sicherheitsabschlag und SMA200-Status“ | 5.5 |
| Details und Annahmen | „Rechenweg“, „Sensitivität: WACC und Wachstum“ | 5.1 und 5.4, 5.2 |
| Technik | Signale: je ein ⓘ pro Feld der Signalkarte | 4.1 (Trend, Kurs, SMA), 4.2, 4.3, 4.4, 4.5, 4.6, 4.7, 4.8, 4.9 |
| Technik | Karte 30 („Trend und Unterstützungen“) | 4.1, 4.5, 4.9, 4.7 |
| Technik | Karten 31, 32, 33 (Momentum: RSI, MACD, Relative Stärke) | 4.6, 4.10, 4.11 |
| Technik | Karten 34 und 35 (Volatilität) | 4.12, 4.13 |
| Technik | Karten 36, 37, 38 (Volumen) | 4.14, 4.15, 4.16 |
| Technik | Karten 07, 08 | 6.1 |
| Fundamental | Karten 12, 21, 27 | 6.2 |
| Sentiment | Karte 19 | 6.3 |

Einfache Werte wie Kurse und die Werte in Märkte tragen kein ⓘ; sie stehen im Handbuch
und sind über die Ansicht erreichbar.

## Web-App

Die Web-App zeigt dasselbe Handbuch unter `#/handbuch`, `#/handbuch/<anker>` springt zu einem
Abschnitt. `GET /api/handbook` liefert Titel, Einleitung und Abschnitte (Anker, Ebene, Titel,
Markdown) aus `handbook.parse`; Codeverweise sind dort wie in Streamlit zu GitHub-Links mit Zeile
aufgelöst, Bilder liegen unter `/api/handbook/images/`. Der Snapshot wird dafür nicht gebraucht.

Statt des ⓘ und ohne die frühere Zeile „Im Handbuch: …“ erklären die Seiten ihre Bezeichnungen mit
[Begriffen](#begriffe-in-der-web-app): Ein Tipp öffnet das Feld, **Mehr im Handbuch** führt zum
Abschnitt. Am geöffneten Abschnitt führt **Zurück zu …** auf die Adresse, von der der Link kam, samt
gewählter Firma und Unterbereich. Über die Tableiste oder nach einem Neuladen geöffnet, gibt es kein
**Zurück**. Ein Detail-Blatt schließt beim Wechsel ins Handbuch und bleibt nach **Zurück**
geschlossen. Den Watchlist-Filter beschreibt die Passage `#watchlist-filter` in Abschnitt 2.2.

Der Browser rendert mit `web/static/js/markdown.js` ohne `innerHTML`. Formeln
wandelt `web/static/js/math.js` in MathML um, das der Browser selbst setzt. Es kennt nur die
LaTeX-Befehle, die das Handbuch verwendet; eine Formel mit einem anderen erscheint als Quelltext, und
`tests/test_web_handbook.py` schlägt fehl. Teile zwischen `\qquad` stehen auf dem Handy untereinander.

## Begriffe in der Web-App

Ein Tipp auf eine gepunktet unterstrichene Bezeichnung öffnet ein kleines Feld mit ihrer Erklärung,
ohne die Seite zu verlassen. Die Markierung tragen Kennzahlen, Spalten- und Abschnittsüberschriften
in Depot (Bestand, Rendite, Risiko), Watchlist, Märkte (samt Indexdetail) und Fundamental › Innerer
Wert, die Kennzahlen eines Unternehmens, die Signalkarte und die Überschrift jeder Themenkarte in
Technik, Fundamental und Sentiment, dazu auf allen Seiten jedes „n. v.“ mit Grund. Im Blatt von
Innerer Wert sind auch die Zeilen der Übersichtswerte und die Ergebnisse des Rechenwegs markiert; die
Ad-hoc-Analyse zeigt dieselben Teile. In den Detail-Blättern von Bestand und Watchlist sind die Namen
der Zeilen markiert, im Bestand auch die von „Alle Werte“. Zeilen einer Tabelle, „Anlage“, „Jahr“,
„Aktie“, „Termin“, die ETF-Namen, die Listen der fünf besten und schwächsten Werte sowie Größter
Gewinner und Verlierer im Indexdetail bleiben ohne, ebenso „Kurs“ auf der Signalkarte. Die Texte
stehen im Kapitel **Begriffe kurz erklärt** (`#begriffe`); der Code kennt nur die Anker.

- **Feld:** Titel, Text, bei Bedarf eine gedämpfte Zusatzzeile und **Mehr im Handbuch**. Es steht
  unter der ganzen Kachel oder, in einer Tabelle, unter der Überschriftzelle, sonst darüber, und
  verdeckt ihren Wert nicht. Im Detail-Blatt liegt es im Blatt selbst.
- **Themenkarten:** Jede Karte hat einen Begriff (`THEME_TERMS` in `web/views/analysis.py`, RSI nutzt
  den der Signalkarte). Er führt zum Abschnitt aus `HANDBOOK_SECTIONS`, ohne eigenen Abschnitt zum
  Kapitel der Ansicht (6.1 bis 6.3). Gehören mehrere Abschnitte zu einer Karte (Trend), verlinkt der
  Text die übrigen.
- **Schließen:** ein Tipp daneben (er bewirkt sonst nichts), ein zweiter Tipp auf dieselbe
  Bezeichnung, Escape, mehr als 24 px Scrollen, ein Seitenwechsel, neue Daten oder das Schließen des
  Blatts.
- **„n. v.“:** Ein Tipp öffnet im selben Feld **Warum „n. v.“?** mit dem Grund, ohne Link ins
  Handbuch; die Regeln zum Feld gelten ebenso. Nennt der sichtbare Text oder die Zeile darunter den
  Grund schon, gibt es keine Markierung. Auf den Zeitraum-Knöpfen der Startseite bleibt „n. v.“
  Text; den Grund trägt nach der Wahl der Wert darüber.
- **Kennzahlen eines Unternehmens:** Die Zusatzzeile nennt nur den Stand (beim Kurs das Datum des
  Schlusskurses); der technische Hilfetext bleibt der Streamlit-App. Bei „n. v.“ trägt die Bezeichnung
  die Erklärung und „n. v.“ nur den Grund (`KeyFigure.reason`). Ein Snapshot aus der Zeit vor diesem
  Feld zeigt als Grund den ganzen Hilfetext.
- **Eingaben:** Im Annahmen-Editor von Innerer Wert und in den Angaben der Ad-hoc-Analyse ist der Name
  jedes Feldes markiert. Er öffnet die Hilfe des Feldes ohne Link ins Handbuch. Die Markierung gehört
  zu keinem `<label>`, ein Tipp lässt das Eingabefeld also in Ruhe; das Kontrollkästchen trägt seinen
  Namen als `aria-label`.
- **Hinweis:** Unter den Werten steht „Gepunktet unterstrichen: antippen für eine kurze Erklärung.“,
  bis einmal ein Feld offen war (im Browser gemerkt).
- **Technik:** `GET /api/handbook/terms` liefert je Anker Titel, Text und Zielabschnitt und braucht
  keinen Snapshot. Die App lädt die Texte nach der ersten Ansicht; scheitert das, zeigt das Feld den
  Fehler, und das nächste Öffnen versucht es erneut. Ein View-Model nennt den Begriff mit `term`
  (`begriff-…`), eine Tabelle mit `terms` je Spaltenüberschrift; feste Abschnittsüberschriften im
  Browser nennen den Anker selbst (`termHeading`). Die Zeilen eines Detail-Blatts kommen als
  `{label, text, term}`, die Überschrift des Zeitraums nennt ihr Begriff in `title_term`. Den Rest
  macht `web/static/js/term.js` mit der Popover-API.
- **Neuer Begriff:** im Kapitel unter der Überschrift seiner Seite eine Passage anlegen: Anker
  `begriff-…`, fetter Titel mit Punkt (oder Fragezeichen), zwei bis vier Sätze (höchstens 450
  sichtbare Zeichen, ohne Formel und Code; Links nur auf Anker `(#…)`) und als letzte Zeile der Link
  `[Mehr dazu](#…)`. Dann den Anker dort nennen, wo die Bezeichnung entsteht (`term`, `terms`,
  `termHeading`, `THEME_TERMS`):
  Jeder Begriff braucht eine Markierung.

### Was nicht in ein Feld gehört

Die Erklärung eines Wortes oder einer Zahl steht im Feld, nie hinter einem Aufklapper oder nur in
einem `title`-Attribut, das ein Handy nicht zeigt (Ausnahme: der Schalter Hell oder dunkel). Ein
`<details>` enthält nur Weiteres:

| Aufklapper | Inhalt |
| --- | --- |
| „Bedienung und Einordnung“, „Glossar – Diagramme“, „Glossar – Datenquellen“ (Analyse) | Hinweise, Tabellen, Link |
| „Details“ (Diagramm einer Themenkarte) | Tabelle und CSV-Download |
| „Alle Werte“ (Position), „Alle Werte der Übersicht“ (Innerer Wert) | Wertelisten |
| „Datenstatus“ und verwandte Listen, „Datenalter je Bereich“ (Statusleiste) | Meldungen zum Datenstand |
| „Zuletzt veröffentlicht“ (Märkte) | Terminliste |
| „Annahmen bearbeiten“ (Innerer Wert) | Formular |
| „Inhalt“ (Handbuch) | Inhaltsverzeichnis |

„Glossar – Kennzahlen“ zeigt nur noch Streamlit: Seine Einträge stehen in den Begriffen und in
Kapitel 6 des Handbuchs. Die frühere Liste „Felder und Einheiten erklärt“ im Editor entfällt ebenfalls,
weil jedes Feld seine Hilfe selbst öffnet; die Einheiten stehen sichtbar über dem Formular.

## Regeln für `handbook.md`

- **Anker:** Eine Zeile `<a id="…"></a>` steht direkt vor jeder Überschrift `##`
  (Kapitel) und `###` (Abschnitt). Vor einem Absatz mit fettem Anfang wie
  `**Reverse DCF.**` macht sie diesen Absatz zur Passage, auf die ein ⓘ zeigen kann.
  Anker sind klein geschrieben, ohne Umlaute und bleiben stabil.
- **Gliederung:** Kapitel 4 wächst hinten (4.17 ff.), ohne Abschnitte umzunummerieren. Kapitel 6
  hat je Ansicht einen Abschnitt (6.1 Technik, 6.2 Fundamental, 6.3 Sentiment) mit einer
  Tabelle, die jedes Thema unter seinem Bereich aufführt; sie muss zu `TAB_GROUPS` in
  `exploration/charts.py` passen.
- **Kurzfassung im ⓘ:** erster Absatz des Abschnitts ohne fetten Anfang und ohne Links,
  dazu der erste `$$`-Block. Die Kernformel steht deshalb zuerst.
- **Codeverweise:** über das Symbol, nie über die Zeile, relativ zum Paket:
  `[dcf.py](dcf.py#_compute)`, `[dcf.py](dcf.py#_compute.terminal)` (Name in einer
  Funktion), `[technicals.py](technicals.py#TechnicalSignals.rsi_label)` (Klassenmitglied),
  `[tests/test_x.py](../../tests/test_x.py#test_y)`. Die App sucht die Zeile beim Anzeigen
  im laufenden Code (`ast`) und verlinkt sie auf GitHub im Zweig `main`, etwa als
  `dcf.py:146`. Läuft ein anderer Stand als `main` (lokaler Zweig, älteres Container-Image),
  kann die Zeile auf GitHub abweichen. Fehlt eine Datei zur Laufzeit, führt der Link auf die
  Datei ohne Zeile. Links auf andere Dateien behalten ihren Anker, z. B. `../../docs/X.md#abschnitt`.
- **Codeblöcke** (```) dürfen `#`-Zeilen enthalten; sie gelten nicht als Überschrift.
- **Bilder** stehen allein in ihrer Zeile, z. B. `![FCFF-DCF](handbook_dcf.svg)`.
- **Web-App:** Ihr Renderer kennt Überschriften, Absätze, Listen ohne Verschachtelung, Tabellen,
  Code, `**fett**`, `*kursiv*`, Links, Bilder und `$$`-Blöcke; anderes erscheint als Text.
- **Formeln** stehen als `$$`-Block in eigenen Zeilen; im Fließtext stehen Symbole als
  Unicode (P₀, Ḡ), weil `$` in Streamlit Formelmodus einleitet.

## Neues ⓘ ergänzen

```python
from portfolio_dashboard import handbook_view

with handbook_view.hinted("rsi", key="eindeutiger-schluessel"):
    st.subheader("Überschrift", width="content")
```

`hint(*anker, key=…)` setzt das ⓘ ohne Zeile. Der Schlüssel muss je Seite eindeutig sein.

## Bei Streamlit-Updates

Das unauffällige Aussehen des ⓘ hängt an Streamlits innerem Aufbau (`st-key-*`-Klassen,
`stPopoverButton`, das Chevron als letztes `div[aria-hidden="true"]` im Knopf, `stMarkdownContainer`). Nach
einem Update im Browser bei `1440 px` und `390 px` prüfen: ⓘ sichtbar und ohne Chevron,
Beschriftung nur für Screenreader, ⓘ in derselben Zeile wie der Text.

## Prüfung

[`tests/test_handbook.py`](../tests/test_handbook.py) prüft Zerlegung und Kurzfassung,
dass jeder Codeverweis, jeder In-Page-Link und jedes Bild auflöst, dass jeder Anker eines
ⓘ existiert, dass die Themen-Tabellen von Kapitel 6 zu `TAB_GROUPS` passen, die Ansicht mit
allen Kapiteln und Abschnitten sowie Sprung und Rückweg aus Depot, Watchlist, Technik,
Fundamental und der Detail- und Annahmenansicht (ungespeicherte Eingaben bleiben erhalten).
[`tests/test_web_handbook.py`](../tests/test_web_handbook.py) prüft in der Web-App den Endpunkt,
den Renderer (auch am ganzen `handbook.md`), die Begriffe der Themenkarten, den Rückweg und das
Feld der Begriffe. Die Regeln der Begriffe, dass jedes `term` eines View-Models existiert und jeder
Begriff eine Markierung hat, die erlaubten `<details>`, das fehlende `title` und die Abdeckung von
„Glossar – Kennzahlen“ prüft `tests/test_handbook.py`.
„Zurück zu …“ bleibt bei weiteren Läufen stehen und entfällt, sobald die Ansicht über
**Ansicht** gewechselt wird.
