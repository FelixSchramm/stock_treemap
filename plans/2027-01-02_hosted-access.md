# Hosted-Zugriffsschutz (#558)

1. Öffentliche Startseite, freigegebenes Symbol und Sitzungsrouten vor den
   übrigen Hosted-Pfaden freigeben. Die Routentests prüfen Status und Ladezugriffe.
2. Besitzeranmeldung, Origin, CSRF, Gegenstelle und Job-Schlüssel offline prüfen.
   Ein zweites synthetisches Konto versucht denselben Job-Schlüssel zu verwenden.
3. Bedingte Anfragen und Downloads prüfen. Lokal nur die betroffenen Testdateien
   und Ruff ausführen. Die vollständige Suite läuft für den Pull Request auf GitHub.
