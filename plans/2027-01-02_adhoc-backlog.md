# Duplikatprüfung im Ad-hoc-Worker (#447)

1. Dateizugriffe für einen synthetischen Auftragsstapel zählen und die
   Modellstarts am Tageslimit prüfen.
2. Abgeschlossene Einschätzungen unter `llm.lock` nach Fakten-ID indizieren.
   Neue Abschlüsse direkt erfassen und den Index nach der Archivierung beim
   nächsten Sperrabschnitt neu laden.
3. Duplikate nach Abschluss im selben Lauf und durch einen zweiten Worker
   prüfen. Die gezielten Worker-Tests und Ruff lokal ausführen.
