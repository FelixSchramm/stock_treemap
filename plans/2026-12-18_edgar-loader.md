# EDGAR in der Bewertung (#215)

1. EDGAR für geprüfte US-Listings über den geschützten Ladepfad anbinden und je UTC-Tag speichern. Tests prüfen Börsenauswahl, Zugriff, Tageswechsel und Fehler.
2. Bis zu drei zusammenhängende Geschäftsjahre mit den benötigten EDGAR-NWC-Stichtagen auswählen. Tests prüfen Herkunft, fehlende Werte und den Wechsel zwischen den Quellen mit gespeicherten Szenarien.
3. Abweichungen und Fehlercode in der Detailansicht anzeigen, die beiden Fachseiten aktualisieren und `uv run --locked ruff check .` sowie `uv run --locked pytest` ausführen.
