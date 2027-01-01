# Plan für #556

1. Verifizierte Principals vor jedem Speicherzugriff an Produkt und Aussteller binden. Ablehnung und Isolation mit synthetischen Konten prüfen.
2. Zuordnungen in einem separaten, versionierten SQLite-Speicher anlegen. Parallelzugriff, Neustart, Schema 0 auf 1, Integritätsregeln und Rollback mit temporären Datenbanken prüfen.
3. Pfadvorgaben und Wiederherstellung dokumentieren. Gezielte Tests und Ruff ausführen.
