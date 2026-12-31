# Auflösung von Watchlist-Kandidaten (#543)

`src/portfolio_dashboard/watchlist_identity.py` implementiert die reine,
offline-fähige Entscheidungstabelle vor jeder Änderung am Google Sheet
([DATA_SOURCE.md](DATA_SOURCE.md), [ADR 0011](adr/0011-watchlist.md),
[ADR 0012](adr/0012-sheet-datenmodell.md) samt Umsetzungsnachtrag).

## Grundsätze

- Keine Live-Lese- oder Schreibzugriffe, keine abgeleitete ISIN, keine
  automatische Freigabe und kein automatisches `geprueft`-Datum.
- Eine gültige gelieferte ISIN wird zuerst gegen `Instrumente` geprüft. Ohne
  ISIN erfolgt höchstens ein vorläufiger Abgleich über das exakte Tupel
  `(yahoo_symbol, yahoo_handelsplatz, waehrung)`.
- Vorläufige Treffer (`provisional_match`) bleiben strukturell von
  `verified_instrument_id` getrennt.
- Namen, Ticker und Zeilennummern sind nie ein Schlüssel. Ein Depotbestand allein
  gilt nicht als Watchlist-Mitgliedschaft.
- Derivate, unvollständige Angaben, widersprüchliche ISINs, Währungen,
  Handelsplätze, Aktienformen (`share` vs. `adr`), ETF-Anteilsklassen sowie
  ähnliche reine Namenszeilen werden mit `needs_review` angehalten.

## Ergebnisse (`ResolutionAction`)

| Aktion | Bedeutung |
| --- | --- |
| `already_present` | Kompatible Watchlist-Zeile existiert bereits (auch nach neuer Analyse oder als formelgebundene Zeile). |
| `add_watchlist_existing_instrument` | Bestehendes Instrument (geprüft oder ungeprüft) außerhalb der Watchlist wird unverändert wiederverwendet. |
| `add_watchlist_candidate` | Unbekanntes Listing mit eindeutigem, vollständigem Tupel ohne ISIN: nur ungeprüfter Watchlist-Kandidat, kein Eintrag in `Instrumente`. |
| `propose_instrument_and_watchlist` | Neue gültige ISIN mit vollständigen Stammdaten: Vorschlag für ein ungeprüftes Instrument (`verified_on=None`) samt Watchlist-Eintrag. |
| `needs_review` | Konflikt, Lücke, nicht unterstütztes Wertpapier oder ungeeignetes Sheet-Layout; keine automatische Änderung. |

## Layout-Prüfung (`WatchlistLayout`)

- `has_isin_column=False`: ISIN-gebundene Vorschläge werden angehalten
  (`layout_missing_isin_column`).
- `has_mapping_columns=False`: Kandidaten ohne ISIN werden angehalten
  (`layout_missing_mapping_columns`).
- `formula_backed_mapping=True`: Bei bestehenden oder neuen ISINs bleiben die
  Formelspalten `Yahoo-Symbol`, `Handelsplatz` und `Währung` im
  `WatchlistProposal` leer (`preserve_formula_columns=True`); Kandidaten ohne
  ISIN werden angehalten (`formula_layout_requires_isin`), damit keine Formeln
  überschrieben werden.
