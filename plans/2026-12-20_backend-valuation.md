# Vorberechnung von „Innerer Wert“ (#197)

1. Geprüfte Listings mit Depot und Watchlist speichern und die vorhandenen Bewertungsregeln im Backend aufrufen. Exakten DCF-Wert, Kursvergleich, fehlende Annahmen und Detaildaten im SQLite-Rundlauf prüfen (AC1–AC3).
2. Berichtssätze sonntags und nach den gespeicherten Ergebnisterminen aktualisieren. Die abruflose Wiederverwendung und den Datenstand nach einem Fehler mit synthetischen Ergebnisterminen prüfen (AC4).
3. Die Backend-Kommandozeile in separaten Prozessen ohne Streamlit sowie die bestehenden Schutzprüfungen der privaten Ablage ausführen. Die vollständige Testsuite und Ruff ausführen (AC5).
