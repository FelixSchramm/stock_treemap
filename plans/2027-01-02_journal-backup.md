# Verschlüsselte Journalsicherung (#489)

1. Nach einem schreibenden Import eine konsistente SQLite-Kopie verschlüsseln und im privaten Verzeichnis als ausstehend ablegen. Mit synthetischem Import, Fake-R2 und Wiederholung prüfen.
2. Sicherungen ausstehend hochladen und nach UTC-Zeit aufbewahren. Einen simulierten Ausfall, einen verlorenen Upload-Bescheid und die Aufbewahrungsgrenzen prüfen.
3. Schlüsselanlage, Wiederherstellung und Probe in die Journal-CLI aufnehmen. Zeilen und FIFO-Ergebnis, Fehlerfälle, Dateirechte und unveränderte Zielpfade an temporären Dateien prüfen. Die Anleitung anhand der CLI prüfen.
