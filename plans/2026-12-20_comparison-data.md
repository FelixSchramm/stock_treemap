# Vergleichsdaten je Unternehmen (#209)

1. Die Demo-Ausgabe der Themen 5, 6, 7, 8 und 13 vor der Umstellung für beide
   Währungen, beide Renditebasen und alle vier Zeitfenster festhalten.
2. Kursreihen, Monatsrenditen, Drawdowns, Risikozeilen und Marktvergleiche je
   Unternehmen in ein serialisierbares Format überführen. Die Risikozeile
   und der Marktvergleich nutzen den Kalender des Unternehmens.
3. Die Vergleichsthemen aus gespeicherten Varianten zusammensetzen und den
   vorhandenen App-Einstieg auf diese Überlagerung umstellen.
4. Die Referenzen nach der JSON-Rundreise vergleichen. Kürzere Historien,
   Lücken, fehlende Benchmarks und die Importgrenze gezielt prüfen.
5. `uv run --locked ruff check .` und `uv run --locked pytest` ausführen.

Im Review die eingefrorenen Referenzen gegen den Basisbranch prüfen. Die
Regressionsfälle für versetzte Abrufmonate, explizite Kurslücken, ein Unternehmen
mit nur einem Kurs und ungültige Benchmark-Kurse vor und nach der Korrektur
ausführen.
