# Plan für #580

1. Marktquellzeiten für Kurse und Stimmung mit dem Marktstand speichern. Den Laufstart für die bestehende Sitzungslogik erhalten.
2. Ausfälle des Yahoo-Kursabrufs, ergänzte Schlusskurse und übernommene Stimmungswerte mit synthetischen Daten bis ins Manifest prüfen. Den Export älterer Marktstände und das Zurückrollen eines fehlgeschlagenen Schreibvorgangs abdecken.
3. Die Backend-Tests für Märkte und Export sowie Ruff lokal ausführen. Die vollständige Testsuite läuft im GitHub-PR.
