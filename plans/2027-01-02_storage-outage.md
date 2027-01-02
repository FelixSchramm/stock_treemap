# Speicherausfall im Hosted-Dashboard (#504)

1. Einen vollständigen Stand im Arbeitsspeicher halten und nach einem
   Abruffehler erst nach einer Pause erneut lesen. Tests mit Fake-R2 prüfen
   unvollständige Veröffentlichungen, Schemafehler und die Wiederherstellung.
2. Den Ausfall über die vorhandenen Status- und Ansichtsantworten melden.
   Hosted-Tests prüfen die Besitzeransichten, das steigende Datenalter und
   einen Kaltstart mit anschließender Wiederherstellung.
3. Die betroffenen Testdateien und Ruff lokal ausführen. Die vollständige
   Test-Suite läuft auf GitHub.
