# Selbstregistrierung, Bestätigung und Passwort-Zurücksetzen (#560)

1. Den Firebase-Adapter um Registrierung, Bestätigungs- und Rücksetz-E-Mail
   erweitern; ohne bestätigte Adresse entsteht kein Token.
2. Die Ansichten im Auth-Panel ergänzen, mit der konfigurierten Origin als
   Rücksprungziel. Offline-Doppel prüfen Validierung, Drosselung, doppelte
   Registrierung, Kontokollision und gleiche Rückmeldung beim Zurücksetzen.
3. Beide Bildschirmbreiten mit Tastaturbedienung im Browser prüfen.
