# Import von Claude-Wertanalysen (Vorschau und Bestätigung)

Dieses Dokument beschreibt die beiden geschützten Endpunkte zur strukturierten
Übernahme abgeschlossener Claude-Wertanalysen im Berichtsformat v1
(`src/portfolio_dashboard/web/report_import.py`, Issue #542).

## Endpunkte

Beide Routen sind nur aktiv, wenn `REPORTS_ENABLED=1` gesetzt ist und der
Demo-Modus aus ist. Sie unterliegen derselben Zugriffs- und CSRF-Grenze wie alle
anderen Schreibvorgänge (`docs/ANALYSIS_REPORT_ACCESS.md`): direktes privates
Netz ohne Proxy-Header, erlaubter `Host`, gültige Besitzeranmeldung, exakter
`Origin`, gültiger `X-Report-CSRF`-Header und aktivierter `REPORTS_WRITER_ENABLED=1`.
Ist kein privater Berichtsspeicher konfiguriert, antworten beide Routen mit `503`.

### `POST /api/reports/import/preview`

- Nimmt ein abgeschlossenes JSON-Dokument gemäß Schema v1 (`docs/ANALYSIS_REPORT.md`)
  als UTF-8 (`Content-Type: application/json`, optional `charset=utf-8`) entgegen.
- Erzwingt ein Streaming-Limit von **256 KiB** auch ohne `Content-Length`
  (Chunked-Uploads); größere Nutzlasten liefern `413`.
- Legt **keinen** Bericht, keine Watchlist-Aktion und keine R2-Operation an.
  Wird die Vorschau verworfen, entsteht keine dauerhafte Wirkung.
- Gibt Name, Handelsplatz/Kürzel/Währung (mit Status `provisional`), Datum
  (`completed_at`, `as_of`), Zusammenfassung, Chancen, Risiken, Kennzahlen,
  Quellen, optionalen DCF-Ursprung (`dcf_origin` und `scenarios`) sowie die
  beabsichtigte Watchlist-Wirkung (`watchlist_effect`) zurück.
- Wurde der Bericht zu dieser `run_id` bereits gelöscht, meldet
  `watchlist_effect.action` den Konflikt `deleted_replay`. Alle drei
  `creates_*`-Angaben sind `false`. Berichts-ID und Identitätsstatus des
  gelöschten Berichts werden nicht ausgegeben. Die Importmaske sperrt die
  Bestätigung und zeigt den Löschhinweis.
- Erzeugt ein opakes `preview_token`, gebunden an den SHA-256-Hash der
  normalisierten Berichtsdaten, die verifizierte `owner_ref` und eine
  Gültigkeit von **10 Minuten** (`expires_at`). Der Speicher hält nur
  inhaltsfreie Metadaten und ist in der Größe begrenzt (`MAX_PREVIEWS = 64`).

### `POST /api/reports/import/confirm`

- Nimmt exakt dieses geschlossene JSON-Objekt entgegen (ebenfalls mit hartem
  Streaming-Limit von **256 KiB** über den gesamten Request-Body):
  `{"preview_token": "...", "confirmed": true, "report": { ... }}`.
- Zusätzliche Felder (z. B. gefälschte `origin`, `report_id`, `archived_at`
  oder `verified_identity`), doppelte Schlüssel auf beliebiger Ebene, fehlende
  oder nicht-boolesche Bestätigung (`confirmed !== true`) sowie ungültiges
  Schema werden mit `422` und sicheren deutschen Feldmeldungen abgewiesen.
- Prüft `preview_token` auf Gültigkeit, Ablaufzeit (< 10 Minuten), identische
  `owner_ref` (`403`) und identischen kanonischen Berichts-Hash (`409`).
- Validiert den Bericht beim Commit vollständig erneut und bindet ihn
  ausschließlich serverseitig an `origin = "claude_import"` und den aktuellen
  UTC-Archivierungszeitpunkt. Die Handelsplatz-Zuordnung bleibt immer
  `provisional` (`verified_identity=None`), auch wenn eine ISIN angegeben ist.
- Speichert Bericht, Watchlist-Intention (`pending`) und unabhängige
  R2-Replikationsaufgabe (`pending`) atomar über `AnalysisReportRepository`.
- Ein identischer Wiederholungslauf innerhalb der Vorschau-Frist liefert `200`
  mit demselben Bericht (`created: false`), derselben Intention und derselben
  R2-Aufgabe. Dieselbe `run_id` mit verändertem Inhalt liefert `409`; ein bereits
  gelöschter Schlüssel liefert ebenfalls `409`.

## Sicherheits- und Ausgaberegeln

- **Keine Modell- oder Netzwerkaufrufe**: Keine Claude-API, kein URL-Abruf,
  kein Chat-Scraping, kein PDF-Parsing und kein Drive-Zugriff.
- **Sichere Textausgabe**: Alle JSON-Antworten tragen `Cache-Control: private, no-store`,
  `Referrer-Policy: no-referrer` und `X-Content-Type-Options: nosniff`.
  Zeichen wie `<`, `>`, `&`, `\u2028` und `\u2029` werden auf der Leitung als
  JSON-Unicode-Escapes (`\u003c`, `\u003e`, `\u0026` usw.) ausgegeben, sodass
  rohes HTML/Skript niemals wörtlich im Antwort-Body steht und Klartext nach dem
  JSON-Parsing unverfälscht erhalten bleibt.
- **Aktive Links und Zitate**: Nur absolute `https://`-Quellen-URLs ohne
  Zugangsdaten werden akzeptiert; `javascript:`, `data:`, `http://` und
  hängende oder doppelte Quellenverweise schlagen mit `422` fehl.
- **Sichere Fehlermeldungen**: `ReportValidationError` wird auf feste deutsche
  Texte abgebildet; unbekannte oder doppelte Schlüsselnamen sowie rohe
  Nutzlastwerte werden niemals zurückgespiegelt.
