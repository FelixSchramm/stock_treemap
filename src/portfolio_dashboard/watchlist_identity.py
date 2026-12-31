"""Pure decision table for resolving Watchlist candidates (#543).

Decides whether an assessment listing already exists on the Watchlist tab,
reuses an existing ``Instrumente`` row unchanged, proposes an unverified
Watchlist candidate (without creating an ``Instrumente`` row), proposes a new
unverified ``Instrumente`` row together with a Watchlist entry, or holds for
owner review.

Strict boundaries (ADR 0011, ADR 0012 and addendum, ``docs/DATA_SOURCE.md``):
- No live reads, writes, network calls, inferred ISINs, registry promotion or
  automatic ``geprueft`` dates.
- Existing ISINs are checked first; exact ``(symbol, venue, currency)`` tuples
  yield provisional matches only, kept strictly separate from
  ``verified_instrument_id``.
- Names, tickers and row numbers are never keys.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from portfolio_dashboard.analysis_report import ReportListing
from portfolio_dashboard.analysis_report_store import IdentityStatus
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.local_source import DEPOT_VENUES
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.sheet_tables import InstrumentRecord, _isin, verified_listings
from portfolio_dashboard.watchlist_sheet import (
    _CURRENCY,
    _SYMBOL,
    EXCHANGES,
    WatchlistItem,
    WatchlistRowStatus,
)

# Noise tokens stripped only when checking for similar name-only rows to flag review.
_LEGAL_AND_FORM_NOISE = frozenset({
    "ag",
    "se",
    "inc",
    "corp",
    "corporation",
    "co",
    "company",
    "ltd",
    "limited",
    "plc",
    "nv",
    "sa",
    "ab",
    "asa",
    "oyj",
    "gmbh",
    "kgaa",
    "holding",
    "holdings",
    "group",
    "adr",
    "ads",
    "share",
    "shares",
    "ord",
    "ordinary",
    "class",
})

_WATCHLIST_VENUE_CURRENCIES: dict[str, str] = {
    venue: currency or DEPOT_VENUES[venue]
    for venue, (_, _, currency) in EXCHANGES.items()
}

_EXPLANATIONS: dict[str, str] = {
    "already_present_verified": (
        "Kompatibler Watchlist-Eintrag mit geprüfter ISIN ist bereits vorhanden."
    ),
    "already_present_provisional": (
        "Kompatibler Watchlist-Eintrag ist bereits vorhanden (nur vorläufiger Abgleich)."
    ),
    "already_present_provisional_formula": (
        "Kompatible formelgebundene Watchlist-Zeile ist bereits vorhanden "
        "(nur vorläufiger Abgleich)."
    ),
    "reuse_existing_verified_instrument": (
        "Geprüftes Instrument existiert bereits; wird unverändert in die Watchlist übernommen."
    ),
    "reuse_existing_unverified_instrument": (
        "Ungeprüftes Instrument existiert bereits; wird unverändert in die Watchlist übernommen."
    ),
    "new_unverified_candidate": (
        "Unbekanntes Listing mit eindeutigem, vollständigem Tupel ohne ISIN; "
        "nur als ungeprüfter Watchlist-Kandidat vorschlagen."
    ),
    "new_unverified_instrument": (
        "Gültige ISIN mit vollständigen Stammdaten fehlt in Instrumente; "
        "ungeprüften Eintrag (ohne geprueft-Datum) und Watchlist-Zeile vorschlagen."
    ),
    "unsupported_security_type": (
        "Derivate und nicht unterstützte Wertpapierarten erhalten keine Watchlist-Zuordnung."
    ),
    "incompatible_share_metadata": (
        "Aktienform und ETF-Anteilsklasse widersprechen sich oder dem Wertpapiertyp."
    ),
    "invalid_isin": "ISIN ist ungültig; manuelle Prüfung erforderlich.",
    "invalid_symbol": "Yahoo-Symbol ist ungültig; manuelle Prüfung erforderlich.",
    "unsupported_venue": "Handelsplatz wird nicht unterstützt; manuelle Prüfung erforderlich.",
    "invalid_currency": "Handelswährung ist kein gültiger ISO-4217-Code.",
    "symbol_venue_conflict": (
        "Yahoo-Symbol und Handelsplatz widersprechen sich (Symbolendung bzw. US-Schreibweise)."
    ),
    "currency_venue_conflict": (
        "Handelswährung widerspricht der erforderlichen Währung des Handelsplatzes."
    ),
    "incomplete_listing_tuple": (
        "Listing-Angabe unvollständig (Symbol, Handelsplatz und Währung erforderlich)."
    ),
    "duplicate_instrument_isin": (
        "ISIN kommt in Instrumente mehrfach vor; manuelle Bereinigung erforderlich."
    ),
    "duplicate_watchlist_isin": (
        "ISIN kommt in der Watchlist mehrfach vor; manuelle Bereinigung erforderlich."
    ),
    "duplicate_symbol_conflict": (
        "Yahoo-Symbol ist in Instrumente mehrfach oder widersprüchlich zugeordnet."
    ),
    "duplicate_watchlist_symbol": (
        "Yahoo-Symbol kommt in der Watchlist mehrfach vor; manuelle Prüfung erforderlich."
    ),
    "ambiguous_symbol_venue": (
        "Dasselbe Symbol ist mit abweichendem Handelsplatz hinterlegt."
    ),
    "instrument_type_conflict": (
        "Wertpapiertyp widerspricht dem bestehenden Eintrag in Instrumente oder Watchlist."
    ),
    "equity_form_conflict": (
        "Aktienform (share/adr) widerspricht dem bestehenden Eintrag; "
        "ADR und Stammaktie werden nie zusammengeführt."
    ),
    "share_class_conflict": (
        "Anteilsklasse widerspricht dem bestehenden ETF-Eintrag."
    ),
    "missing_instrument_equity_form": (
        "Bestehende Aktie in Instrumente hat keine Aktienform; manuelle Prüfung erforderlich."
    ),
    "missing_instrument_share_class": (
        "Bestehender ETF in Instrumente hat keine Anteilsklasse; manuelle Prüfung erforderlich."
    ),
    "listing_symbol_conflict": (
        "Yahoo-Symbol widerspricht dem bestehenden Eintrag in Instrumente."
    ),
    "listing_venue_conflict": (
        "Handelsplatz widerspricht dem bestehenden Eintrag in Instrumente."
    ),
    "listing_currency_conflict": (
        "Handelswährung widerspricht dem bestehenden Eintrag in Instrumente."
    ),
    "incomplete_instrument_listing": (
        "Listing-Angaben in Instrumente sind unvollständig; kein automatisches Ändern."
    ),
    "instrument_missing_listing": (
        "Bestehendes Instrument hat kein Listing; es wird nicht automatisch ergänzt."
    ),
    "watchlist_symbol_conflict": (
        "Yahoo-Symbol widerspricht der bestehenden Watchlist-Zeile derselben ISIN."
    ),
    "watchlist_venue_conflict": (
        "Handelsplatz widerspricht der bestehenden Watchlist-Zeile derselben ISIN."
    ),
    "watchlist_currency_conflict": (
        "Handelswährung widerspricht der bestehenden Watchlist-Zeile derselben ISIN."
    ),
    "watchlist_row_fallback": (
        "Bestehende Watchlist-Zeile ist unvollständig oder widersprüchlich."
    ),
    "conflicting_isin": (
        "Konflikt zwischen gelieferter ISIN und einer bestehenden Zuordnung."
    ),
    "unlinked_watchlist_symbol_match": (
        "Watchlist-Zeile mit demselben Symbol hat keine ISIN; manuelle Zuordnung erforderlich."
    ),
    "watchlist_without_instrument": (
        "Watchlist führt die ISIN ohne Eintrag in Instrumente; manuelle Prüfung erforderlich."
    ),
    "provisional_instrument_match": (
        "Kandidat ohne ISIN passt zum bestehenden Instrument; ISIN wird nicht abgeleitet."
    ),
    "similar_name_requires_review": (
        "Ähnlicher Name ist bereits vorhanden; Verknüpfung erfolgt nie allein über den Namen."
    ),
    "missing_master_data": (
        "Stammdaten (Name oder Wertpapiertyp) fehlen für einen sicheren Vorschlag."
    ),
    "missing_equity_form": (
        "Neue Aktien-ISIN ohne Aktienform (share/adr); manuelle Prüfung erforderlich."
    ),
    "missing_share_class": (
        "Neue ETF-ISIN ohne Anteilsklasse; manuelle Prüfung erforderlich."
    ),
    "layout_missing_isin_column": (
        "Konfiguriertes Watchlist-Layout hat keine ISIN-Spalte; "
        "Identität kann nicht sicher gespeichert werden."
    ),
    "layout_missing_mapping_columns": (
        "Konfiguriertes Watchlist-Layout hat keine Listing-Spalten; "
        "Kandidat ohne ISIN kann nicht sicher gespeichert werden."
    ),
    "formula_layout_requires_isin": (
        "Formelgebundene Watchlist-Spalten erfordern eine ISIN; "
        "Formeln werden nicht überschrieben."
    ),
}


class ResolutionAction(StrEnum):
    """Decision table outcome before any Sheet mutation."""

    ALREADY_PRESENT = "already_present"
    ADD_WATCHLIST_EXISTING_INSTRUMENT = "add_watchlist_existing_instrument"
    ADD_WATCHLIST_CANDIDATE = "add_watchlist_candidate"
    PROPOSE_INSTRUMENT_AND_WATCHLIST = "propose_instrument_and_watchlist"
    NEEDS_REVIEW = "needs_review"


@dataclass(frozen=True, slots=True)
class WatchlistLayout:
    """Capabilities of the configured Watchlist tab layout."""

    has_isin_column: bool = True
    has_mapping_columns: bool = True
    formula_backed_mapping: bool = False


@dataclass(frozen=True, slots=True)
class WatchlistCandidate:
    """Untrusted assessment candidate evaluated against current Sheet tables.

    String fields accept malformed or blank values without raising so the
    decision table can return a structured ``needs_review`` hold.
    """

    name: str | None = None
    symbol: str | None = None
    venue: str | None = None
    currency: str | None = None
    isin: str | None = None
    instrument_type: InstrumentType | None = None
    equity_form: EquityForm | None = None
    share_class: str | None = None
    category: str | None = None
    ticker: str | None = None

    @classmethod
    def from_report_listing(
        cls,
        listing: ReportListing,
        *,
        instrument_type: InstrumentType | None = None,
        share_class: str | None = None,
        category: str | None = None,
        ticker: str | None = None,
    ) -> WatchlistCandidate:
        """Build a candidate from a validated :class:`ReportListing`.

        Missing fields stay ``None``; neither ``instrument_type`` nor
        ``equity_form`` nor ``isin`` is inferred.

        :param listing: Report listing envelope from ``analysis_report``.
        :param instrument_type: Explicit instrument type when known.
        :param share_class: Explicit ETF share class when known.
        :param category: Optional display category.
        :param ticker: Optional display ticker.
        :return: Candidate preserving the listing's exact metadata.
        """
        if not isinstance(listing, ReportListing):
            raise TypeError("listing must be ReportListing")
        return cls(
            name=listing.name,
            symbol=listing.symbol,
            venue=listing.venue,
            currency=listing.currency,
            isin=listing.isin,
            instrument_type=instrument_type,
            equity_form=listing.share_form,
            share_class=share_class,
            category=category,
            ticker=ticker,
        )


@dataclass(frozen=True, slots=True)
class ProvisionalMatch:
    """Exact listing tuple retained separately from any verified instrument ID."""

    symbol: str
    venue: str
    currency: str
    isin: str | None = None


@dataclass(frozen=True, slots=True)
class InstrumentProposal:
    """Proposed new unverified ``Instrumente`` row (``verified_on`` is always ``None``)."""

    isin: str
    name: str
    instrument_type: InstrumentType
    yahoo_symbol: str
    yahoo_venue: str
    currency: str
    equity_form: EquityForm | None = None
    share_class: str | None = None
    category: str | None = None
    verified_on: date | None = None

    def __post_init__(self) -> None:
        if _isin(self.isin) != self.isin:
            raise ValueError("instrument proposal requires a valid uppercase ISIN")
        if self.verified_on is not None:
            raise ValueError("instrument proposal must never set geprueft/verified_on")
        if self.instrument_type is InstrumentType.DERIVATIVE:
            raise ValueError("derivatives cannot be proposed")
        if self.instrument_type is InstrumentType.STOCK and not isinstance(
            self.equity_form, EquityForm
        ):
            raise ValueError("stock proposal requires explicit equity_form")
        if self.instrument_type is InstrumentType.ETF and not (
            isinstance(self.share_class, str) and self.share_class.strip()
        ):
            raise ValueError("ETF proposal requires explicit share_class")


@dataclass(frozen=True, slots=True)
class WatchlistProposal:
    """Proposed Watchlist row preserving formula-backed mapping columns when required."""

    name: str
    isin: str | None
    symbol: str | None
    venue: str | None
    currency: str | None
    instrument_type: InstrumentType | None = None
    category: str | None = None
    ticker: str | None = None
    preserve_formula_columns: bool = False

    def __post_init__(self) -> None:
        if self.isin is None and (
            self.symbol is None or self.venue is None or self.currency is None
        ):
            raise ValueError("candidate without ISIN requires complete listing tuple")
        if self.preserve_formula_columns and any(
            value is not None for value in (self.symbol, self.venue, self.currency)
        ):
            raise ValueError("formula-backed columns must not carry literal mapping values")


@dataclass(frozen=True, slots=True)
class CandidateResolution:
    """Pure decision table output with explicit action, reason and identity separation."""

    action: ResolutionAction
    reason: str
    identity_status: IdentityStatus
    verified_instrument_id: str | None = None
    provisional_match: ProvisionalMatch | None = None
    matched_instrument_isin: str | None = None
    matched_watchlist_row: int | None = None
    in_portfolio: bool = False
    instrument_proposal: InstrumentProposal | None = None
    watchlist_proposal: WatchlistProposal | None = None

    def __post_init__(self) -> None:
        if self.reason not in _EXPLANATIONS:
            raise ValueError(f"unknown resolution reason: {self.reason}")
        if self.identity_status is IdentityStatus.VERIFIED:
            if not self.verified_instrument_id:
                raise ValueError("verified resolution requires verified_instrument_id")
            if self.provisional_match is not None:
                raise ValueError("verified resolution must not carry provisional_match")
            if self.instrument_proposal is not None:
                raise ValueError("verified resolution must not propose a new instrument")
        elif self.verified_instrument_id is not None:
            raise ValueError("provisional resolution must not set verified_instrument_id")
        if self.action is ResolutionAction.ADD_WATCHLIST_CANDIDATE:
            if self.instrument_proposal is not None:
                raise ValueError("candidate without ISIN must not propose an instrument")
            if self.watchlist_proposal is None or self.watchlist_proposal.isin is not None:
                raise ValueError("candidate action requires a watchlist proposal without ISIN")
        elif self.action is ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT:
            if self.instrument_proposal is not None:
                raise ValueError("reusing an instrument must not propose a new instrument")
            if (
                self.watchlist_proposal is None
                or self.watchlist_proposal.isin != self.matched_instrument_isin
                or self.matched_instrument_isin is None
            ):
                raise ValueError("existing instrument action must reference matched ISIN")
        elif self.action is ResolutionAction.PROPOSE_INSTRUMENT_AND_WATCHLIST:
            if (
                self.instrument_proposal is None
                or self.watchlist_proposal is None
                or self.instrument_proposal.isin != self.watchlist_proposal.isin
            ):
                raise ValueError("new instrument action requires matching proposals")
        elif self.instrument_proposal is not None or self.watchlist_proposal is not None:
            raise ValueError("no-mutation actions must not carry proposals")

    @property
    def explanation(self) -> str:
        """German explanation for the decision reason."""
        return _EXPLANATIONS[self.reason]


@dataclass(frozen=True, slots=True)
class _NormalizedCandidate:
    """Validated candidate fields passed into the decision branches."""

    name: str | None
    symbol: str | None
    venue: str | None
    currency: str | None
    isin: str | None
    instrument_type: InstrumentType | None
    equity_form: EquityForm | None
    share_class: str | None
    category: str | None
    ticker: str | None


def _clean_text(value: object) -> str | None:
    """Strip non-blank strings; return ``None`` for missing or blank input."""
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


def _norm_upper(value: str | None) -> str | None:
    """Strip and uppercase an optional text value."""
    text = _clean_text(value)
    return text.upper() if text is not None else None


def _is_nonblank_input(value: object) -> bool:
    """True when an input field was supplied (even if malformed)."""
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _core_name_tokens(name: str) -> tuple[str, ...]:
    """Extract normalized core tokens for conservative similar-name detection."""
    tokens = re.findall(r"[^\W_]+", name.casefold())
    if not tokens:
        return ()
    core = tuple(token for token in tokens if token not in _LEGAL_AND_FORM_NOISE)
    return core or tuple(tokens)


def _names_similar(left: str, right: str) -> bool:
    """Return True when two names share identical core alphanumeric tokens."""
    left_tokens = _core_name_tokens(left)
    right_tokens = _core_name_tokens(right)
    return bool(left_tokens) and left_tokens == right_tokens


def _review(
    reason: str,
    *,
    provisional_match: ProvisionalMatch | None = None,
    matched_instrument_isin: str | None = None,
    matched_watchlist_row: int | None = None,
    in_portfolio: bool = False,
) -> CandidateResolution:
    """Construct a safe provisional ``needs_review`` hold."""
    return CandidateResolution(
        action=ResolutionAction.NEEDS_REVIEW,
        reason=reason,
        identity_status=IdentityStatus.PROVISIONAL,
        verified_instrument_id=None,
        provisional_match=provisional_match,
        matched_instrument_isin=matched_instrument_isin,
        matched_watchlist_row=matched_watchlist_row,
        in_portfolio=in_portfolio,
    )


def _tuple_from_candidate(candidate: _NormalizedCandidate) -> ProvisionalMatch | None:
    """Build a provisional tuple when symbol, venue and currency are complete."""
    if candidate.symbol is None or candidate.venue is None or candidate.currency is None:
        return None
    return ProvisionalMatch(
        symbol=candidate.symbol,
        venue=candidate.venue,
        currency=candidate.currency,
        isin=candidate.isin,
    )


def _normalize_candidate(
    candidate: WatchlistCandidate,
) -> tuple[_NormalizedCandidate | None, str | None]:
    """Validate candidate fields without raising; return ``(normalized, error_reason)``."""
    if candidate.instrument_type is not None and not isinstance(
        candidate.instrument_type, InstrumentType
    ):
        return None, "unsupported_security_type"
    if candidate.instrument_type is InstrumentType.DERIVATIVE:
        return None, "unsupported_security_type"
    if candidate.equity_form is not None and not isinstance(candidate.equity_form, EquityForm):
        return None, "incompatible_share_metadata"
    if candidate.share_class is not None and _clean_text(candidate.share_class) is None:
        return None, "incompatible_share_metadata"
    if (
        (candidate.instrument_type is InstrumentType.STOCK and candidate.share_class is not None)
        or (candidate.instrument_type is InstrumentType.ETF and candidate.equity_form is not None)
        or (
            candidate.instrument_type is None
            and candidate.equity_form is not None
            and candidate.share_class is not None
        )
    ):
        return None, "incompatible_share_metadata"

    isin = None
    if _is_nonblank_input(candidate.isin):
        isin = _isin(candidate.isin)
        if isin is None:
            return None, "invalid_isin"

    symbol = None
    if _is_nonblank_input(candidate.symbol):
        symbol = _norm_upper(candidate.symbol)
        if symbol is None or not _SYMBOL.fullmatch(symbol):
            return None, "invalid_symbol"

    venue = None
    if _is_nonblank_input(candidate.venue):
        venue = _norm_upper(candidate.venue)
        if venue is None or venue not in EXCHANGES:
            return None, "unsupported_venue"

    currency = None
    if _is_nonblank_input(candidate.currency):
        currency = _norm_upper(candidate.currency)
        if currency is None or not _CURRENCY.fullmatch(currency):
            return None, "invalid_currency"

    if symbol is None or venue is None or currency is None:
        return None, "incomplete_listing_tuple"

    _, suffix, _ = EXCHANGES[venue]
    if (suffix is not None and not symbol.endswith(suffix)) or (suffix is None and "." in symbol):
        return None, "symbol_venue_conflict"
    required_currency = _WATCHLIST_VENUE_CURRENCIES[venue]
    if currency != required_currency:
        return None, "currency_venue_conflict"

    return (
        _NormalizedCandidate(
            name=_clean_text(candidate.name),
            symbol=symbol,
            venue=venue,
            currency=currency,
            isin=isin,
            instrument_type=candidate.instrument_type,
            equity_form=candidate.equity_form,
            share_class=_clean_text(candidate.share_class),
            category=_clean_text(candidate.category),
            ticker=_clean_text(candidate.ticker),
        ),
        None,
    )


def _check_instrument_compatibility(
    candidate: _NormalizedCandidate,
    existing: InstrumentRecord,
) -> str | None:
    """Return a review reason code when ``candidate`` conflicts with ``existing``."""
    if existing.instrument_type is InstrumentType.DERIVATIVE:
        return "unsupported_security_type"
    if (
        candidate.instrument_type is not None
        and candidate.instrument_type is not existing.instrument_type
    ):
        return "instrument_type_conflict"
    has_verified_date = existing.verified_on is not None
    if existing.instrument_type is InstrumentType.STOCK:
        if (
            candidate.equity_form is not None
            and existing.equity_form is not None
            and candidate.equity_form is not existing.equity_form
        ):
            return "equity_form_conflict"
        if existing.equity_form is None and (candidate.equity_form is not None or has_verified_date):
            return "missing_instrument_equity_form"
        if candidate.share_class is not None:
            return "incompatible_share_metadata"
    elif existing.instrument_type is InstrumentType.ETF:
        existing_share_class = _clean_text(existing.share_class)
        if (
            candidate.share_class is not None
            and existing_share_class is not None
            and candidate.share_class.casefold() != existing_share_class.casefold()
        ):
            return "share_class_conflict"
        if existing_share_class is None and (candidate.share_class is not None or has_verified_date):
            return "missing_instrument_share_class"
        if candidate.equity_form is not None:
            return "incompatible_share_metadata"

    existing_symbol = _norm_upper(existing.yahoo_symbol)
    existing_venue = _norm_upper(existing.yahoo_venue)
    existing_currency = _norm_upper(existing.currency)
    listing_fields = (existing_symbol, existing_venue, existing_currency)
    if all(value is None for value in listing_fields):
        return "instrument_missing_listing"
    if any(value is None for value in listing_fields):
        return "incomplete_instrument_listing"
    if existing_symbol != candidate.symbol:
        return "listing_symbol_conflict"
    if existing_venue != candidate.venue:
        return "listing_venue_conflict"
    if existing_currency != candidate.currency:
        return "listing_currency_conflict"
    return None


def _check_watchlist_compatibility(
    candidate: _NormalizedCandidate,
    item: WatchlistItem,
    existing_type: InstrumentType | None,
) -> str | None:
    """Return a review reason code when ``candidate`` conflicts with ``item``."""
    if item.instrument_type is InstrumentType.DERIVATIVE:
        return "unsupported_security_type"
    if item.status is WatchlistRowStatus.FALLBACK:
        return "watchlist_row_fallback"
    if (
        item.instrument_type is not None
        and candidate.instrument_type is not None
        and item.instrument_type is not candidate.instrument_type
    ):
        return "instrument_type_conflict"
    if (
        item.instrument_type is not None
        and existing_type is not None
        and item.instrument_type is not existing_type
    ):
        return "instrument_type_conflict"
    if item.mapping is not None:
        item_symbol = _norm_upper(item.mapping.symbol)
        item_venue = _norm_upper(item.mapping.exchange)
        item_currency = _norm_upper(item.mapping.currency)
        if item_symbol != candidate.symbol:
            return "watchlist_symbol_conflict"
        if item_venue != candidate.venue:
            return "watchlist_venue_conflict"
        if item_currency != candidate.currency:
            return "watchlist_currency_conflict"
    return None


def _watchlist_proposal(
    *,
    name: str,
    isin: str | None,
    symbol: str,
    venue: str,
    currency: str,
    instrument_type: InstrumentType | None,
    category: str | None,
    ticker: str | None,
    layout: WatchlistLayout,
) -> WatchlistProposal:
    """Create a Watchlist proposal honoring formula-backed layout rules."""
    preserve = layout.formula_backed_mapping and isin is not None
    return WatchlistProposal(
        name=name,
        isin=isin,
        symbol=None if preserve else symbol,
        venue=None if preserve else venue,
        currency=None if preserve else currency,
        instrument_type=instrument_type,
        category=category,
        ticker=ticker,
        preserve_formula_columns=preserve,
    )


def resolve_watchlist_candidate(
    candidate: WatchlistCandidate,
    *,
    instruments: Sequence[InstrumentRecord],
    watchlist_items: Sequence[WatchlistItem],
    held_isins: Collection[str] = frozenset(),
    layout: WatchlistLayout = WatchlistLayout(),
) -> CandidateResolution:
    """Resolve one candidate against ``Instrumente`` and ``Watchlist`` without mutation.

    Decision priority:
    1. Reject malformed, incomplete, unsupported or internally conflicting inputs.
    2. When a valid ISIN is supplied, resolve against ``Instrumente`` first and
       check ``Watchlist`` membership; verified instruments outside Watchlist
       are reused unchanged.
    3. Without an ISIN, match exact ``(symbol, venue, currency)`` tuples as
       provisional matches only; never infer an ISIN or link by name alone.
    4. Unknown complete tuples without ISIN may propose only a Watchlist
       candidate; valid new ISINs with complete master data may propose an
       unverified ``Instrumente`` row (``verified_on=None``).

    :param candidate: Untrusted listing metadata from an assessment or report.
    :param instruments: Current ``Instrumente`` records (ADR 0012).
    :param watchlist_items: Current parsed ``Watchlist`` tab rows.
    :param held_isins: Optional portfolio ISINs (holdings never imply membership).
    :param layout: Configured Watchlist tab capabilities.
    :return: Immutable :class:`CandidateResolution` with explicit action and reason.
    """
    if not isinstance(candidate, WatchlistCandidate):
        raise TypeError("candidate must be WatchlistCandidate")
    if not isinstance(layout, WatchlistLayout):
        raise TypeError("layout must be WatchlistLayout")
    instrument_tuple = tuple(instruments)
    if not all(isinstance(record, InstrumentRecord) for record in instrument_tuple):
        raise TypeError("instruments must contain InstrumentRecord instances")
    watchlist_tuple = tuple(watchlist_items)
    if not all(isinstance(item, WatchlistItem) for item in watchlist_tuple):
        raise TypeError("watchlist_items must contain WatchlistItem instances")

    normalized_held = frozenset(
        parsed for raw in held_isins if (parsed := _isin(raw)) is not None
    )
    norm, error = _normalize_candidate(candidate)
    if error is not None or norm is None:
        return _review(
            error or "incomplete_listing_tuple",
            in_portfolio=bool(
                (parsed_isin := _isin(candidate.isin)) and parsed_isin in normalized_held
            ),
        )

    provisional = _tuple_from_candidate(norm)
    instruments_by_isin: dict[str, list[InstrumentRecord]] = {}
    instruments_by_symbol: dict[str, list[InstrumentRecord]] = {}
    for record in instrument_tuple:
        record_isin = _norm_upper(record.isin)
        if record_isin is not None:
            instruments_by_isin.setdefault(record_isin, []).append(record)
        record_symbol = _norm_upper(record.yahoo_symbol)
        if record_symbol is not None:
            instruments_by_symbol.setdefault(record_symbol, []).append(record)

    watchlist_by_isin: dict[str, list[WatchlistItem]] = {}
    watchlist_by_symbol: dict[str, list[WatchlistItem]] = {}
    for item in watchlist_tuple:
        item_isin = _norm_upper(item.isin)
        if item_isin is not None:
            watchlist_by_isin.setdefault(item_isin, []).append(item)
        if item.mapping is not None:
            item_symbol = _norm_upper(item.mapping.symbol)
            if item_symbol is not None:
                watchlist_by_symbol.setdefault(item_symbol, []).append(item)

    # Skip blank share_class rows here so verified_listings cannot raise ValueError;
    # they stay in instruments_by_isin and resolve to needs_review.
    verified_records, _ = verified_listings(
        tuple(
            record
            for record in instrument_tuple
            if record.share_class is None or _clean_text(record.share_class) is not None
        ),
        _WATCHLIST_VENUE_CURRENCIES,
    )
    verified_by_isin = {listing.isin: listing for listing in verified_records if listing.isin}

    if norm.isin is not None:
        return _resolve_with_isin(
            norm,
            provisional=provisional,
            instruments_by_isin=instruments_by_isin,
            instruments_by_symbol=instruments_by_symbol,
            watchlist_by_isin=watchlist_by_isin,
            watchlist_by_symbol=watchlist_by_symbol,
            verified_by_isin=verified_by_isin,
            held_isins=normalized_held,
            layout=layout,
        )
    return _resolve_without_isin(
        norm,
        provisional=provisional,
        instrument_tuple=instrument_tuple,
        watchlist_tuple=watchlist_tuple,
        instruments_by_isin=instruments_by_isin,
        instruments_by_symbol=instruments_by_symbol,
        watchlist_by_isin=watchlist_by_isin,
        watchlist_by_symbol=watchlist_by_symbol,
        held_isins=normalized_held,
        layout=layout,
    )


def _check_other_watchlist_symbols(
    candidate: _NormalizedCandidate,
    symbol_items: Sequence[WatchlistItem],
    *,
    allowed_isin: str | None,
) -> str | None:
    """Detect conflicting Watchlist rows sharing ``candidate.symbol``."""
    for item in symbol_items:
        item_isin = _norm_upper(item.isin)
        if item_isin is not None and item_isin == allowed_isin:
            continue
        if item_isin is not None:
            return "conflicting_isin"
        if (
            item.mapping is not None
            and _norm_upper(item.mapping.exchange) == candidate.venue
            and _norm_upper(item.mapping.currency) == candidate.currency
        ):
            return "unlinked_watchlist_symbol_match"
        return "duplicate_symbol_conflict"
    return None


def _resolve_with_isin(
    norm: _NormalizedCandidate,
    *,
    provisional: ProvisionalMatch | None,
    instruments_by_isin: dict[str, list[InstrumentRecord]],
    instruments_by_symbol: dict[str, list[InstrumentRecord]],
    watchlist_by_isin: dict[str, list[WatchlistItem]],
    watchlist_by_symbol: dict[str, list[WatchlistItem]],
    verified_by_isin: dict[str, object],
    held_isins: frozenset[str],
    layout: WatchlistLayout,
) -> CandidateResolution:
    """Resolve a candidate carrying a syntactically valid ISIN."""
    isin = norm.isin
    assert isin is not None
    in_portfolio = isin in held_isins

    matching_instruments = instruments_by_isin.get(isin, [])
    if len(matching_instruments) > 1:
        return _review(
            "duplicate_instrument_isin",
            provisional_match=provisional,
            in_portfolio=in_portfolio,
        )
    matching_watchlist = watchlist_by_isin.get(isin, [])
    if len(matching_watchlist) > 1:
        return _review(
            "duplicate_watchlist_isin",
            provisional_match=provisional,
            matched_instrument_isin=isin if matching_instruments else None,
            in_portfolio=in_portfolio,
        )
    symbol_instruments = instruments_by_symbol.get(norm.symbol or "", [])
    if any(_norm_upper(record.isin) != isin for record in symbol_instruments):
        other = next(record for record in symbol_instruments if _norm_upper(record.isin) != isin)
        exact_tuple = (
            _norm_upper(other.yahoo_venue) == norm.venue
            and _norm_upper(other.currency) == norm.currency
        )
        return _review(
            "conflicting_isin" if (not matching_instruments and exact_tuple) else "duplicate_symbol_conflict",
            provisional_match=provisional,
            in_portfolio=in_portfolio,
        )
    symbol_watchlist = watchlist_by_symbol.get(norm.symbol or "", [])
    if len(symbol_watchlist) > 1:
        return _review(
            "duplicate_watchlist_symbol",
            provisional_match=provisional,
            matched_instrument_isin=isin if matching_instruments else None,
            in_portfolio=in_portfolio,
        )

    other_symbol_issue = _check_other_watchlist_symbols(norm, symbol_watchlist, allowed_isin=isin)
    if other_symbol_issue is not None:
        return _review(
            other_symbol_issue,
            provisional_match=provisional,
            matched_instrument_isin=isin if matching_instruments else None,
            in_portfolio=in_portfolio,
        )

    if matching_instruments:
        existing = matching_instruments[0]
        is_verified = isin in verified_by_isin
        issue = _check_instrument_compatibility(norm, existing)
        if issue is not None:
            return _review(
                issue,
                provisional_match=provisional,
                matched_instrument_isin=isin,
                matched_watchlist_row=matching_watchlist[0].source_row if matching_watchlist else None,
                in_portfolio=in_portfolio,
            )
        if matching_watchlist:
            item = matching_watchlist[0]
            watchlist_issue = _check_watchlist_compatibility(norm, item, existing.instrument_type)
            if watchlist_issue is not None:
                return _review(
                    watchlist_issue,
                    provisional_match=provisional,
                    matched_instrument_isin=isin,
                    matched_watchlist_row=item.source_row,
                    in_portfolio=in_portfolio,
                )
            return CandidateResolution(
                action=ResolutionAction.ALREADY_PRESENT,
                reason="already_present_verified" if is_verified else "already_present_provisional",
                identity_status=IdentityStatus.VERIFIED if is_verified else IdentityStatus.PROVISIONAL,
                verified_instrument_id=isin if is_verified else None,
                provisional_match=None if is_verified else provisional,
                matched_instrument_isin=isin,
                matched_watchlist_row=item.source_row,
                in_portfolio=in_portfolio,
            )
        if not layout.has_isin_column:
            return _review(
                "layout_missing_isin_column",
                provisional_match=provisional,
                matched_instrument_isin=isin,
                in_portfolio=in_portfolio,
            )
        proposal = _watchlist_proposal(
            name=existing.name,
            isin=isin,
            symbol=norm.symbol,
            venue=norm.venue,
            currency=norm.currency,
            instrument_type=existing.instrument_type,
            category=existing.category,
            ticker=existing.display_ticker or norm.ticker,
            layout=layout,
        )
        return CandidateResolution(
            action=ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT,
            reason=(
                "reuse_existing_verified_instrument"
                if is_verified
                else "reuse_existing_unverified_instrument"
            ),
            identity_status=IdentityStatus.VERIFIED if is_verified else IdentityStatus.PROVISIONAL,
            verified_instrument_id=isin if is_verified else None,
            provisional_match=None if is_verified else provisional,
            matched_instrument_isin=isin,
            in_portfolio=in_portfolio,
            watchlist_proposal=proposal,
        )

    if matching_watchlist:
        return _review(
            "watchlist_without_instrument",
            provisional_match=provisional,
            matched_watchlist_row=matching_watchlist[0].source_row,
            in_portfolio=in_portfolio,
        )

    # New ISIN (AC4): require complete, consistent master data and never set verified_on.
    if norm.name is None or norm.instrument_type is None:
        return _review("missing_master_data", provisional_match=provisional, in_portfolio=in_portfolio)
    if norm.instrument_type is InstrumentType.STOCK and norm.equity_form is None:
        return _review("missing_equity_form", provisional_match=provisional, in_portfolio=in_portfolio)
    if norm.instrument_type is InstrumentType.ETF and norm.share_class is None:
        return _review("missing_share_class", provisional_match=provisional, in_portfolio=in_portfolio)
    if not layout.has_isin_column:
        return _review(
            "layout_missing_isin_column",
            provisional_match=provisional,
            in_portfolio=in_portfolio,
        )

    instrument_proposal = InstrumentProposal(
        isin=isin,
        name=norm.name,
        instrument_type=norm.instrument_type,
        yahoo_symbol=norm.symbol,
        yahoo_venue=norm.venue,
        currency=norm.currency,
        equity_form=norm.equity_form,
        share_class=norm.share_class,
        category=norm.category,
        verified_on=None,
    )
    watchlist_proposal = _watchlist_proposal(
        name=norm.name,
        isin=isin,
        symbol=norm.symbol,
        venue=norm.venue,
        currency=norm.currency,
        instrument_type=norm.instrument_type,
        category=norm.category,
        ticker=norm.ticker,
        layout=layout,
    )
    return CandidateResolution(
        action=ResolutionAction.PROPOSE_INSTRUMENT_AND_WATCHLIST,
        reason="new_unverified_instrument",
        identity_status=IdentityStatus.PROVISIONAL,
        verified_instrument_id=None,
        provisional_match=provisional,
        in_portfolio=in_portfolio,
        instrument_proposal=instrument_proposal,
        watchlist_proposal=watchlist_proposal,
    )


def _resolve_without_isin(
    norm: _NormalizedCandidate,
    *,
    provisional: ProvisionalMatch | None,
    instrument_tuple: tuple[InstrumentRecord, ...],
    watchlist_tuple: tuple[WatchlistItem, ...],
    instruments_by_isin: dict[str, list[InstrumentRecord]],
    instruments_by_symbol: dict[str, list[InstrumentRecord]],
    watchlist_by_isin: dict[str, list[WatchlistItem]],
    watchlist_by_symbol: dict[str, list[WatchlistItem]],
    held_isins: frozenset[str],
    layout: WatchlistLayout,
) -> CandidateResolution:
    """Resolve a complete listing tuple without ISIN using provisional matches only."""
    symbol_watchlist = watchlist_by_symbol.get(norm.symbol or "", [])
    if len(symbol_watchlist) > 1:
        return _review("duplicate_watchlist_symbol", provisional_match=provisional)
    symbol_instruments = instruments_by_symbol.get(norm.symbol or "", [])
    if len(symbol_instruments) > 1:
        return _review("duplicate_symbol_conflict", provisional_match=provisional)

    if symbol_watchlist:
        item = symbol_watchlist[0]
        assert item.mapping is not None
        if _norm_upper(item.mapping.exchange) != norm.venue:
            return _review(
                "ambiguous_symbol_venue",
                provisional_match=provisional,
                matched_watchlist_row=item.source_row,
            )
        if _norm_upper(item.mapping.currency) != norm.currency:
            return _review(
                "watchlist_currency_conflict",
                provisional_match=provisional,
                matched_watchlist_row=item.source_row,
            )
        item_isin = _norm_upper(item.isin)
        linked_record = None
        if item_isin is not None:
            linked_records = instruments_by_isin.get(item_isin, [])
            if len(linked_records) > 1:
                return _review(
                    "duplicate_instrument_isin",
                    provisional_match=provisional,
                    matched_watchlist_row=item.source_row,
                    in_portfolio=item_isin in held_isins,
                )
            linked_record = linked_records[0] if linked_records else None
        if symbol_instruments and _norm_upper(symbol_instruments[0].isin) != item_isin:
            return _review(
                "duplicate_symbol_conflict",
                provisional_match=provisional,
                matched_watchlist_row=item.source_row,
            )
        if linked_record is not None:
            issue = _check_instrument_compatibility(norm, linked_record)
            if issue is not None:
                return _review(
                    issue,
                    provisional_match=ProvisionalMatch(norm.symbol, norm.venue, norm.currency, item_isin),
                    matched_instrument_isin=item_isin,
                    matched_watchlist_row=item.source_row,
                    in_portfolio=item_isin in held_isins,
                )
        watchlist_issue = _check_watchlist_compatibility(
            norm, item, linked_record.instrument_type if linked_record else None
        )
        if watchlist_issue is not None:
            return _review(
                watchlist_issue,
                provisional_match=ProvisionalMatch(norm.symbol, norm.venue, norm.currency, item_isin),
                matched_instrument_isin=item_isin if linked_record else None,
                matched_watchlist_row=item.source_row,
                in_portfolio=bool(item_isin and item_isin in held_isins),
            )
        return CandidateResolution(
            action=ResolutionAction.ALREADY_PRESENT,
            reason="already_present_provisional",
            identity_status=IdentityStatus.PROVISIONAL,
            verified_instrument_id=None,
            provisional_match=ProvisionalMatch(norm.symbol, norm.venue, norm.currency, item_isin),
            matched_instrument_isin=item_isin if linked_record else None,
            matched_watchlist_row=item.source_row,
            in_portfolio=bool(item_isin and item_isin in held_isins),
        )

    if symbol_instruments:
        existing = symbol_instruments[0]
        existing_isin = _norm_upper(existing.isin)
        if _norm_upper(existing.yahoo_venue) != norm.venue:
            return _review(
                "ambiguous_symbol_venue",
                provisional_match=ProvisionalMatch(
                    norm.symbol, norm.venue, norm.currency, existing_isin
                ),
                matched_instrument_isin=existing_isin,
                in_portfolio=bool(existing_isin and existing_isin in held_isins),
            )
        issue = _check_instrument_compatibility(norm, existing)
        if issue is not None:
            return _review(
                issue,
                provisional_match=ProvisionalMatch(
                    norm.symbol, norm.venue, norm.currency, existing_isin
                ),
                matched_instrument_isin=existing_isin,
                in_portfolio=bool(existing_isin and existing_isin in held_isins),
            )
        linked_watchlist = watchlist_by_isin.get(existing_isin or "", [])
        if len(linked_watchlist) > 1:
            return _review(
                "duplicate_watchlist_isin",
                provisional_match=ProvisionalMatch(
                    norm.symbol, norm.venue, norm.currency, existing_isin
                ),
                matched_instrument_isin=existing_isin,
                in_portfolio=bool(existing_isin and existing_isin in held_isins),
            )
        if linked_watchlist:
            item = linked_watchlist[0]
            watchlist_issue = _check_watchlist_compatibility(norm, item, existing.instrument_type)
            if watchlist_issue is not None:
                return _review(
                    watchlist_issue,
                    provisional_match=ProvisionalMatch(
                        norm.symbol, norm.venue, norm.currency, existing_isin
                    ),
                    matched_instrument_isin=existing_isin,
                    matched_watchlist_row=item.source_row,
                    in_portfolio=bool(existing_isin and existing_isin in held_isins),
                )
            return CandidateResolution(
                action=ResolutionAction.ALREADY_PRESENT,
                reason="already_present_provisional_formula",
                identity_status=IdentityStatus.PROVISIONAL,
                verified_instrument_id=None,
                provisional_match=ProvisionalMatch(
                    norm.symbol, norm.venue, norm.currency, existing_isin
                ),
                matched_instrument_isin=existing_isin,
                matched_watchlist_row=item.source_row,
                in_portfolio=bool(existing_isin and existing_isin in held_isins),
            )
        return _review(
            "provisional_instrument_match",
            provisional_match=ProvisionalMatch(
                norm.symbol, norm.venue, norm.currency, existing_isin
            ),
            matched_instrument_isin=existing_isin,
            in_portfolio=bool(existing_isin and existing_isin in held_isins),
        )

    # Unknown listing without ISIN (AC2): never link by name, never create an Instrumente row.
    if norm.name is None:
        return _review("missing_master_data", provisional_match=provisional)
    if any(_names_similar(norm.name, record.name) for record in instrument_tuple) or any(
        _names_similar(norm.name, item.name) for item in watchlist_tuple
    ):
        return _review("similar_name_requires_review", provisional_match=provisional)
    if layout.formula_backed_mapping:
        return _review("formula_layout_requires_isin", provisional_match=provisional)
    if not layout.has_mapping_columns:
        return _review("layout_missing_mapping_columns", provisional_match=provisional)

    proposal = _watchlist_proposal(
        name=norm.name,
        isin=None,
        symbol=norm.symbol,
        venue=norm.venue,
        currency=norm.currency,
        instrument_type=norm.instrument_type,
        category=norm.category,
        ticker=norm.ticker,
        layout=layout,
    )
    return CandidateResolution(
        action=ResolutionAction.ADD_WATCHLIST_CANDIDATE,
        reason="new_unverified_candidate",
        identity_status=IdentityStatus.PROVISIONAL,
        verified_instrument_id=None,
        provisional_match=provisional,
        watchlist_proposal=proposal,
    )
