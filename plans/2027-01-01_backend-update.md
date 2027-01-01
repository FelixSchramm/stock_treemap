# Plan für #657

1. Das private pytest-Verzeichnis neben den Releases anlegen und bei Erfolg, Testfehler und Signalabbruch entfernen. Stub-Tests prüfen den Pfad, die Rechte und den Erhalt benachbarter Verzeichnisse.
2. Nach dem Releasewechsel einen laufenden MCP-Dienst neu starten. Stub-Tests prüfen den Zeitpunkt, aktive, inaktive und fehlende Units sowie einen Neustartfehler.
3. Beide Betriebshandbücher aktualisieren. Die betroffenen Tests lokal mit Umask 0077 und einem Testpfad außerhalb des Checkouts prüfen. GitHub CI führt die vollständige Suite mit derselben Umask aus.
