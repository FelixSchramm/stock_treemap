# Mobile Bedienung und Barrierefreiheit (M5-05)

Dieses Dokument beschreibt die geprüften Bildschirmgrößen, Browser, Bedienabläufe ohne Hover, Kontrast- und Tastaturanforderungen sowie verbleibende technische Einschränkungen gemäß [ADR 0008](adr/0008-treemap-und-bedienung.md) und Issue #29.

## 1. Geprüfte Bildschirmgrößen und Browser

| Gerätekategorie / Viewport | Auflösung (CSS-Pixel) | Geprüfte Browser / Engines | Geprüfte Abläufe |
| --- | --- | --- | --- |
| **iPhone SE / Mini (Hochformat)** | `375 × 667 px` | iOS Safari (WebKit), Chrome Mobile Emulation | Filter, Aktualisieren, Positionsdetails ohne Hover; Zeitraumwahl (5 Optionen): offen, siehe unten |
| **iPhone 15 / 16 (Hoch- & Querformat)** | `390 × 844 px` / `393 × 852 px` | iOS Safari (WebKit), Chrome Mobile Emulation | Treemap-Legende mit Umbruch, Sortierung, kleine Positionen (`< 0,1 %`); Kennzahlen-Umbruch: offen, siehe unten |
| **iPhone Plus / Pro Max** | `430 × 932 px` | iOS Safari (WebKit), Chrome Mobile Emulation | Vollständiger Bedienablauf inkl. Datenstatus-Expander und Positionsübersicht |
| **Tablet / schmales Fenster** | `768 × 1024 px` | macOS Safari, Google Chrome | Spaltenumbruch der Filterleiste und Kennzahlen |
| **Mac Desktop** | `1280 × 800 px`, `1440 × 900 px` | macOS Safari, Google Chrome | Mehrspaltige Darstellung, Tastaturnavigation (`Tab`, `Shift+Tab`, `Enter`, `Space`, Pfeiltasten) |

