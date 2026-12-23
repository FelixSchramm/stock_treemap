# Themenkarten in der Web-App

Unter „Technik › Trend & Marken“ wählt die Analyse-API das gespeicherte Thema
zum Unternehmen und Zeitraum. Die Karte zeigt die Schlusskurse und gleitenden
Durchschnitte mit Legende, Unterstützungs- und Widerstandszonen sowie die
gespeicherten Kreuzsignale. Über den Diagrammpunkt oder mit den Pfeiltasten
lassen sich einzelne Tage ablesen.

„Momentum“ (RSI, MACD, relative Stärke), „Volatilität“ (Bollinger-Bänder, ATR
mit Stop-Niveau), „Volumen“ (Kerzen, relatives Volumen, OBV, Volumenprofil) und
„Rendite & Risiko“ zeigen ihre Themen auf dieselbe Weise.

Unter „Fundamental“ gilt das für „Geschäft“, „Kapital & Bilanz“, „Bewertung“ und
„Meldungen“. „Innerer Wert“ folgt in einem späteren Schritt.

Unter „Sentiment“ zeigen „Analysten“, „Ergebnisse & Erwartungen“, „Eigentümer &
Insider“ und „Optionen“ ihre Themen ebenso. Analysten- und Optionsdaten sind
Momentaufnahmen, keine Zeitreihe; ihr Datum ist wie in der Streamlit-App der
„Datenstand“ in der Statusleiste. Ein Thema ohne passende Daten, etwa die
Optionsvolatilität ohne Optionsketten, zeigt den gespeicherten Grund.

## Meldungen

„Meldungen“ zeigt die SEC-Einreichungen als Tabelle, wie in der Streamlit-App ohne
laufende Nummer (auch im CSV). „Dokument öffnen“ lädt das Dokument in einem neuen
Tab (`rel=noopener`). Für ein Unternehmen außerhalb der USA zeigt die Karte den
gespeicherten Grund „Noch nicht angebunden“.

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
