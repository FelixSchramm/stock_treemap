CREATE VIEW dim_instrument AS
SELECT konto_id, isin, name, typ, aktienform, anteilsklasse, basiswert_isin, kategorie, waehrung
FROM instrument;

CREATE VIEW dim_konto AS
SELECT konto_id
FROM konto;

CREATE VIEW dim_datum AS
SELECT datum FROM buchung_gueltig
UNION
SELECT datum FROM kurs_manuell WHERE datum IS NOT NULL;

CREATE VIEW fakt_buchung AS
SELECT konto_id, txn_id, fassung, isin, datum, art,
    -- Prefix the sign without converting exact decimal text to a SQLite number.
    CASE WHEN art IN ('Verkauf', 'Ausbuchung') THEN '-' || stueck ELSE stueck END AS stueck_signiert,
    betrag_eur, gebuehr_eur, steuern_eur, kurs_eur
FROM buchung_gueltig;