Zusätzlich sichern deterministische Offline-Tests in [`tests/test_mobile_accessibility.py`](../tests/test_mobile_accessibility.py) den kompletten Bedienablauf ohne Hover, die Vollständigkeit aller Tooltip-Informationen außerhalb der Treemap sowie die WCAG-AA-Kontraste automatisiert ab. Offen ist die Prüfung in iOS Safari auf dem iPhone für die Zeitraumauswahl mit fünf Optionen (Heute bis Seit Kauf, seit PR #98) und für die Kennzahl-Kacheln „Größter Gewinner/Verlierer“ (Prozentwert groß, Ticker oder Name klein darunter, seit #102). Beides ist per Streamlit-AppTest geprüft. Die Kennzahl-Kacheln wurden zusätzlich mit synthetischen Daten in headless Chrome bei `1280 × 800` und `390 × 844 px` gerendert: Der Prozentwert blieb vollständig sichtbar, lange Namen wurden bei `1280 px` mit „…“ gekürzt.

## 2. Touch-Ziele, Umbruch und schmale Ansicht

- **Touch-Ziele (`>= 44 px`):** Alle interaktiven Bedienelemente im Depot (`Aktualisieren`-Button, Radio-Optionen für `Zeitraum`, `Instrumenttyp`, `Kategorie`, `Sortierung` sowie die ausklappbaren Bereiche `Positionsdetails ohne Hover` und `Datenstatus & Hinweise`) erhalten über `MOBILE_ACCESSIBILITY_CSS` in [`ui.py`](../src/portfolio_dashboard/ui.py) eine Mindesthöhe von `2.75rem` (`44 px` gemäß Apple iOS Human Interface Guidelines).
- **Umbruch (`<= 640 px`):** Radio-Gruppen (`div[role="radiogroup"]`), die Farblegende und mehrspaltige Blöcke (`stHorizontalBlock`) umbrechen auf schmalen Bildschirmen automatisch (`flex-wrap: wrap`), sodass kein Steuerknopf abgeschnitten wird.

## 3. Bedienung ohne Hover und Erreichbarkeit kleiner Positionen

Auf Touch-Geräten (iPhone) und bei reiner Tastaturnavigation steht kein Maus-Hover über Plotly-Kacheln zur Verfügung. Zudem können sehr kleine Positionen (z. B. `< 0,1 %` Depotanteil) in einer flächenproportionalen Treemap naturgemäß nur eine sehr kleine Kachel erhalten, und unbewertbare Positionen (`Wert (EUR)` unbekannt) besitzen keine Kachel.

Daher sind **alle wesentlichen Tooltip-Informationen vollständig ohne Hover** auf zwei komplementären Wegen zugänglich:

1. **Sortier- und filterbare Positionsübersicht (`render_positions_table`):**
   - Zeigt alle aktiven Positionen (inklusive Kleinstpositionen und unbewertbarer Positionen) mit `Instrument`, `Wert (EUR)` und den fünf Entwicklungen von `Seit Kauf (%)` bis `Heute (%)`; danach folgen die sechs technischen Kennzahlen ([TECHNICALS.md](TECHNICALS.md)), weitere Positionsdaten, Datenstand, Referenzdaten und Status.
   - Die technischen Kennzahlen stehen samt Trendregel, allen Unterstützungszonen, Kreuzungssignal und Gründen für „n. v.“ auch in den `Positionsdetails ohne Hover`, sodass die breitere Tabelle auf dem iPhone nicht horizontal gescrollt werden muss.
   - Über den Spaltenkopf `Wert (EUR)` lässt sich aufsteigend sortieren, um kleinste Positionen an die erste Stelle zu holen. Die drei Auswahlfelder darüber bieten Instrumenttyp, Kategorie und das Sortierfeld mit absteigender Standardsortierung.
2. **Umbrechenbare Detailkarten (`Positionsdetails ohne Hover`, `render_position_details`):**
   - Unterhalb der Tabelle stellt ein per Touch und Tastatur (`Tab` + `Enter`/`Space`) bedienbarer Bereich für jede gefilterte Position sämtliche Zeilen des Treemap-Tooltips sowie Kategorie, explizite Richtungsangabe (`Gewinn (+)`, `Verlust (−)`, `Unverändert (0,00 %)`, `Keine Kennzahl (n. v.)`) und Datenstatus als vertikal umbrechenden Text dar – ganz ohne horizontales Tabellen-Scrollen.

## 4. Kontraste, Vorzeichen und Tastaturbedienung

- **WCAG-AA-Farbkontrast (`>= 4,5 : 1`):**
  - Weiße Kachel- und Legendenschrift (`#ffffff`) erreicht auf allen Hintergrundfarben der symmetrischen Treemap-Skala – von maximalem Verlust (`#b3261e`, Kontrast `6,68 : 1`) über Neutral (`#5f6368`, Kontrast `6,10 : 1`) bis zu maximalem Gewinn (`#188038`, Kontrast `5,10 : 1`) sowie dem grauen `n. v.`-Status (`#3c4043`, Kontrast `10,40 : 1`) – durchgängig ein Kontrastverhältnis von mindestens `4,5 : 1` (WCAG 2.1 Level AA).
- **Information nie allein über Farbe:**
  - Jede Prozentangabe trägt ein explizites Vorzeichen (`+` bei positiven Werten, `-` bei negativen Werten, `0,00 %` bei unveränderten Werten, `n. v.` bei fehlender Kennzahl).
  - Die Farblegende und die `Positionsdetails ohne Hover` benennen zusätzlich die Richtung als Text (`Verlust`, `Gewinn`, `keine Kennzahl`).
- **Tastaturfokus:**
  - Alle nativen Steuerelemente und Expander zeigen bei `:focus-visible` einen kontrastreichen Fokusring (`2px solid #8ab4f8`, `outline-offset: 2px`).

## 5. Verbleibende technische Einschränkungen

1. **Einzelkacheln im Plotly-SVG nicht einzeln per `Tab` fokussierbar:**
   - Plotly rendert Treemap-Kacheln als SVG-Pfade ohne eigene HTML-`tabindex`-Knoten. Tastaturnutzer navigieren daher über die nativen Filter-/Sortierfelder, die Positionsübersicht und den Bereich `Positionsdetails ohne Hover`, die identische Daten aus demselben Bewertungs-Snapshot bereitstellen.
2. **Textausblendung in sehr kleinen Treemap-Kacheln:**
   - Bei Positionen mit sehr geringem EUR-Anteil reicht die Kachelfläche in der Grafik nicht für mehrzeiligen Text aus. Diese Positionen bleiben über Typ-/Kategoriefilter, Sortierung über die Spaltenköpfe, Tabelle und `Positionsdetails ohne Hover` uneingeschränkt erreichbar.
3. **Horizontales Scrollen der breiten Tabelle auf schmalen Bildschirmen (`<= 390 px`):**
   - Das vollständige Tabellenraster scrollt auf dem iPhone im Hochformat innerhalb seines Containers horizontal. Für eine scrollfreie Einspalten-Lesbarkeit auf schmalen Displays dient der direkt darunterliegende Bereich `Positionsdetails ohne Hover`.

## 6. Watchlist-Ansicht (#85)

Die Ansicht **Watchlist** ([WATCHLIST_VIEW.md](WATCHLIST_VIEW.md)) verwendet dieselben Bedienelemente und `MOBILE_ACCESSIBILITY_CSS` wie das Depot: Radio **Ansicht** und **Zeitraum** (vier Perioden), Suche, Auswahlfelder, Expander mit Mindesthöhe `2.75rem`, Umbruch der Radio-Gruppen und Spalten unter `640 px`. Alle Tabellenfelder, alle vier Perioden mit Herkunft und der Status stehen im Bereich **Watchlist-Details ohne Hover** als umbrechender Text bereit; Richtung und Herkunft sind nie nur farbig kodiert (Sheet-Wert, zwischengespeichert, `n. v.` stehen als Text). Die 11-spaltige Tabelle scrollt auf schmalen Viewports horizontal innerhalb ihres Containers.

Sichtprüfung (synthetische Demo, headless Chromium über Playwright): bei `1280 px` und `390 px` Breite kein horizontaler Seitenüberlauf, alle Radio-Optionen `44 px` hoch, Kennzahlen und Details vollständig lesbar. Offen bleibt wie bei Abschnitt 1 die Prüfung in iOS Safari auf dem iPhone.

## 7. Bereich „Innerer Wert“ unter Fundamental (#79)

Der Bereich ([VALUATION_OVERVIEW.md](VALUATION_OVERVIEW.md)) verwendet ausschließlich native Streamlit-Bedienelemente (Radio `Ansicht`, Segment `Bereich`, `Bestand` und `Darstellung`, Suchfeld, Auswahlfelder, Schaltflächen, Expander) und damit die Touch-Ziele `>= 44 px`, den Umbruch unter `640 px` und den Fokusring aus `MOBILE_ACCESSIBILITY_CSS`. Status, Quelle, Alter, manuelle Ergänzung, unvollständige Annahmen und nicht unterstütztes Modell stehen als Text in `Status`, `Datenstand` und den `Bewertungsdetails ohne Hover`; Richtung und Lage des Kurses sind Vorzeichen und Satz (`Kurs liegt unter dem Basiswert`), nie nur Farbe. Die 12-spaltige Tabelle scrollt auf schmalen Viewports horizontal; die Darstellung `Kompakt (Karten)` ersetzt sie durch umbrechenden Text ohne Hover und ohne horizontales Scrollen.

Sichtprüfung (synthetische Demo, headless Chromium über Playwright): bei `1280 px` und `390 px` Breite kein horizontaler Seitenüberlauf (auch in der kompakten Darstellung), alle Radio-Optionen `44 px` hoch, Kennzahlen, Tabelle und Karten vollständig lesbar. Offen bleibt wie bei Abschnitt 1 die Prüfung in iOS Safari auf dem iPhone.

## 8. Detail- und Annahmenansicht (#80)

Die Ansicht ([VALUATION_DETAIL.md](VALUATION_DETAIL.md)) verwendet ausschließlich native Widgets (Textfelder, Textbereiche, Datumsfeld, Radio, Auswahlfelder, Kontrollkästchen, Expander, Schaltflächen) mit Mindesthöhe `2.75rem`, Fokusring und Tab-Reihenfolge in Leserichtung. Jedes Feld trägt Einheit im Label; die Erklärung steht zusätzlich ohne Hover im Bereich `Felder und Einheiten erklärt`. Feldfehler stehen als Text `Fehler: …` unter dem Feld, nie nur als Farbe. Je Prognosejahr stehen die Felder zeilenweise in Leserichtung (EBIT/Steuersatz, D&A/Capex, ΔNWC) und stapeln sich unter `640 px`. Rechenweg und Sensitivität sind echte HTML-Tabellen (`st.table`, lesbar für Hilfstechnik) mit kurzen Zellen; `MOBILE_ACCESSIBILITY_CSS` verkleinert Schrift und Zellenabstand unter `640 px` und lässt Tabellen innerhalb ihres Kastens scrollen, nie die Seite. Operatoren am Zeilenanfang stehen als `zzgl.`/`abzgl.`, weil Streamlit Tabellenzellen als Markdown rendert.

Sichtprüfung (synthetische Demo, headless Chromium über Playwright): bei `1280 px` und `390 px` Breite kein horizontaler Seitenüberlauf (Dokument, Hauptbereich und alle sieben Tabellen innerhalb ihrer Breite; fünf Prognosejahre in der Rechenwegtabelle sichtbar), Editor, Rechenweg und Sensitivität lesbar. Tastatur: Eingabe in `WACC`, `Tab` bis `Szenario „Basis“ speichern`, `Enter` speichert (Revision 2). Offen bleibt wie bei Abschnitt 1 die Prüfung in iOS Safari auf dem iPhone.

## 9. Watchlist-Heatmap (#86)

Die Heatmap ([WATCHLIST_VIEW.md](WATCHLIST_VIEW.md#heatmap)) folgt den Regeln der Depot-Treemap: weiße Kachelschrift auf den Skalenfarben und dem grauen `n. v.` (Kontrast `>= 4,5 : 1`, getestet über dieselben Farben), Vorzeichen und Text (`+`/`-`, `n. v.`, `Sheet-Wert`, `zwischengespeichert`) statt reiner Farbcodierung. Plotly-Kacheln sind einzeln nicht per `Tab` fokussierbar; alle Werte stehen in der Tabelle und in `Watchlist-Details ohne Hover`. Bei vielen Einträgen oder schmalen Bildschirmen blendet die Grafik Kachelschrift unter 10 px aus (`uniformtext`), statt sie unleserlich zu verkleinern; die Legende umbricht unter `640 px`.

Sichtprüfung (synthetisch, headless Chromium über Playwright, Demo mit 6 und ein Prüfstand mit 250 erfundenen Einträgen): bei `1280 px` und `390 px` Breite kein horizontaler Seitenüberlauf; bei 250 Kacheln Text bei `1280 px` lesbar und bei `390 px` ausgeblendet; Tooltip bei Hover mit allen Feldern. Offen bleibt wie bei Abschnitt 1 die Prüfung in iOS Safari auf dem iPhone (Tippen auf eine Kachel für den Tooltip).

## 10. Handbuch und Hinweise mit ⓘ

Die Ansicht **Handbuch** ([HANDBOOK.md](HANDBOOK.md)) ist Fließtext mit Überschriften, Tabellen und Formeln; die Tabellen scrollen auf schmalen Viewports in ihrem Kasten. Das ⓘ neben komplexen Kennzahlen ist eine native Popover-Schaltfläche: gedämpft (`rgba(237, 239, 234, 0.45)` auf `#0F120F`, Kontrast über `3 : 1` für Bedienelemente), aber mit Trefferfläche `2.75rem × 2.75rem` (`44 px`) und dem Fokusring aus Abschnitt 4. Die Beschriftung „Erklärung im Handbuch: …“ ist nur für Screenreader sichtbar; Inhalt und Sprung öffnen sich per Tippen, `Enter` oder `Space`, nie per Hover. Der Sprung führt zum Abschnitt, „Zurück zu …“ steht direkt über dessen Überschrift.

## 11. Technik, Fundamental und Sentiment (#179)

Die drei Ansichten ([EXPLORATION.md](EXPLORATION.md)) verwenden ausschließlich native Streamlit-Bedienelemente: das Radio `Ansicht`, das Segment `Bereich` (sechs, vier bzw. vier Optionen), Auswahlfelder für Unternehmen, Vergleichswerte, Währung, Renditebasis und Zeitraum, Expander und den CSV-Download. Das Radio hat die Touch-Ziele `>= 44 px`; das Segment `Bereich` nutzt dasselbe Steuerelement wie die Zeitraumauswahl im Depot und teilt deren offene Prüfung in iOS Safari (Abschnitt 1). Die Themenkarten stehen auf breiten Bildschirmen im 2-Spalten-Raster und untereinander, sobald Streamlit die Spalten stapelt; die Signalkarte in Technik legt ihre Felder in drei Spalten, ebenfalls mit Umbruch unter `640 px`.

Jeder Wert ist ohne Hover erreichbar: Die Karte nennt ihre Kernaussage als Text, unter `Details` stehen weitere Panels, alle Werte als Tabelle und der CSV-Download. Fehlende Werte zeigen `n. v.` mit deutschem Grund, nie eine Null. Das ⓘ an Signalfeldern und Karten ist dieselbe Popover-Schaltfläche wie in Abschnitt 10 (`44 px`, Fokusring, Bedienung per Tippen, `Enter` oder `Space`) und führt zum passenden Handbuchabschnitt. Plotly-Grafiken sind wie die Treemap (Abschnitt 5) nicht einzeln per `Tab` fokussierbar; Tabelle und Download unter `Details` führen dieselben Zahlen.

Sichtprüfung: Für die Ansichten gibt es keine neuen Bildschirmfotos (#190). Offen bleibt die Prüfung bei `390 px` Breite für die Signalkarte und die neuen Karten von Trend & Marken, Momentum, Volatilität und Volumen sowie in iOS Safari auf dem iPhone. Die Bedienung (Ansichtswechsel, Bereichswechsel, Rückweg aus dem Handbuch) deckt das Streamlit-AppTest-Gerüst in [`tests/test_handbook.py`](../tests/test_handbook.py) und [`tests/test_exploration.py`](../tests/test_exploration.py) ab.
