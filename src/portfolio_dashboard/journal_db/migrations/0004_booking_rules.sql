ALTER TABLE buchung ADD COLUMN pruefwert TEXT
    CHECK (length(pruefwert) = 64 AND pruefwert NOT GLOB '*[^0-9a-f]*');
ALTER TABLE buchung ADD COLUMN anfrage_id TEXT CHECK (anfrage_id <> '');

CREATE INDEX buchung_broker_ref ON buchung (konto_id, broker_ref)
    WHERE broker_ref IS NOT NULL AND broker_ref <> '';

CREATE TRIGGER buchung_broker_ref_gueltig BEFORE INSERT ON buchung
WHEN NEW.entfernt = 0 AND NEW.broker_ref IS NOT NULL AND NEW.broker_ref <> '' AND EXISTS (
    SELECT 1 FROM buchung_gueltig
    WHERE konto_id = NEW.konto_id AND broker_ref = NEW.broker_ref AND broker_ref <> '' AND txn_id <> NEW.txn_id
)
BEGIN
    SELECT RAISE(ABORT, 'buchung_broker_ref');
END;

CREATE UNIQUE INDEX buchung_anfrage ON buchung (konto_id, anfrage_id) WHERE anfrage_id IS NOT NULL;

CREATE TRIGGER buchung_anfrage_einmalig BEFORE INSERT ON buchung
WHEN NEW.anfrage_id IS NOT NULL AND EXISTS (
    SELECT 1 FROM buchung WHERE konto_id = NEW.konto_id AND anfrage_id = NEW.anfrage_id
)
BEGIN
    -- Also refuse INSERT OR REPLACE, which could otherwise delete an older version.
    SELECT RAISE(ABORT, 'buchung_anfrage');
END;

CREATE TRIGGER buchung_pruefwert BEFORE INSERT ON buchung
WHEN NEW.pruefwert IS NULL
BEGIN
    SELECT RAISE(ABORT, 'buchung_pruefwert');
END;
