CREATE TABLE watchlist (
    konto_id INTEGER NOT NULL,
    isin TEXT NOT NULL,
    notiz TEXT,
    provisional INTEGER NOT NULL CHECK (provisional IN (0, 1)),
    PRIMARY KEY (konto_id, isin),
    FOREIGN KEY (konto_id, isin) REFERENCES instrument (konto_id, isin)
) WITHOUT ROWID;

CREATE TABLE kurs_manuell (
    konto_id INTEGER NOT NULL,
    isin TEXT NOT NULL,
    nummer INTEGER NOT NULL CHECK (typeof(nummer) = 'integer' AND nummer > 0),
    datum TEXT,
    kurs_eur TEXT NOT NULL,
    quelle TEXT NOT NULL CHECK (quelle IN ('hand', 'import')),
    erfasst_am TEXT NOT NULL,
    PRIMARY KEY (konto_id, isin, nummer),
    FOREIGN KEY (konto_id, isin) REFERENCES instrument (konto_id, isin)
) WITHOUT ROWID;

CREATE INDEX kurs_manuell_aktuell ON kurs_manuell (konto_id, isin, datum DESC, erfasst_am DESC, nummer DESC);

CREATE TRIGGER kurs_manuell_nummer BEFORE INSERT ON kurs_manuell
WHEN NEW.nummer <> 1 + COALESCE((
    SELECT MAX(nummer) FROM kurs_manuell WHERE konto_id = NEW.konto_id AND isin = NEW.isin
), 0)
BEGIN
    SELECT RAISE(ABORT, 'kurs_manuell_nummer');
END;

CREATE TRIGGER kurs_manuell_update BEFORE UPDATE ON kurs_manuell
BEGIN
    SELECT RAISE(ABORT, 'kurs_manuell_update');
END;

CREATE TRIGGER kurs_manuell_delete BEFORE DELETE ON kurs_manuell
BEGIN
    SELECT RAISE(ABORT, 'kurs_manuell_delete');
END;

CREATE TABLE derivat (
    konto_id INTEGER NOT NULL,
    isin TEXT NOT NULL,
    richtung TEXT NOT NULL CHECK (richtung IN ('Long', 'Short')),
    hebel_kauf TEXT NOT NULL,
    basiswert_kauf TEXT NOT NULL,
    fx_kauf TEXT NOT NULL,
    kurs_kauf_eur TEXT NOT NULL,
    basiswert_jetzt TEXT NOT NULL,
    fx_jetzt TEXT NOT NULL,
    PRIMARY KEY (konto_id, isin),
    FOREIGN KEY (konto_id, isin) REFERENCES instrument (konto_id, isin)
) WITHOUT ROWID;

-- A reserved number outlives the instrument row.
CREATE TABLE instrument_intern (
    konto_id INTEGER NOT NULL REFERENCES konto (konto_id),
    isin TEXT NOT NULL CHECK (isin GLOB 'X-[0-9][0-9][0-9][0-9][0-9]*'
        AND substr(isin, 3) NOT GLOB '*[^0-9]*'),
    PRIMARY KEY (konto_id, isin)
) WITHOUT ROWID;

INSERT INTO instrument_intern (konto_id, isin)
SELECT konto_id, isin FROM instrument
WHERE isin GLOB 'X-[0-9][0-9][0-9][0-9][0-9]*' AND substr(isin, 3) NOT GLOB '*[^0-9]*';

CREATE INDEX instrument_intern_nummer ON instrument_intern (
    konto_id, length(ltrim(substr(isin, 3), '0')), ltrim(substr(isin, 3), '0')
);

CREATE TRIGGER instrument_intern_insert AFTER INSERT ON instrument
WHEN NEW.isin GLOB 'X-*'
BEGIN
    SELECT RAISE(ABORT, 'instrument_intern_format')
    WHERE NEW.isin NOT GLOB 'X-[0-9][0-9][0-9][0-9][0-9]*' OR substr(NEW.isin, 3) GLOB '*[^0-9]*';
    SELECT RAISE(ABORT, 'instrument_intern_listing')
    WHERE NEW.yahoo_symbol IS NOT NULL OR NEW.geprueft IS NOT NULL;
    SELECT RAISE(ABORT, 'instrument_intern_reuse')
    WHERE EXISTS (SELECT 1 FROM instrument_intern WHERE konto_id = NEW.konto_id AND isin = NEW.isin);
    INSERT INTO instrument_intern (konto_id, isin) VALUES (NEW.konto_id, NEW.isin);
END;

CREATE TRIGGER instrument_intern_identity BEFORE UPDATE ON instrument
WHEN (OLD.isin GLOB 'X-*' OR NEW.isin GLOB 'X-*')
    AND (NEW.isin <> OLD.isin OR NEW.konto_id <> OLD.konto_id)
BEGIN
    SELECT RAISE(ABORT, 'instrument_intern_identity');
END;

CREATE TRIGGER instrument_intern_listing BEFORE UPDATE OF yahoo_symbol, geprueft ON instrument
WHEN NEW.isin GLOB 'X-*' AND (NEW.yahoo_symbol IS NOT NULL OR NEW.geprueft IS NOT NULL)
BEGIN
    SELECT RAISE(ABORT, 'instrument_intern_listing');
END;

CREATE TRIGGER instrument_intern_update BEFORE UPDATE ON instrument_intern
BEGIN
    SELECT RAISE(ABORT, 'instrument_intern_update');
END;

CREATE TRIGGER instrument_intern_delete BEFORE DELETE ON instrument_intern
BEGIN
    SELECT RAISE(ABORT, 'instrument_intern_delete');
END;
