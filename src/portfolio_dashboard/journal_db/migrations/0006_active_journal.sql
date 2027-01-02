CREATE TABLE journal_aktiv (
    singleton INTEGER NOT NULL PRIMARY KEY CHECK (singleton = 1),
    aktiv_seit TEXT NOT NULL CHECK (strftime('%Y-%m-%dT%H:%M:%SZ', aktiv_seit, '+0 seconds') IS aktiv_seit)
) WITHOUT ROWID;
