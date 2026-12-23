# Aktualisierungsaufträge für das Pi-Backend (#201)

1. Vorhandene Aktualisierungsschritte unter der gemeinsamen Sperre ausführen und
   mit synthetischen Daten Schrittwahl, Unternehmensfilter und Export prüfen.
2. R2- und lokale Aufträge gemeinsam validieren und nach ihrem Zeitstempel
   verarbeiten. Statusübergänge, Zusammenfassung, Tageslimit und Wiederaufnahme
   nach einem Fehler mit Fake-S3 und temporärer Hauptdatenbank prüfen.
3. Den täglichen Einstieg für die Stale-Data-Prüfung vorbereiten. Zeitzone,
   Sperrverhalten und Status-Aufbewahrung testen, dann Ruff und die gesamte
   Testsuite mit `--locked` ausführen.
