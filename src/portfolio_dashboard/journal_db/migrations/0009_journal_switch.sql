CREATE TABLE journal_wechsel (
    singleton INTEGER NOT NULL PRIMARY KEY CHECK (singleton = 1),
    konto_id INTEGER NOT NULL REFERENCES konto (konto_id),
    aktiv_seit TEXT NOT NULL CHECK (strftime('%Y-%m-%dT%H:%M:%SZ', aktiv_seit, '+0 seconds') IS aktiv_seit),
    buchung_stand TEXT NOT NULL CHECK (json_valid(buchung_stand) AND json_type(buchung_stand) = 'object'),
    kurs_stand TEXT NOT NULL CHECK (json_valid(kurs_stand) AND json_type(kurs_stand) = 'object'),
    watchlist_stand TEXT NOT NULL CHECK (json_valid(watchlist_stand) AND json_type(watchlist_stand) = 'object'),
    instrument_stand TEXT NOT NULL CHECK (json_valid(instrument_stand) AND json_type(instrument_stand) = 'array'),
    exportiert_am TEXT CHECK (
        exportiert_am IS NULL OR strftime('%Y-%m-%dT%H:%M:%SZ', exportiert_am, '+0 seconds') IS exportiert_am
    ),
    export_stand TEXT,
    CHECK ((exportiert_am IS NULL AND export_stand IS NULL) OR (exportiert_am IS NOT NULL AND export_stand IS NOT NULL))
) WITHOUT ROWID;
