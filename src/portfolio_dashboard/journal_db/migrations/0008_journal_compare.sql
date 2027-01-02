CREATE TABLE journal_vergleich (
    konto_id INTEGER NOT NULL REFERENCES konto (konto_id),
    datum TEXT NOT NULL CHECK (strftime('%Y-%m-%d', datum, '+0 days') IS datum),
    ergebnis TEXT NOT NULL CHECK (ergebnis IN ('ok', 'abweichung')),
    abweichungen INTEGER NOT NULL CHECK (typeof(abweichungen) = 'integer' AND abweichungen >= 0),
    codes TEXT NOT NULL CHECK (json_valid(codes) AND json_type(codes) = 'object'),
    import_neu INTEGER NOT NULL CHECK (typeof(import_neu) = 'integer' AND import_neu >= 0),
    import_geaendert INTEGER NOT NULL CHECK (typeof(import_geaendert) = 'integer' AND import_geaendert >= 0),
    import_unveraendert INTEGER NOT NULL CHECK (typeof(import_unveraendert) = 'integer' AND import_unveraendert >= 0),
    import_fehlend INTEGER NOT NULL CHECK (typeof(import_fehlend) = 'integer' AND import_fehlend >= 0),
    import_abgelehnt INTEGER NOT NULL CHECK (typeof(import_abgelehnt) = 'integer' AND import_abgelehnt >= 0),
    laeufe INTEGER NOT NULL DEFAULT 1 CHECK (typeof(laeufe) = 'integer' AND laeufe > 0),
    geprueft_am TEXT NOT NULL CHECK (strftime('%Y-%m-%dT%H:%M:%SZ', geprueft_am, '+0 seconds') IS geprueft_am),
    CHECK ((ergebnis = 'ok' AND abweichungen = 0) OR (ergebnis = 'abweichung' AND abweichungen > 0)),
    PRIMARY KEY (konto_id, datum)
) WITHOUT ROWID;
