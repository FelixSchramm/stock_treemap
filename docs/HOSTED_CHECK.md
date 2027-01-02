# Betriebsprüfung der Hosted-App

Führe die Prüfung vom Rechenworker oder vor der Freigabe einer neuen Version
aus. Als URL dient derselbe HTTPS-Origin wie in `APP_AUTH_ORIGIN`, optional mit
abschließendem `/`.

```bash
uv run --frozen python -m portfolio_dashboard.web.hosted_check "$DEPOT_HOSTED_CHECK_URL"
```

Die Prüfung verwendet nur anonyme GET-Anfragen und folgt keiner Weiterleitung.
Sie prüft die TLS-Zertifikatskette und den Hostnamen, die öffentliche Antwort
`ok` von `/health`, das Anmeldeformular, die Umleitung von `/dashboard` auf `/`
und die 401-Antworten der privaten APIs für die Hauptansichten. Für alle
geprüften Antworten erwartet sie `private, no-store` ohne `ETag` und
`Last-Modified`. Die Antwortzeitgrenze liegt bei zwei Sekunden pro Anfrage.
Der Socket hat ein Inaktivitätslimit von fünf Sekunden. Kommt in dieser Zeit
keine Verbindung zustande oder antwortet die Plattform mit 502, 503 oder 504,
lautet der Befund `UNREACHABLE`.

Der Exitcode ist `0` bei `OK`, `1` bei einem Befund und `2` bei
`INVALID_URL` oder `INVALID_ARGUMENTS`. `PRIVATE_OPEN` steht unter den
Befunden immer an erster Stelle. Weitere Befundcodes sind `TLS_INVALID`,
`CACHE_POLICY`, `PRIVATE_STATUS`, `UNREACHABLE`, `HEALTH_INVALID`,
`SIGN_IN_INVALID` und `SLOW_RESPONSE`. Die Prüfung gibt feste Codes und
Texte aus.

## Wiederkehrende Prüfung

Die Vorlagen `deploy/depot-hosted-check.service.template` und
`deploy/depot-hosted-check.timer.template` sind für einen systemd-Benutzertimer
auf dem Rechenworker vorgesehen. Sie verwenden dessen bestehendes Checkout
und die Worker-Konfiguration. Der Timer prüft alle 15 Minuten. Der Eintrag
`DEPOT_HOSTED_CHECK_URL` gehört in die lokale Datei
`~/.config/depot-hosted-check.env`. Die Vorlagen werden manuell als
`depot-hosted-check.service` und `depot-hosted-check.timer` übernommen.

Mit den vorhandenen Einstellungen `TELEGRAM_BOT_TOKEN` und
`TELEGRAM_CHAT_ID` sendet der Rechenworker pro Befundcode und Berliner
Kalendertag eine Telegram-Nachricht. Erfolgreich zugestellte Meldungen werden
in der vorhandenen Datenbank unter `DEPOT_DB_PATH` vermerkt. Bei einem Fehler
beim Zugriff auf den Warnspeicher erscheint zusätzlich `ALERT_UNAVAILABLE`.
