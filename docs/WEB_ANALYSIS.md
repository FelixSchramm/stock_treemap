# Themenkarten in der Web-App

Unter „Technik › Trend & Marken“ wählt die Analyse-API das gespeicherte Thema
zum Unternehmen und Zeitraum. Die Karte zeigt die Schlusskurse und gleitenden
Durchschnitte mit Legende, Unterstützungs- und Widerstandszonen sowie die
gespeicherten Kreuzsignale. Über den Diagrammpunkt oder mit den Pfeiltasten
lassen sich einzelne Tage ablesen.

Der Renderer unter `web/static/js/theme.js` liest Titel, Kernaussage, Hinweis und
Quelle aus `ThemeData`. Das SVG-Kit zeichnet Linien, Balken, gestapelte Balken und
Punktwolken mit der jeweils hinterlegten Datums-, Zahlen- oder Kategorieachse.
Die gespeicherten CI-Farbnamen gelten in beiden Farbschemata. Tabellen erscheinen
direkt in der Karte. Bei einem Diagramm öffnet „Details“ die Tabelle mit den
gespeicherten Zeilen oder den Werten der gezeichneten Reihen. „CSV herunterladen“
exportiert diese Daten im UTF-8-Format mit Komma als Trennzeichen.
Die Analyse-API liefert die formatierten Wertzellen für Tabelle und Diagrammwerte.
Die ursprünglichen Werte bleiben für SVG-Koordinaten und CSV verfügbar.

Bei fehlenden Analysedaten zeigt die Karte den gespeicherten deutschen Grund.
Unbekannte Diagrammarten erhalten einen Hinweis am jeweiligen Panel.
