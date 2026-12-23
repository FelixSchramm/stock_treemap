# Snapshot-Reader für Depot, Watchlist und Märkte (#203)

1. Manifest, SQLite-Kerndatei und jüngere Live-Dateien mit dem vorhandenen Codec laden. Fake-R2 und der Verzeichnisexport prüfen Quellen, Cache, Kompatibilität und exakte EUR-Werte.
2. Die drei Ansichten nach der bisherigen Zugriffssperre mit den gespeicherten Bündeln verbinden. AppTest prüft Ansichten, Indexdetail, Datenstand und Schemahinweis ohne IP-Netzwerk.
3. Alter und gespeicherte Laufmeldungen über den Ansichten anzeigen. Uhrtests prüfen den Unterschied zwischen Mittwoch und Montag nach dem Wochenende. Ruff und die vollständige Testsuite prüfen den PR-Stand.
