# Eingefrorener Journalimport (#487)

1. Konfigurierte Bereiche mit der vorhandenen Nur-Lese-Sitzung erfassen. Ein Test prüft Anfragen, Dezimalwerte und Dateirechte mit einer simulierten Sitzung.
2. Tabellen mit den vorhandenen Parsern auswerten, den resultierenden Buchungsstand prüfen und Änderungen unter einer Schreibsperre übernehmen. Synthetische SQLite-Tests prüfen Probelauf, Wiederholung, Fassungen, Entfernungen und atomare Ablehnung.
3. Das Upgrade auf das vorhandene Schema getrennt proben und Wiederherstellung sowie private Ablage dokumentieren. Lokal laufen nur die betroffenen Testdateien.

Der Import setzt eine initialisierte Datenbank mit aktuellem Schema voraus. Die Watchlist braucht eine explizite ISIN eines bekannten Instruments. Preiszeilen werden je Instrument und Kurstag abgeglichen, bei mehreren Zeilen gilt die letzte.
