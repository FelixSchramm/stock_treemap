# Technik › Volatilität (#188)

1. Bollinger-Bänder und Wilder-ATR aus der geladenen Historie in Handelswährung berechnen. Handgerechnete Beispiele prüfen Bandbreite, Kurslücke, ATR-Start und Glättung. Der Squeeze setzt 126 Bandbreiten einschließlich der aktuellen Sitzung voraus und markiert auch Gleichstände.
2. Karten 34 und 35 unter „Volatilität“ einbinden. Tests prüfen Zeitraum, Einheiten, Squeeze-Marker, Stop-Linie und Hinweise bei fehlenden Daten. Das zweite Bollinger-Panel steht unter „Details“.
3. Handbuchabschnitte 4.12 und 4.13 ergänzen. Demo-Navigation und Handbuch-Links mit AppTest prüfen, danach `uv run --locked ruff check .` und `uv run --locked pytest` ausführen.
