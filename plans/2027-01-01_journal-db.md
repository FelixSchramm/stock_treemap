# Plan für #483

1. Paket `journal_db` mit `open_journal`, Orts- und Rechteprüfung nach dem Muster von `identity/store.py` und Lauf nummerierter SQL-Dateien. Prüfen: neue und erneut geöffnete Datei, jede Ablehnung mit fester Meldung.
2. Fehlerwege: defekte Migration, neuere und fremde Datei, Parallelöffnen, Upgrade mit erhaltenen Zeilen und Fremdschlüsseln; alles mit temporären Datenbanken.
3. D1-Sperrliste als Test, `docs/JOURNAL_DB.md` und ADR 0018. Nur `tests/test_journal_db.py` und Ruff lokal, volle Suite auf GitHub.
