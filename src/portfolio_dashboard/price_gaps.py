"""Select a valuation-only price for a journal database position."""

from collections.abc import Mapping
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal

from portfolio_dashboard.models import (
    DataWarning,
    Instrument,
    Provenance,
    QuoteUnit,
    Valuation,
    ValuationSource,
    ValueStatus,
)

JOURNAL_PRICE_NOTE = "journal_price_note"
StoredCloses = Mapping[tuple[str, str, QuoteUnit], Mapping[date, Decimal]]


def choose_journal_price(
    manual: Valuation | None,
    market: Valuation | None,
    instrument: Instrument,
    closes: StoredCloses,
    now: datetime,
) -> Valuation:
    """Choose the newest dated substitute, favoring a stored close on a tie.

    :param manual: Latest manual EUR price selected by the journal reader.
    :param market: Unavailable quote with any provider or FX diagnostics.
    :param instrument: Position instrument with verified listing metadata, if mapped.
    :param closes: Completed provider closes keyed by venue, symbol and quote unit.
    :param now: Aware refresh timestamp.
    :return: Substitute for valuation (subject to verified FX), or the missing price.
    """
    if manual is not None and manual.status is not ValueStatus.AVAILABLE:
        manual = None
    stamp = manual.provenance.observed_at if manual is not None else None
    manual_day = stamp.date() if stamp is not None else None
    warnings = market.warnings if market is not None else ()
    mapping = instrument.provider_mapping
    venue, unit = instrument.trading_venue, instrument.quote_unit
    if mapping is not None and venue is not None and unit is not None:
        stored = closes.get((venue, mapping.symbol, unit), {})
        close_day = max(
            (day for day, close in stored.items() if close.is_finite() and close > 0),
            default=None,
        )
        if close_day is not None and (manual_day is None or close_day >= manual_day):
            note = DataWarning(JOURNAL_PRICE_NOTE, f"Letzter Kurs vom {close_day:%d.%m.%Y}")
            return Valuation(
                stored[close_day], ValueStatus.AVAILABLE,
                Provenance(ValuationSource.STORED_CLOSE, now, provider=mapping.provider),
                unit, (*warnings, note),
            )
    if manual is not None:
        note = DataWarning(JOURNAL_PRICE_NOTE, (
            f"Letzter Kurs vom {manual_day:%d.%m.%Y}, von Hand"
            if manual_day is not None else "Kursstand unbekannt, von Hand"
        ))
        return replace(
            manual, provenance=Provenance(ValuationSource.JOURNAL_MANUAL, now),
            warnings=(*warnings, note),
        )
    return market if market is not None else Valuation(
        None, ValueStatus.MISSING, Provenance(ValuationSource.JOURNAL_MANUAL, now),
    )
