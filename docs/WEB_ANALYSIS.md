# Themenkarten in der Web-App

Über den Karten stehen Name, Kürzel und Handelswährung des Unternehmens und die gespeicherten
Kennzahlen. `GET /api/analysis/navigation` nennt je Unterbereich unter `controls`, welche Felder
(`compare`, `currency`, `total`, `months`) dort wirken; nur diese zeigt die App. Ohne `compare` in der
Adresse gelten die Vergleichswerte aus `comparisons` von `GET /api/companies`, ein leeres `compare=`
heißt „kein Vergleich“. Glossar (ohne „Kennzahlen“) und „Bedienung und Einordnung“ liefert `GET /api/analysis-help`. Die
Überschrift jeder Karte öffnet ihren [Begriff](HANDBOOK.md#begriffe-in-der-web-app).

Unter „Technik › Trend & Marken“ wählt die Analyse-API das gespeicherte Thema
zum Unternehmen und Zeitraum. Die Karte zeigt die Schlusskurse und gleitenden
Durchschnitte mit Legende, Unterstützungs- und Widerstandszonen sowie die
gespeicherten Kreuzsignale. Über den Diagrammpunkt oder mit den Pfeiltasten
lassen sich einzelne Tage ablesen.

„Momentum“ (RSI, MACD, relative Stärke), „Volatilität“ (Bollinger-Bänder, ATR
mit Stop-Niveau), „Volumen“ (Kerzen, relatives Volumen, OBV, Volumenprofil) und
„Rendite & Risiko“ zeigen ihre Themen auf dieselbe Weise.

Unter „Fundamental“ gilt das für „Geschäft“, „Kapital & Bilanz“, „Bewertung“ und
„Meldungen“. „Innerer Wert“ ist eine eigene Ansicht, siehe unten.

Unter „Sentiment“ zeigen „Analysten“, „Ergebnisse & Erwartungen“, „Eigentümer &
Insider“ und „Optionen“ ihre Themen ebenso. Analysten- und Optionsdaten sind
Momentaufnahmen, keine Zeitreihe; ihr Datum ist wie in der Streamlit-App der
„Datenstand“ in der Statusleiste. Ein Thema ohne passende Daten, etwa die
Optionsvolatilität ohne Optionsketten, zeigt den gespeicherten Grund.

## Innerer Wert

„Fundamental › Innerer Wert“ zeigt wie die Streamlit-App die gespeicherte
[Bewertungsübersicht](VALUATION_OVERVIEW.md): Kennzahlen zur Abdeckung, die
2×2-Matrix, die Tabelle mit denselben Spalten, ausgeschlossene Produktarten und
Datenstatus. Unternehmensauswahl und Analyse-Steuerleiste gibt es hier nicht.

`GET /api/valuation` nimmt `scope` (Bestand), `q` (Suche), `show` (Anzeige),
`sort` und `order` (Reihenfolge) mit den Werten der Streamlit-Auswahlfelder. Der
Server filtert und sortiert selbst, weil Kennzahlen und Matrix der Auswahl folgen
und der Browser nichts formatiert. Ein anderer Wert ergibt 422; ohne
Bewertungsdaten antwortet der Endpunkt mit `available: false` und `message`.
Die Suche fragt den Server erst 250 ms nach dem letzten Buchstaben. Die Tabelle
zeichnet wie die [Watchlist](WATCHLIST_VIEW.md#web-app) zuerst 20 Zeilen und den
Rest nach **Alle anzeigen**.

Statt der Streamlit-Auswahl „Darstellung“ öffnet ein Tipp auf eine Tabellenzeile
das Detail-Blatt mit der gespeicherten [Bewertung](VALUATION_DETAIL.md#web-app-237)
und allen Angaben der Zeile als Text. Die Kennzahl „Mit Modellwert“ ist in
der Zeile darunter erklärt. Matrixfelder stehen ab 1024 px zu zweit nebeneinander.
Dort lassen sich auch die
[Annahmen bearbeiten und speichern](VALUATION_DETAIL.md#editor-in-der-web-app-239).

## Meldungen

„Meldungen“ zeigt die SEC-Einreichungen als Tabelle, wie in der Streamlit-App ohne
laufende Nummer (auch im CSV). „Dokument öffnen“ lädt das Dokument in einem neuen
Tab (`rel=noopener`). Für ein Unternehmen außerhalb der USA, einen ADR oder eine
ungeprüfte Aktienform zeigt die Karte den gespeicherten Grund „Noch nicht angebunden“
([Regeln](EXPLORATION.md)).

## Rendite, Risiko und Vergleichsfirmen

„Rendite & Risiko“ zeigt den Kurs in Euro, den indexierten Vergleich (Start = 100),
die Monatsrenditen, den Verlust seit dem Hoch, die Risikotabelle und den Vergleich
mit den US-Benchmarks. Bis zu drei Vergleichsfirmen erscheinen als weitere Linien,
Zeilen der Heatmap und Zeilen der Tabelle.

## Heatmap und Wasserfall

Die Heatmap schreibt in jede Zelle den gespeicherten Text und färbt sie von Grau am
Mittelpunkt zu Rot am unteren und Grün am oberen Ende des gespeicherten Bereichs;
Werte darüber hinaus behalten die Endfarbe. Eine Legende nennt beide Enden. Ein Tipp
auf eine Zelle oder die Pfeiltasten nennen Zeile, Spalte und den genaueren Wert,
eine Lücke ihren Grund. Sind die Spalten für ihre Texte zu schmal, etwa zwölf Monate
am Telefon, tauschen Zeilen und Spalten.

Der Wasserfall zeichnet die laufende Summe wie die Streamlit-App: Ein absoluter
Schritt setzt sie, ein relativer verschiebt sie (Farbe `up` oder `down`), ein
Summenschritt zeigt sie. Über jedem Balken steht der gespeicherte Text. Fehlt ein
Wert, bleiben die davon abhängigen Balken leer.

## Kerzen und Volumenprofil

Eine Kerze mit Schlusskurs ab der Eröffnung ist hohl in der Farbe `up`, darunter
gefüllt in der Farbe `down`; das Volumen steht in der unteren Fläche. Die Ablesung
nennt Eröffnung, Hoch, Tief und Schluss. Ein Tag, dem einer der vier Kurse fehlt,
hat keine Kerze.

Das Volumenprofil zeigt links die Schlusskurse und rechts je Preisstufe einen
Balken auf derselben Kursachse. Die gespeicherten Farben kennzeichnen den Point of
Control (POC) und die Value Area. Die Value Area ist zusätzlich im Kursteil
hinterlegt, POC und aktueller Kurs sind als beschriftete Linien gezeichnet. Ein
Tipp auf einen Balken oder die Pfeiltasten nach oben und unten nennen Preisspanne
und Volumen der Stufe. Die Texte dazu liefert die Analyse-API.

## Renderer

Der Renderer unter `web/static/js/theme.js` liest Titel, Kernaussage, Hinweis und
Quelle aus `ThemeData`. Das SVG-Kit zeichnet Linien, Balken, gestapelte Balken,
Punktwolken, Kerzen, Volumenprofile, Heatmaps und Wasserfälle mit der jeweils
hinterlegten Datums-, Zahlen- oder Kategorieachse.
Ein Kategoriename an der Achse (etwa Analystenhaus oder Eigentümer), der den
vorherigen überdecken würde, entfällt; die Ablesung und die Tabelle nennen ihn.
Kurszonen strecken die Achse eines Liniendiagramms nicht: Was außerhalb des sichtbaren
Kursbereichs liegt, wird abgeschnitten. Überdecken sich Beschriftungen von Zonen und
Linien, bleibt die wichtigere stehen (Linien und die hervorgehobene nächste Zone).
Die gespeicherten CI-Farbnamen gelten in beiden Farbschemata. Tabellen erscheinen
direkt in der Karte. Bei einem Diagramm öffnet „Details“ die Tabelle mit den
gespeicherten Zeilen oder den Werten der gezeichneten Reihen. „CSV herunterladen“
exportiert diese Daten im UTF-8-Format mit Komma als Trennzeichen.
Die Analyse-API liefert die formatierten Wertzellen für Tabelle und Diagrammwerte.
Gleitkommazahlen einer Tabelle erscheinen wie in Streamlit mit höchstens vier
Nachkommastellen, sehr kleine Werte unter 0,0001 und exakte Dezimalwerte ungekürzt.
Die ursprünglichen Werte bleiben für SVG-Koordinaten und CSV verfügbar.

Bei fehlenden Analysedaten zeigt die Karte den gespeicherten deutschen Grund.
Unbekannte Diagrammarten erhalten einen Hinweis am jeweiligen Panel.
