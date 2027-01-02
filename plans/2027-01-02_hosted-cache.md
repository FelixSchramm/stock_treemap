# Browser-Cache im Hosted-Dashboard (#507)

1. Die Cache-Freigabe an die versionierte Dateiauslieferung binden.
   Die Routentabelle prüft die Header für Besitzer und die Zugriffssperre
   für anonyme Aufrufe. HTML bleibt auch unter dem Asset-Pfad ohne Cache.
2. Den HTTP-Cache bei Abmeldung oder fehlender gültiger Sitzung leeren.
   Sitzungstests prüfen die Header bei Erfolg, Verlust und Ablehnung.
3. Zwei Seitenaufrufe und den Rücksprung nach dem Abmelden in Chromium
   mit synthetischen Daten prüfen. Die ETag-Tests sichern den Privatbetrieb ab.
