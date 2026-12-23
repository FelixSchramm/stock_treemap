# Themenkarten in der Web-App

Unter „Technik › Trend & Marken“ wählt die Analyse-API das gespeicherte Thema
zum Unternehmen und Zeitraum. Die Karte zeigt die Schlusskurse und gleitenden
Durchschnitte mit Legende, Unterstützungs- und Widerstandszonen sowie die
gespeicherten Kreuzsignale. Über den Diagrammpunkt oder mit den Pfeiltasten
lassen sich einzelne Tage ablesen.

„Momentum“ (RSI, MACD, relative Stärke), „Volatilität“ (Bollinger-Bänder, ATR
mit Stop-Niveau) und „Volumen“ (Kerzen, relatives Volumen, OBV, Volumenprofil)
zeigen ihre Themen auf dieselbe Weise. „Rendite & Risiko“ folgt später.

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
Punktwolken, Kerzen und Volumenprofile mit der jeweils hinterlegten Datums-,
Zahlen- oder Kategorieachse.
Die gespeicherten CI-Farbnamen gelten in beiden Farbschemata. Tabellen erscheinen
direkt in der Karte. Bei einem Diagramm öffnet „Details“ die Tabelle mit den
gespeicherten Zeilen oder den Werten der gezeichneten Reihen. „CSV herunterladen“
exportiert diese Daten im UTF-8-Format mit Komma als Trennzeichen.
Die Analyse-API liefert die formatierten Wertzellen für Tabelle und Diagrammwerte.
Die ursprünglichen Werte bleiben für SVG-Koordinaten und CSV verfügbar.

Bei fehlenden Analysedaten zeigt die Karte den gespeicherten deutschen Grund.
Unbekannte Diagrammarten erhalten einen Hinweis am jeweiligen Panel.
