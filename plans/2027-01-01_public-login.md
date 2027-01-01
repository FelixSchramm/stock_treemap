# Öffentlicher Einstieg und Anmeldung (#559)

1. Öffentliche Seite und ihre Dateien beim Hosted-Einstieg registrieren. Die
   Routenprüfung belegt, dass Depot, Downloads und Hintergrundaufgaben
   weiterhin eine Besitzeranmeldung brauchen.
2. Beide Anmeldewege über das modulare Firebase SDK und die Sitzungs-API
   anbinden. Offline-Doppel prüfen CSRF, Mehrfachklicks, Fehler, Aufräumen
   und erlaubte Ansichten.
3. Beide Bildschirmbreiten mit synthetischen Zuständen im Browser prüfen.
   Die betroffenen Testdateien und Ruff lokal ausführen.
