# Skill-Probe, Einrichtung und Rückbau der Anmeldung (#563)

1. Ein zweites synthetisches Produkt nur über die gelieferten Adapter und Einstellungen zusammensetzen
   und Lücken im Skill `skills/implement-app-auth/SKILL.md` ergänzen.
2. `docs/APP_AUTH_SETUP.md` für Betreiber schreiben, aus `WEB_APP.md` und `APP_AUTH.md` verlinken.
   Aktuelle Grenzen mit den offiziellen Firebase-Seiten abgleichen.
3. Einstieg, Sicherungsbefehl und Abschalten aus der Anleitung offline prüfen
   (`tests/test_app_auth_guide.py`). Lokal nur die betroffenen Testdateien und Ruff ausführen, die
   vollständige Suite läuft auf GitHub.
