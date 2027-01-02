ALTER TABLE watchlist ADD COLUMN aktiv INTEGER NOT NULL DEFAULT 1 CHECK (aktiv IN (0, 1));
ALTER TABLE watchlist ADD COLUMN fassung INTEGER NOT NULL DEFAULT 1 CHECK (fassung > 0);

CREATE TABLE kurs_manuell_anfrage (
    konto_id INTEGER NOT NULL,
    anfrage_id TEXT NOT NULL,
    isin TEXT NOT NULL,
    nummer INTEGER NOT NULL,
    ablauf TEXT NOT NULL,
    PRIMARY KEY (konto_id, anfrage_id),
    FOREIGN KEY (konto_id, isin, nummer) REFERENCES kurs_manuell (konto_id, isin, nummer)
) WITHOUT ROWID;

CREATE TABLE watchlist_kandidat (
    konto_id INTEGER NOT NULL,
    isin TEXT NOT NULL,
    symbol TEXT NOT NULL,
    handelsplatz TEXT NOT NULL,
    waehrung TEXT NOT NULL,
    PRIMARY KEY (konto_id, isin),
    FOREIGN KEY (konto_id, isin) REFERENCES watchlist (konto_id, isin)
) WITHOUT ROWID;
