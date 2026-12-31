"""Deterministic offline tests for pure Watchlist candidate resolution (#543)."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from portfolio_dashboard.analysis_report import ReportListing
from portfolio_dashboard.analysis_report_store import IdentityStatus
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.models import (
    InstrumentType,
    Provenance,
    QuoteUnit,
    Valuation,
    ValuationSource,
    ValueStatus,
)
from portfolio_dashboard.sheet_tables import InstrumentRecord
from portfolio_dashboard.watchlist_identity import (
    CandidateResolution,
    InstrumentProposal,
    ProvisionalMatch,
    ResolutionAction,
    WatchlistCandidate,
    WatchlistLayout,
    WatchlistProposal,
    resolve_watchlist_candidate,
)
from portfolio_dashboard.watchlist_sheet import (
    WatchlistItem,
    WatchlistMapping,
    WatchlistRowStatus,
)

_TS = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
_EUR = QuoteUnit("EUR", Decimal("1"))
_VERIFIED_DAY = date(2026, 11, 8)


def _sheet_price(amount: str = "100") -> Valuation:
    """Create a synthetic EUR sheet valuation."""
    return Valuation(
        Decimal(amount),
        ValueStatus.AVAILABLE,
        Provenance(ValuationSource.SHEET, _TS),
        _EUR,
    )


def _instrument(
    isin: str,
    name: str,
    *,
    instrument_type: InstrumentType = InstrumentType.STOCK,
    row: int = 2,
    equity_form: EquityForm | None = EquityForm.SHARE,
    share_class: str | None = None,
    symbol: str | None = "SYN.DE",
    venue: str | None = "GER",
    currency: str | None = "EUR",
    verified_on: date | None = _VERIFIED_DAY,
    category: str | None = "Demo",
    google_symbol: str | None = None,
) -> InstrumentRecord:
    """Create a synthetic ADR-0012 InstrumentRecord."""
    return InstrumentRecord(
        isin=isin,
        name=name,
        instrument_type=instrument_type,
        source_row=row,
        equity_form=equity_form if instrument_type is InstrumentType.STOCK else None,
        share_class=share_class if instrument_type is InstrumentType.ETF else None,
        category=category,
        google_symbol=google_symbol,
        yahoo_symbol=symbol,
        yahoo_venue=venue,
        currency=currency,
        verified_on=verified_on,
    )


def _watch_item(
    name: str,
    *,
    row: int = 2,
    symbol: str | None = "SYN.DE",
    venue: str | None = "GER",
    currency: str | None = "EUR",
    isin: str | None = "DE0000000010",
    instrument_type: InstrumentType | None = InstrumentType.STOCK,
    status: WatchlistRowStatus | None = None,
    category: str | None = "Demo",
) -> WatchlistItem:
    """Create a synthetic parsed WatchlistItem."""
    if status is None:
        status = (
            WatchlistRowStatus.MAPPED
            if all(value is not None for value in (symbol, venue, currency))
            else WatchlistRowStatus.SHEET_ONLY
        )
    mapping = (
        WatchlistMapping(symbol, venue, currency, instrument_type)
        if status is WatchlistRowStatus.MAPPED
        else None
    )
    return WatchlistItem(
        name=name,
        source_row=row,
        sheet_price=_sheet_price(),
        status=status,
        mapping=mapping,
        instrument_type=instrument_type,
        category=category,
        isin=isin,
    )


def test_ac1_existing_compatible_membership_yields_already_present() -> None:
    """Re-evaluating an existing verified Watchlist member returns already_present."""
    record = _instrument("DE0000000010", "Orion Tech AG", google_symbol="ETR:ORI")
    item = _watch_item("Orion Tech AG", isin="DE0000000010")
    candidate = WatchlistCandidate.from_report_listing(
        ReportListing(
            name="Orion Tech AG",
            symbol="SYN.DE",
            venue="GER",
            currency="EUR",
            isin="DE0000000010",
            share_form=EquityForm.SHARE,
        ),
        instrument_type=InstrumentType.STOCK,
    )

    result = resolve_watchlist_candidate(
        candidate,
        instruments=(record,),
        watchlist_items=(item,),
        held_isins=("DE0000000010",),
    )

    assert result.action is ResolutionAction.ALREADY_PRESENT
    assert result.reason == "already_present_verified"
    assert result.identity_status is IdentityStatus.VERIFIED
    assert result.verified_instrument_id == "DE0000000010"
    assert result.provisional_match is None
    assert result.matched_watchlist_row == 2
    assert result.in_portfolio is True
    assert result.instrument_proposal is None
    assert result.watchlist_proposal is None


def test_ac1_report_listing_without_share_form_matches_verified_member() -> None:
    """An omitted optional share_form does not conflict with an existing verified share."""
    record = _instrument("US0000000010", "Polaris Corp", symbol="POL", venue="NMS", currency="USD")
    item = _watch_item(
        "Polaris Corp",
        symbol="POL",
        venue="NMS",
        currency="USD",
        isin="US0000000010",
    )
    candidate = WatchlistCandidate.from_report_listing(
        ReportListing(
            name="Polaris Corp",
            symbol="POL",
            venue="NMS",
            currency="USD",
            isin="US0000000010",
            share_form=None,
        )
    )

    result = resolve_watchlist_candidate(
        candidate,
        instruments=(record,),
        watchlist_items=(item,),
    )

    assert result.action is ResolutionAction.ALREADY_PRESENT
    assert result.identity_status is IdentityStatus.VERIFIED
    assert result.verified_instrument_id == "US0000000010"


def test_ac1_verified_instrument_removed_from_watchlist_reused_even_when_held() -> None:
    """A portfolio holding alone is not Watchlist membership; removed rows are re-added."""
    record = _instrument("DE0000000010", "Orion Tech AG", google_symbol="ETR:ORI")
    candidate = WatchlistCandidate(
        name="Orion Tech AG",
        symbol="syn.de",
        venue="ger",
        currency="eur",
        isin="de0000000010",
        instrument_type=InstrumentType.STOCK,
        equity_form=EquityForm.SHARE,
    )

    result = resolve_watchlist_candidate(
        candidate,
        instruments=(record,),
        watchlist_items=(),
        held_isins=("DE0000000010",),
    )

    assert result.action is ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT
    assert result.reason == "reuse_existing_verified_instrument"
    assert result.identity_status is IdentityStatus.VERIFIED
    assert result.verified_instrument_id == "DE0000000010"
    assert result.in_portfolio is True
    assert result.instrument_proposal is None
    assert result.watchlist_proposal is not None
    assert result.watchlist_proposal.isin == "DE0000000010"
    assert result.watchlist_proposal.ticker == "ORI"


def test_ac1_unverified_instrument_outside_watchlist_reused_provisional() -> None:
    """An unverified Instrumente row is reused unchanged without fabricating verified_id."""
    record = _instrument("DE0000000010", "Orion Tech AG", verified_on=None)
    candidate = WatchlistCandidate(
        name="Orion Tech AG",
        symbol="SYN.DE",
        venue="GER",
        currency="EUR",
        isin="DE0000000010",
        instrument_type=InstrumentType.STOCK,
        equity_form=EquityForm.SHARE,
    )

    result = resolve_watchlist_candidate(
        candidate,
        instruments=(record,),
        watchlist_items=(),
    )

    assert result.action is ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT
    assert result.reason == "reuse_existing_unverified_instrument"
    assert result.identity_status is IdentityStatus.PROVISIONAL
    assert result.verified_instrument_id is None
    assert result.provisional_match == ProvisionalMatch("SYN.DE", "GER", "EUR", "DE0000000010")
    assert result.instrument_proposal is None


@pytest.mark.parametrize(
    ("symbol", "venue", "currency"),
    [
        ("ORION.DE", "GER", "EUR"),
        ("ORION.F", "FRA", "EUR"),
        ("ORION.SG", "STU", "EUR"),
        ("ORION.MU", "MUN", "EUR"),
        ("ORION.DU", "DUS", "EUR"),
        ("ORION", "NMS", "USD"),
        ("ORION", "NGM", "USD"),
        ("ORION", "NCM", "USD"),
        ("ORION", "NYQ", "USD"),
        ("ORION", "ASE", "USD"),
        ("ORION", "PCX", "USD"),
        ("9001.T", "JPX", "JPY"),
        ("0901.HK", "HKG", "HKD"),
        ("ORION.PA", "PAR", "EUR"),
        ("ORION.SW", "EBS", "CHF"),
    ],
)
def test_ac2_unknown_complete_tuple_without_isin_creates_unverified_candidate(
    symbol: str, venue: str, currency: str
) -> None:
    """Unknown complete listing tuples without ISIN propose only a Watchlist candidate."""
    candidate = WatchlistCandidate(
        name="Vega Systems",
        symbol=symbol.lower(),
        venue=venue.lower(),
        currency=currency.lower(),
        isin=None,
        instrument_type=InstrumentType.STOCK,
    )

    result = resolve_watchlist_candidate(candidate, instruments=(), watchlist_items=())

    assert result.action is ResolutionAction.ADD_WATCHLIST_CANDIDATE
    assert result.reason == "new_unverified_candidate"
    assert result.identity_status is IdentityStatus.PROVISIONAL
    assert result.verified_instrument_id is None
    assert result.provisional_match == ProvisionalMatch(symbol, venue, currency, None)
    assert result.instrument_proposal is None
    assert result.watchlist_proposal == WatchlistProposal(
        name="Vega Systems",
        isin=None,
        symbol=symbol,
        venue=venue,
        currency=currency,
        instrument_type=InstrumentType.STOCK,
        preserve_formula_columns=False,
    )


def test_ac2_existing_provisional_watchlist_row_reused_and_removed_reproposed() -> None:
    """A tuple-only Watchlist row yields already_present, and when removed proposes again."""
    item = _watch_item("Vega Systems", symbol="VEGA.DE", venue="GER", currency="EUR", isin=None)
    candidate = WatchlistCandidate(
        name="Vega Systems",
        symbol="VEGA.DE",
        venue="GER",
        currency="EUR",
        isin=None,
        instrument_type=InstrumentType.STOCK,
    )

    present = resolve_watchlist_candidate(
        candidate, instruments=(), watchlist_items=(item,)
    )
    assert present.action is ResolutionAction.ALREADY_PRESENT
    assert present.reason == "already_present_provisional"
    assert present.identity_status is IdentityStatus.PROVISIONAL
    assert present.verified_instrument_id is None
    assert present.provisional_match == ProvisionalMatch("VEGA.DE", "GER", "EUR", None)

    removed = resolve_watchlist_candidate(candidate, instruments=(), watchlist_items=())
    assert removed.action is ResolutionAction.ADD_WATCHLIST_CANDIDATE
    assert removed.instrument_proposal is None


def test_ac2_tuple_without_isin_matching_existing_instrument_never_infers_isin() -> None:
    """Without an ISIN, an existing Instrumente match asks for review instead of inferring."""
    record = _instrument("DE0000000010", "Orion Tech AG", symbol="ORI.DE", venue="GER")
    candidate = WatchlistCandidate(
        name="Orion Tech AG",
        symbol="ORI.DE",
        venue="GER",
        currency="EUR",
        isin=None,
        instrument_type=InstrumentType.STOCK,
    )

    result = resolve_watchlist_candidate(
        candidate,
        instruments=(record,),
        watchlist_items=(),
    )

    assert result.action is ResolutionAction.NEEDS_REVIEW
    assert result.reason == "provisional_instrument_match"
    assert result.identity_status is IdentityStatus.PROVISIONAL
    assert result.verified_instrument_id is None
    assert result.provisional_match == ProvisionalMatch("ORI.DE", "GER", "EUR", "DE0000000010")
    assert result.matched_instrument_isin == "DE0000000010"


@pytest.mark.parametrize(
    ("formula_backed", "has_isin", "has_mapping", "isin", "expected_action", "expected_reason"),
    [
        (True, True, True, "DE0000000020", ResolutionAction.PROPOSE_INSTRUMENT_AND_WATCHLIST, "new_unverified_instrument"),
        (True, True, True, None, ResolutionAction.NEEDS_REVIEW, "formula_layout_requires_isin"),
        (False, True, False, None, ResolutionAction.NEEDS_REVIEW, "layout_missing_mapping_columns"),
        (False, False, True, "DE0000000020", ResolutionAction.NEEDS_REVIEW, "layout_missing_isin_column"),
    ],
)
def test_formula_and_layout_constraints(
    formula_backed: bool,
    has_isin: bool,
    has_mapping: bool,
    isin: str | None,
    expected_action: ResolutionAction,
    expected_reason: str,
) -> None:
    """Layouts unable to represent identity safely hold; formula layouts preserve formulas."""
    layout = WatchlistLayout(
        has_isin_column=has_isin,
        has_mapping_columns=has_mapping,
        formula_backed_mapping=formula_backed,
    )
    candidate = WatchlistCandidate(
        name="Helios AG",
        symbol="HEL.DE",
        venue="GER",
        currency="EUR",
        isin=isin,
        instrument_type=InstrumentType.STOCK,
        equity_form=EquityForm.SHARE,
    )

    result = resolve_watchlist_candidate(
        candidate,
        instruments=(),
        watchlist_items=(),
        layout=layout,
    )

    assert result.action is expected_action
    assert result.reason == expected_reason
    if expected_action is ResolutionAction.PROPOSE_INSTRUMENT_AND_WATCHLIST:
        assert result.watchlist_proposal is not None
        assert result.watchlist_proposal.preserve_formula_columns is True
        assert result.watchlist_proposal.symbol is None
        assert result.watchlist_proposal.venue is None
        assert result.watchlist_proposal.currency is None
        assert result.instrument_proposal is not None
        assert result.instrument_proposal.verified_on is None


def test_formula_backed_blank_watchlist_row_matches_provisionally_without_isin() -> None:
    """A formula-backed Watchlist row blank due to empty geprueft counts as already_present."""
    record = _instrument(
        "DE0000000010",
        "Orion Tech AG",
        symbol="ORI.DE",
        venue="GER",
        currency="EUR",
        verified_on=None,
    )
    blank_formula_row = _watch_item(
        "Orion Tech AG",
        symbol=None,
        venue=None,
        currency=None,
        isin="DE0000000010",
        status=WatchlistRowStatus.SHEET_ONLY,
    )
    candidate = WatchlistCandidate(
        name="Orion Tech AG",
        symbol="ORI.DE",
        venue="GER",
        currency="EUR",
        isin=None,
        instrument_type=InstrumentType.STOCK,
    )

    result = resolve_watchlist_candidate(
        candidate,
        instruments=(record,),
        watchlist_items=(blank_formula_row,),
        layout=WatchlistLayout(formula_backed_mapping=True),
    )

    assert result.action is ResolutionAction.ALREADY_PRESENT
    assert result.reason == "already_present_provisional_formula"
    assert result.identity_status is IdentityStatus.PROVISIONAL
    assert result.verified_instrument_id is None
    assert result.provisional_match == ProvisionalMatch("ORI.DE", "GER", "EUR", "DE0000000010")
    assert result.matched_watchlist_row == 2


def test_reordering_rows_does_not_change_decision() -> None:
    """Row order and source_row numbers never affect identity or action."""
    inst_a = _instrument("DE0000000010", "Orion Tech AG", row=2, symbol="ORI.DE")
    inst_b = _instrument("US0000000020", "Polaris Corp", row=3, symbol="POL", venue="NMS", currency="USD")
    item_a = _watch_item("Orion Tech AG", row=2, symbol="ORI.DE", isin="DE0000000010")
    item_b = _watch_item("Polaris Corp", row=3, symbol="POL", venue="NMS", currency="USD", isin="US0000000020")
    candidate = WatchlistCandidate(
        name="Polaris Corp",
        symbol="POL",
        venue="NMS",
        currency="USD",
        isin="US0000000020",
        instrument_type=InstrumentType.STOCK,
        equity_form=EquityForm.SHARE,
    )

    first = resolve_watchlist_candidate(
        candidate, instruments=(inst_a, inst_b), watchlist_items=(item_a, item_b)
    )
    inst_b_moved = _instrument("US0000000020", "Polaris Corp", row=9, symbol="POL", venue="NMS", currency="USD")
    item_b_moved = _watch_item("Polaris Corp", row=15, symbol="POL", venue="NMS", currency="USD", isin="US0000000020")
    second = resolve_watchlist_candidate(
        candidate, instruments=(inst_b_moved, inst_a), watchlist_items=(item_b_moved, item_a)
    )

    assert first.action == second.action == ResolutionAction.ALREADY_PRESENT
    assert first.reason == second.reason
    assert first.identity_status == second.identity_status is IdentityStatus.VERIFIED
    assert first.verified_instrument_id == second.verified_instrument_id == "US0000000020"
    assert first.matched_watchlist_row == 3
    assert second.matched_watchlist_row == 15


@pytest.mark.parametrize(
    ("candidate", "expected_reason"),
    [
        (WatchlistCandidate("X", "SYN.DE", "GER", "EUR", "BADISIN"), "invalid_isin"),
        (WatchlistCandidate("X", "bad symbol", "GER", "EUR"), "invalid_symbol"),
        (WatchlistCandidate("X", "SYN.L", "LSE", "GBP"), "unsupported_venue"),
        (WatchlistCandidate("X", "SYN.DE", "GER", "eu"), "invalid_currency"),
        (WatchlistCandidate("X", "SYN.F", "GER", "EUR"), "symbol_venue_conflict"),
        (WatchlistCandidate("X", "SYN.DE", "NMS", "USD"), "symbol_venue_conflict"),
        (WatchlistCandidate("X", "SYN.DE", "GER", "USD"), "currency_venue_conflict"),
        (WatchlistCandidate("X", "SYN", "NMS", "EUR"), "currency_venue_conflict"),
        (WatchlistCandidate("X", "SYN.SW", "EBS", "EUR"), "currency_venue_conflict"),
        (WatchlistCandidate("X", "SYN.DE", None, "EUR"), "incomplete_listing_tuple"),
        (WatchlistCandidate("X", None, "GER", "EUR"), "incomplete_listing_tuple"),
        (WatchlistCandidate("X", "SYN.DE", "GER", None), "incomplete_listing_tuple"),
        (
            WatchlistCandidate(
                "X", "SYN.DE", "GER", "EUR", instrument_type=InstrumentType.DERIVATIVE
            ),
            "unsupported_security_type",
        ),
        (
            WatchlistCandidate(
                "X",
                "SYN.DE",
                "GER",
                "EUR",
                instrument_type=InstrumentType.STOCK,
                share_class="Acc",
            ),
            "incompatible_share_metadata",
        ),
        (
            WatchlistCandidate(
                "X",
                "SYN.DE",
                "GER",
                "EUR",
                instrument_type=InstrumentType.ETF,
                equity_form=EquityForm.SHARE,
            ),
            "incompatible_share_metadata",
        ),
        (
            WatchlistCandidate("X", "SYN.DE", "GER", "EUR", share_class="   "),
            "incompatible_share_metadata",
        ),
    ],
)
def test_ac3_invalid_incomplete_and_unsupported_inputs_hold_for_review(
    candidate: WatchlistCandidate, expected_reason: str
) -> None:
    """Malformed, incomplete, conflicting or derivative inputs always yield needs_review."""
    result = resolve_watchlist_candidate(candidate, instruments=(), watchlist_items=())

    assert result.action is ResolutionAction.NEEDS_REVIEW
    assert result.reason == expected_reason
    assert result.identity_status is IdentityStatus.PROVISIONAL
    assert result.verified_instrument_id is None
    assert result.instrument_proposal is None
    assert result.watchlist_proposal is None


def test_ac3_conflicting_isin_and_duplicate_symbol_require_review() -> None:
    """Conflicting ISINs and duplicate symbols across venues/ISINs hold for review."""
    existing = _instrument("DE0000000010", "Orion Tech AG", symbol="ORI.DE", venue="GER")
    watch_existing = _watch_item("Orion Tech AG", symbol="ORI.DE", isin="DE0000000010")

    conflict_isin = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Orion Tech AG",
            symbol="ORI.DE",
            venue="GER",
            currency="EUR",
            isin="DE0000000099",
            instrument_type=InstrumentType.STOCK,
            equity_form=EquityForm.SHARE,
        ),
        instruments=(existing,),
        watchlist_items=(watch_existing,),
    )
    assert conflict_isin.action is ResolutionAction.NEEDS_REVIEW
    assert conflict_isin.reason == "conflicting_isin"

    dup_a = _instrument("DE0000000010", "Orion A", row=2, symbol="ORI.DE", venue="GER")
    dup_b = _instrument("DE0000000011", "Orion B", row=3, symbol="ORI.DE", venue="GER")
    dup_result = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Orion A",
            symbol="ORI.DE",
            venue="GER",
            currency="EUR",
            isin="DE0000000010",
            instrument_type=InstrumentType.STOCK,
            equity_form=EquityForm.SHARE,
        ),
        instruments=(dup_a, dup_b),
        watchlist_items=(),
    )
    assert dup_result.action is ResolutionAction.NEEDS_REVIEW
    assert dup_result.reason == "duplicate_symbol_conflict"

    ambiguous_venue = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Orion Global",
            symbol="ORI",
            venue="NYQ",
            currency="USD",
            isin=None,
            instrument_type=InstrumentType.STOCK,
        ),
        instruments=(
            _instrument("US0000000010", "Orion Global", symbol="ORI", venue="NMS", currency="USD"),
        ),
        watchlist_items=(),
    )
    assert ambiguous_venue.action is ResolutionAction.NEEDS_REVIEW
    assert ambiguous_venue.reason == "ambiguous_symbol_venue"


def test_ac3_duplicate_isin_and_orphaned_watchlist_require_review() -> None:
    """Duplicate ISINs or Watchlist rows missing from Instrumente require review."""
    dup_inst = (
        _instrument("DE0000000010", "Orion Tech AG", row=2),
        _instrument("DE0000000010", "Orion Tech AG", row=3),
    )
    candidate = WatchlistCandidate(
        name="Orion Tech AG",
        symbol="SYN.DE",
        venue="GER",
        currency="EUR",
        isin="DE0000000010",
        instrument_type=InstrumentType.STOCK,
        equity_form=EquityForm.SHARE,
    )
    assert (
        resolve_watchlist_candidate(candidate, instruments=dup_inst, watchlist_items=()).reason
        == "duplicate_instrument_isin"
    )

    orphan = _watch_item("Orion Tech AG", isin="DE0000000010")
    assert (
        resolve_watchlist_candidate(candidate, instruments=(), watchlist_items=(orphan,)).reason
        == "watchlist_without_instrument"
    )


def test_ac3_similar_name_only_row_and_adr_never_link_by_name() -> None:
    """Name-only Watchlist rows and ADRs sharing a company name never auto-link."""
    name_only = _watch_item(
        "Orion Tech AG",
        symbol=None,
        venue=None,
        currency=None,
        isin=None,
        status=WatchlistRowStatus.SHEET_ONLY,
    )
    candidate = WatchlistCandidate(
        name="Orion Tech ADR",
        symbol="ORNY",
        venue="NYQ",
        currency="USD",
        isin=None,
        instrument_type=InstrumentType.STOCK,
        equity_form=EquityForm.ADR,
    )

    result = resolve_watchlist_candidate(
        candidate,
        instruments=(),
        watchlist_items=(name_only,),
    )

    assert result.action is ResolutionAction.NEEDS_REVIEW
    assert result.reason == "similar_name_requires_review"
    assert result.verified_instrument_id is None


def test_ac3_and_ac4_adr_vs_share_and_etf_share_class_handling() -> None:
    """Conflicting share form/class requires review; distinct ISIN proposes unverified."""
    ordinary = _instrument(
        "DE0000000010",
        "Orion Tech AG",
        symbol="ORI.DE",
        venue="GER",
        currency="EUR",
        equity_form=EquityForm.SHARE,
    )
    etf_acc = _instrument(
        "IE0000000010",
        "Global Equity ETF Acc",
        instrument_type=InstrumentType.ETF,
        equity_form=None,
        share_class="Acc",
        symbol="GLEA.DE",
        venue="GER",
        currency="EUR",
    )

    form_conflict = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Orion Tech AG",
            symbol="ORI.DE",
            venue="GER",
            currency="EUR",
            isin="DE0000000010",
            instrument_type=InstrumentType.STOCK,
            equity_form=EquityForm.ADR,
        ),
        instruments=(ordinary,),
        watchlist_items=(),
    )
    assert form_conflict.action is ResolutionAction.NEEDS_REVIEW
    assert form_conflict.reason == "equity_form_conflict"

    distinct_adr = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Orion Tech ADR",
            symbol="ORNY",
            venue="NYQ",
            currency="USD",
            isin="US0000000090",
            instrument_type=InstrumentType.STOCK,
            equity_form=EquityForm.ADR,
        ),
        instruments=(ordinary,),
        watchlist_items=(),
    )
    assert distinct_adr.action is ResolutionAction.PROPOSE_INSTRUMENT_AND_WATCHLIST
    assert distinct_adr.identity_status is IdentityStatus.PROVISIONAL
    assert distinct_adr.verified_instrument_id is None
    assert distinct_adr.instrument_proposal is not None
    assert distinct_adr.instrument_proposal.equity_form is EquityForm.ADR
    assert distinct_adr.instrument_proposal.verified_on is None

    class_conflict = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Global Equity ETF Dist",
            symbol="GLEA.DE",
            venue="GER",
            currency="EUR",
            isin="IE0000000010",
            instrument_type=InstrumentType.ETF,
            share_class="Dist",
        ),
        instruments=(etf_acc,),
        watchlist_items=(),
    )
    assert class_conflict.action is ResolutionAction.NEEDS_REVIEW
    assert class_conflict.reason == "share_class_conflict"

    distinct_class = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Global Equity ETF Dist",
            symbol="GLED.DE",
            venue="GER",
            currency="EUR",
            isin="IE0000000011",
            instrument_type=InstrumentType.ETF,
            share_class="Dist",
        ),
        instruments=(etf_acc,),
        watchlist_items=(),
    )
    assert distinct_class.action is ResolutionAction.PROPOSE_INSTRUMENT_AND_WATCHLIST
    assert distinct_class.instrument_proposal is not None
    assert distinct_class.instrument_proposal.share_class == "Dist"
    assert distinct_class.instrument_proposal.verified_on is None


@pytest.mark.parametrize(
    ("candidate", "expected_reason"),
    [
        (
            WatchlistCandidate(None, "NEW.DE", "GER", "EUR", "DE0000000091", InstrumentType.STOCK, EquityForm.SHARE),
            "missing_master_data",
        ),
        (
            WatchlistCandidate("New AG", "NEW.DE", "GER", "EUR", "DE0000000091", None, EquityForm.SHARE),
            "missing_master_data",
        ),
        (
            WatchlistCandidate("New AG", "NEW.DE", "GER", "EUR", "DE0000000091", InstrumentType.STOCK, None),
            "missing_equity_form",
        ),
        (
            WatchlistCandidate("New ETF", "NEW.DE", "GER", "EUR", "IE0000000091", InstrumentType.ETF, None, None),
            "missing_share_class",
        ),
    ],
)
def test_ac4_new_isin_without_complete_master_data_requires_review(
    candidate: WatchlistCandidate, expected_reason: str
) -> None:
    """A new ISIN missing name, type, equity_form or share_class holds for review."""
    result = resolve_watchlist_candidate(candidate, instruments=(), watchlist_items=())
    assert result.action is ResolutionAction.NEEDS_REVIEW
    assert result.reason == expected_reason
    assert result.instrument_proposal is None


def test_invariants_prevent_verified_on_or_provisional_verified_id() -> None:
    """Domain dataclasses forbid setting geprueft or mixing provisional and verified IDs."""
    with pytest.raises(ValueError, match="verified_on"):
        InstrumentProposal(
            isin="DE0000000091",
            name="New AG",
            instrument_type=InstrumentType.STOCK,
            yahoo_symbol="NEW.DE",
            yahoo_venue="GER",
            currency="EUR",
            equity_form=EquityForm.SHARE,
            verified_on=_VERIFIED_DAY,
        )
    with pytest.raises(ValueError, match="verified_instrument_id"):
        CandidateResolution(
            action=ResolutionAction.NEEDS_REVIEW,
            reason="invalid_isin",
            identity_status=IdentityStatus.PROVISIONAL,
            verified_instrument_id="DE0000000091",
        )


def test_verified_date_with_missing_form_or_blank_share_class_requires_review() -> None:
    """Incomplete geprueft rows dropped by verified_listings still hold for review."""
    bad_stock = _instrument(
        "DE0000000010",
        "Orion Tech AG",
        equity_form=None,
        symbol="ORI.DE",
        venue="GER",
        currency="EUR",
        verified_on=_VERIFIED_DAY,
    )
    stock_with_isin = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Orion Tech AG",
            symbol="ORI.DE",
            venue="GER",
            currency="EUR",
            isin="DE0000000010",
        ),
        instruments=(bad_stock,),
        watchlist_items=(),
    )
    assert stock_with_isin.action is ResolutionAction.NEEDS_REVIEW
    assert stock_with_isin.reason == "missing_instrument_equity_form"

    stock_without_isin = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Orion Tech AG",
            symbol="ORI.DE",
            venue="GER",
            currency="EUR",
            isin=None,
        ),
        instruments=(bad_stock,),
        watchlist_items=(),
    )
    assert stock_without_isin.action is ResolutionAction.NEEDS_REVIEW
    assert stock_without_isin.reason == "missing_instrument_equity_form"

    blank_class_etf = _instrument(
        "IE0000000010",
        "Global Equity ETF",
        instrument_type=InstrumentType.ETF,
        equity_form=None,
        share_class="   ",
        symbol="GLEA.DE",
        venue="GER",
        currency="EUR",
        verified_on=_VERIFIED_DAY,
    )
    etf_blank_result = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Global Equity ETF",
            symbol="GLEA.DE",
            venue="GER",
            currency="EUR",
            isin="IE0000000010",
        ),
        instruments=(blank_class_etf,),
        watchlist_items=(),
    )
    assert etf_blank_result.action is ResolutionAction.NEEDS_REVIEW
    assert etf_blank_result.reason == "missing_instrument_share_class"

    padded_class_etf = _instrument(
        "IE0000000011",
        "Global Equity ETF Acc",
        instrument_type=InstrumentType.ETF,
        equity_form=None,
        share_class=" Acc ",
        symbol="GLED.DE",
        venue="GER",
        currency="EUR",
        verified_on=_VERIFIED_DAY,
    )
    etf_padded_result = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Global Equity ETF Acc",
            symbol="GLED.DE",
            venue="GER",
            currency="EUR",
            isin="IE0000000011",
            instrument_type=InstrumentType.ETF,
            share_class="Acc",
        ),
        instruments=(padded_class_etf,),
        watchlist_items=(
            _watch_item(
                "Global Equity ETF Acc",
                symbol="GLED.DE",
                venue="GER",
                currency="EUR",
                isin="IE0000000011",
                instrument_type=InstrumentType.ETF,
            ),
        ),
    )
    assert etf_padded_result.action is ResolutionAction.ALREADY_PRESENT
    assert etf_padded_result.reason == "already_present_verified"


def test_similar_name_detection_preserves_unicode_umlauts() -> None:
    """Unicode letters stay intact so distinct umlaut names do not collide."""
    existing = _watch_item(
        "Öko Energy AG",
        symbol=None,
        venue=None,
        currency=None,
        isin=None,
        status=WatchlistRowStatus.SHEET_ONLY,
    )
    distinct = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Äko Energy AG",
            symbol="AEKO.DE",
            venue="GER",
            currency="EUR",
            isin=None,
            instrument_type=InstrumentType.STOCK,
        ),
        instruments=(),
        watchlist_items=(existing,),
    )
    assert distinct.action is ResolutionAction.ADD_WATCHLIST_CANDIDATE
    assert distinct.reason == "new_unverified_candidate"

    same_umlaut_adr = resolve_watchlist_candidate(
        WatchlistCandidate(
            name="Öko Energy ADR",
            symbol="OEKO",
            venue="NYQ",
            currency="USD",
            isin=None,
            instrument_type=InstrumentType.STOCK,
            equity_form=EquityForm.ADR,
        ),
        instruments=(),
        watchlist_items=(existing,),
    )
    assert same_umlaut_adr.action is ResolutionAction.NEEDS_REVIEW
    assert same_umlaut_adr.reason == "similar_name_requires_review"
