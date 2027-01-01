# Journalabgleich (#488)

1. Export und gültige SQLite-Buchungen durch denselben FIFO-Ledger auswerten. Ein synthetischer Import mit Teilverkauf, Rückkauf, Umbuchung und Knock-out muss im Abgleich null Abweichungen ergeben.
2. Ledger-Ergebnisse und Eingabedaten pro Instrument exakt vergleichen. Tests prüfen Cent-Differenzen, Dezimalskalen und Fehlercodes je Instrument.
3. Die Datenbank schreibgeschützt lesen und den Detailbericht wie den Export privat ablegen. CLI-Tests prüfen Ausgaben, Dateirechte und die Pfadsperre.
