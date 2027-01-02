# Hosted-Web-Container (#508)

1. Das Docker-Ziel `web` mit dem Hosted-Einstieg und Firebase bauen. CI prüft
   Start ohne Einstellungen, schreibgeschützten Betrieb und den Image-Inhalt.
   Ein Build ohne Zielangabe prüft den bestehenden Streamlit-Startbefehl.
2. Den Prozesscheck öffentlich registrieren. Die Hosted-Tests prüfen die feste
   Antwort bei Speicherausfall und den Besitzerzugriff mit beiden Snapshot-Schemas.
3. Die Betriebsanleitung um Startparameter, Image-Digests und die Reihenfolge
   für Aktualisierung und Rückweg ergänzen.
