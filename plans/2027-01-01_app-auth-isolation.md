# Nachweis der Konto- und Produkttrennung (#562)

1. Zwei synthetische Produkte mit eigenen Einstellungen, Kontospeichern und
   Gestaltung über die echte FastAPI-Factory aufbauen. Beide teilen sich ein
   synthetisches SDK, das fremde Token annimmt, damit die Trennung der App
   selbst geprüft wird.
2. Für jeden Sitzungszustand Status und Ladezugriffe der privaten Lese-,
   Schreib-, Cache- und Dateipfade prüfen.
3. Kontowechsel in TestClient und Offline-Chromium durchspielen, einschließlich
   verzögerter Antwort, Rückkehr aus dem Verlauf und Browser-Speicher.
4. Demo und direkten Privatbetrieb ohne Provider prüfen. Lokal nur die
   betroffenen Testdateien und Ruff ausführen. Die vollständige Suite läuft für
   den Pull Request auf GitHub.
