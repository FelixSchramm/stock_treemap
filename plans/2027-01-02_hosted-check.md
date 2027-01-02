# Betriebsprüfung der Hosted-App (#509)

1. Öffentliche Endpunkte, Zugriffssperren, Cache-Header und Antwortzeiten
   anonym über HTTPS prüfen. Ein Fake-Transport prüft Codes, Reihenfolge
   und die Behandlung von Weiterleitungen und sensiblen Werten.
2. Betriebswarnungen über die bestehende Telegram-Anbindung senden. Eine
   temporäre Datenbank prüft die Unterdrückung doppelter Meldungen.
3. Die Hosted-App mit synthetischem Speicher und einer nachgestellten
   Anmeldung in Chromium bei 390 und 1280 Pixeln durchlaufen.
