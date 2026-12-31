# Analysebericht-Vertrag (Schema v1)

Dieses Dokument beschreibt das geschlossene, versionierte Austauschformat für
abgeschlossene KI-Aktieneinschätzungen (`src/portfolio_dashboard/analysis_report.py`).
Das Berichtsschema v1 ist bewusst unabhängig vom Modell-Antwortschema in
`docs/ADHOC_ANALYSIS.md` (`analysis_output.py`), sodass sowohl Web-Einschätzungen
als auch Exporte der Claude Value Analyse dasselbe kompakte Zielformat nutzen.

## Dateien

- Modell, Decoder, Encoder und Ingestionsbindung:
  [`src/portfolio_dashboard/analysis_report.py`](../src/portfolio_dashboard/analysis_report.py)
- Maschinenlesbares JSON-Schema (Draft 2020-12):
  [`docs/schemas/analysis_report_v1.schema.json`](schemas/analysis_report_v1.schema.json)
- Synthetisches Exportbeispiel für den Claude-Produzenten:
  [`docs/schemas/analysis_report_v1.example.json`](schemas/analysis_report_v1.example.json)

## Aufbau des geschlossenen Umschlags

Jeder Bericht auf oberster Ebene enthält genau diese elf Pflichtfelder; zusätzliche
Felder werden abgewiesen:

| Feld | Inhalt |
| --- | --- |
| `schema_version` | Konstante Ganzzahl `1` (kein Boolean). |
| `run_id` | Stabile Lauf-ID (`[A-Za-z0-9][A-Za-z0-9._:-]{0,127}`). |
| `completed_at` | Analysezeitpunkt als ISO-8601-UTC-Zeitstempel (`Z` oder `+00:00`). |
| `as_of` | Datenstand als `YYYY-MM-DD` oder ISO-8601-UTC-Zeitstempel. |
| `listing` | `name`, `symbol`, `venue`, `currency` (Handelswährung), optional `isin` und `share_form` (`share` oder `adr`). |
| `summary` | Nicht-leere Liste von Kernaussagen (`text` + `source_ids`). |
| `opportunities` | Liste von Chancen-Aussagen (darf leer sein). |
| `risks` | Liste von Risiko-Aussagen (darf leer sein). |
| `metrics` | Genau fünf Kennzahlen (s. u.). |
| `sources` | Nicht-leere Liste eindeutiger Quellen (`id`, `kind`, `label`, optional `url`, `published_at`, `reference`). |
| `scenarios` | Entweder drei beschriftete Szenarien oder ein expliziter Nicht-Verfügbarkeitsgrund. |

Server-IDs, Herkunft (`origin`), Archivierungszeitpunkt (`archived_at`),
Berechtigungen und Speicherstatus gehören **nicht** in den Berichtsinhalt. Erst bei
der Übernahme bindet `bind_report(report, origin=..., archived_at=...)` den Bericht
an `ReportOrigin` (`web_assessment` oder `claude_import`) und einen
serverseitigen UTC-Zeitstempel (`IngestedReport`).

## Kennzahlen (`metrics`)

Pflichtschlüssel:

- `last_close`: positiver Wert, Einheit `<currency>/share` passend zur Handelswährung (`listing.currency`).
- `market_cap`: positiver Wert, Einheit ISO-4217-Währungscode (`<CUR>`).
- `latest_annual_revenue`: Wert `>= 0`, Einheit ISO-4217-Währungscode (Berichtswährung bleibt getrennt von der Handelswährung).
- `revenue_yoy_growth`: Wert `> -1`, Einheit `"fraction"`.
- `eligible_fcf`: beliebige endliche Dezimalzahl (auch negativ), Einheit ISO-4217-Währungscode.

Für jede Kennzahl gilt:

- Ist `value` vorhanden: `unit`, `period` (`label`, `end`, optional `start <= end`), `provenance`, `as_of` und mindestens eine `source_id` sind Pflicht; `reason` muss fehlen oder `null` sein.
- Ist `value` gleich `null`: `reason` ist als nicht-leerer Text Pflicht; es wird niemals still auf `0` ergänzt. `provenance` und `as_of` bleiben Pflicht.

## Szenarien (`scenarios`)

- `status: "available"`: erfordert `origin`, `as_of` und `results` mit genau den
  drei Schlüsseln `cautious`, `base` und `optimistic`. Ein einzelnes Basisszenario
  wird abgewiesen. Jedes Ergebnis trägt `value_per_share >= 0`, `unit`
  (`<CUR>/share`, in allen drei Szenarien identisch) und mindestens eine `source_id`.
- `status: "unavailable"`: erfordert `origin` und einen nicht-leeren `reason`
  (optional `source_ids` und `as_of`). Ein Feld `results` ist unzulässig.

## Sicherheits- und Prüfregeln

- Maximalgröße `256 KiB` UTF-8.
- Abgewiesen werden unbekannte `schema_version`, doppelte JSON-Schlüssel (auf jeder
  Ebene), nicht-endliche Zahlen (`NaN`, `Infinity`, `-Infinity`), Booleans als
  Zahlen, fehlerhafte oder nicht-UTC-Zeitstempel, doppelte oder hängende
  Quellenverweise, unerlaubte Felder, ungültige ISINs/Währungen/Einheiten,
  Steuerzeichen, BiDi-Steuerzeichen und isolierte Surrogate.
- Quellen-URLs akzeptieren ausschließlich absolute `https://`-Adressen mit Host
  und ohne Zugangsdaten (`username`, `password`, `@`, Backslash oder Leerzeichen
  sind verboten). Quellen vom Typ `web` erfordern eine solche URL. Links dienen
  nur der Zuordnung und werden niemals abgerufen.
- Zahlen werden exakt als `Decimal` geparst und ohne Fließkomma-Rundung wieder
  serialisiert.
