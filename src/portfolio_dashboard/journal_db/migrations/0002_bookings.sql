CREATE TABLE konto (
    konto_id INTEGER PRIMARY KEY
);

INSERT INTO konto (konto_id) VALUES (1);

CREATE TABLE instrument (
    konto_id INTEGER NOT NULL REFERENCES konto (konto_id),
    isin TEXT NOT NULL,
    name TEXT NOT NULL,
    typ TEXT NOT NULL CHECK (typ IN ('Aktie', 'ETF', 'Derivat')),
    aktienform TEXT CHECK (aktienform IS NULL OR (typ = 'Aktie' AND aktienform IN ('share', 'adr'))),
    anteilsklasse TEXT CHECK (anteilsklasse IS NULL OR typ = 'ETF'),
    basiswert_isin TEXT,
    kategorie TEXT,
    google_symbol TEXT,
    yahoo_symbol TEXT,
    yahoo_handelsplatz TEXT,
    waehrung TEXT,
    geprueft TEXT,
    PRIMARY KEY (konto_id, isin)
);

CREATE TABLE buchung (
    konto_id INTEGER NOT NULL REFERENCES konto (konto_id),
    txn_id TEXT NOT NULL CHECK (txn_id GLOB 'T[0-9][0-9][0-9][0-9][0-9]*'
        AND substr(txn_id, 2) NOT GLOB '*[^0-9]*'),
    fassung INTEGER NOT NULL CHECK (typeof(fassung) = 'integer' AND fassung > 0),
    datum TEXT NOT NULL,
    isin TEXT NOT NULL,
    art TEXT NOT NULL CHECK (art IN ('Kauf', 'Sparplan', 'Verkauf', 'Einbuchung', 'Ausbuchung')),
    stueck TEXT NOT NULL,
    kurs_eur TEXT,
    gebuehr_eur TEXT,
    steuern_eur TEXT,
    betrag_eur TEXT,
    bezug_txn_id TEXT,
    broker_ref TEXT,
    notiz TEXT,
    erfasst_am TEXT NOT NULL,
    grund TEXT,
    entfernt INTEGER NOT NULL CHECK (entfernt IN (0, 1)),
    PRIMARY KEY (konto_id, txn_id, fassung),
    FOREIGN KEY (konto_id, isin) REFERENCES instrument (konto_id, isin)
-- With a rowid, INSERT OR REPLACE on that number would delete a version without firing a trigger.
) WITHOUT ROWID;

-- Compare digit strings by their significant length first, even beyond SQLite's integer range.
CREATE INDEX buchung_nummer ON buchung (
    konto_id, length(ltrim(substr(txn_id, 2), '0')), ltrim(substr(txn_id, 2), '0')
);

CREATE TRIGGER buchung_fassung BEFORE INSERT ON buchung
WHEN NEW.fassung <> 1 + COALESCE((
    SELECT MAX(fassung) FROM buchung WHERE konto_id = NEW.konto_id AND txn_id = NEW.txn_id
), 0)
BEGIN
    -- This also prevents INSERT OR REPLACE from rewriting a version.
    SELECT RAISE(ABORT, 'buchung_fassung');
END;

CREATE TRIGGER buchung_update BEFORE UPDATE ON buchung
BEGIN
    SELECT RAISE(ABORT, 'buchung_update');
END;

CREATE TRIGGER buchung_delete BEFORE DELETE ON buchung
BEGIN
    SELECT RAISE(ABORT, 'buchung_delete');
END;

CREATE VIEW buchung_gueltig AS
SELECT b.*
FROM buchung AS b
WHERE b.entfernt = 0 AND b.fassung = (
    SELECT MAX(v.fassung) FROM buchung AS v WHERE v.konto_id = b.konto_id AND v.txn_id = b.txn_id
);
