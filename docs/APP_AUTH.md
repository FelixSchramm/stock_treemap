# Identitätsvertrag für Web-Produkte

Der Server übergibt `parse_identity_config()` seine Einstellungen. Fehlt
`APP_AUTH_MODE` und sind keine `APP_AUTH_*`-Werte gesetzt, bleibt der bisherige
Einstieg aktiv. `private` wählt den privaten Betrieb explizit und weist
Produkteinstellungen zurück. `demo` verwirft die Produkteinstellungen und
benötigt keine Zugangsdaten. Ein unbekannter Modus oder eine unvollständige
Hosted-Konfiguration führt zu einem Konfigurationsfehler.

Für `APP_AUTH_MODE=hosted` sind folgende Servereinstellungen erforderlich.

| Einstellung | Wert |
| --- | --- |
| `APP_AUTH_PRODUCT_KEY` | Eindeutiger Schlüssel je Produkt. Er beginnt mit einem ASCII-Kleinbuchstaben und enthält bis zu 63 Kleinbuchstaben, Ziffern und Bindestriche insgesamt. |
| `APP_AUTH_PROVIDER_PROJECT` | Eigenes Projekt beim Identitätsanbieter für jedes Produkt. |
| `APP_AUTH_ORIGIN` | HTTPS-Origin mit DNS-Namen (keine IP-Adresse) genau in der Schreibweise des Browsers, ohne Schrägstrich am Ende. Standardport 443 entfällt. |
| `APP_AUTH_DISPLAY_NAME` | Anzeigename des Produkts. |
| `APP_AUTH_LOGO`, `APP_AUTH_THEME` | Kennungen für Logo und Gestaltung, die der Web-Host auflöst. |

`HostedProductSettings.browser` ist für die Ausgabe an den Browser vorgesehen.
Der Server behält die konfigurierte Origin und den aus dem Produktschlüssel
abgeleiteten Cookie-Namen. Zugangsdaten des Providers und eine etwaige
Besitzerbindung verwalten Provider-Adapter und Web-Host separat.

`SessionOperations` bindet einen Provider-Adapter an genau ein Produkt und
Projekt. Der Adapter prüft das Provider-Token beim Sitzungstausch und liefert
nach einer erfolgreichen Sitzungsprüfung Aussteller, Subjekt, Produkt und
E-Mail-Verifikationsstatus. Der Web-Host entscheidet anhand der verifizierten
Identität über Rollen und Datenzugriff und entfernt beim lokalen Abmelden
das Sitzungscookie.
