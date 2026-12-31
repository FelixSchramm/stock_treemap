"""Offline tests for the opt-in Watchlist Sheets writer (#544).

Uses synthetic workbooks, credentials and local temporary directories only;
pytest blocks IP sockets throughout. Covers AC1-AC4, security boundaries,
formula preservation, raw literal strings, partial rows, tuple reconciliation
and response-loss handling.
"""

from __future__ import annotations

import json
import os
import stat
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType

import pytest
from requests.exceptions import Timeout

from portfolio_dashboard import watchlist_writer
from portfolio_dashboard.analysis_report_store import IdentityStatus
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.instruments import EquityForm
from portfolio_dashboard.models import InstrumentType
from portfolio_dashboard.owner_claims import compute_owner_ref
from portfolio_dashboard.sheet_tables import INSTRUMENT_COLUMNS
from portfolio_dashboard.sheets_adapter import SHEETS_READONLY_SCOPE
from portfolio_dashboard.sheets_session import build_readonly_session_from_info
from portfolio_dashboard.watchlist_identity import (
    ResolutionAction,
    WatchlistCandidate,
)
from portfolio_dashboard.watchlist_sheet import BASIC_HEADERS, OPTIONAL_HEADERS
from portfolio_dashboard.watchlist_writer import (
    SHEETS_WRITE_SCOPE,
    TUPLE_ASSOC_FILENAME,
    FakeSheetsSession,
    FakeWatchlistMembershipWriter,
    InMemoryTupleAssociationStore,
    MembershipWriteRequest,
    MembershipWriteStatus,
    SheetsWatchlistMembershipWriter,
    SheetsWriterCredentialError,
    SqliteTupleAssociationStore,
    TupleAssociationError,
    TupleAssociationState,
    WatchlistMembershipWriter,
    WatchlistWriteGrant,
    WatchlistWriterConfig,
    _FakeHttpResponse,
    build_writer_session,
    build_writer_session_from_info,
    cell_empty,
    cell_formula,
    cell_value,
    load_watchlist_writer_config,
)

NOW = datetime(2026, 12, 31, 8, 0, tzinfo=UTC)
SHEET_ID = "synthetic-workbook-001"
OTHER_SHEET_ID = "synthetic-workbook-999"
OWNER_REF = compute_owner_ref("https://issuer.example.invalid", "owner-sub-1")
OTHER_OWNER_REF = compute_owner_ref("https://issuer.example.invalid", "other-sub-2")
INTENT_1 = "1" * 32
INTENT_2 = "2" * 32
REPORT_1 = "a" * 32
REPORT_2 = "b" * 32
ISIN_1 = "DE0000000017"
ISIN_2 = "US0000000023"
WL_RANGE = "'Watchlist'!A1:K10"
WL_HEADERS = (*BASIC_HEADERS, *OPTIONAL_HEADERS)


def _grant(
    *,
    owner_ref: str = OWNER_REF,
    spreadsheet_id: str = SHEET_ID,
    intent_id: str = INTENT_1,
    report_id: str = REPORT_1,
    allow_new_instrument: bool = False,
) -> WatchlistWriteGrant:
    return WatchlistWriteGrant(
        owner_ref=owner_ref,
        spreadsheet_id=spreadsheet_id,
        intent_id=intent_id,
        report_id=report_id,
        granted_at=NOW,
        allow_new_instrument=allow_new_instrument,
    )


def _config(
    *,
    enabled: bool = True,
    spreadsheet_id: str = SHEET_ID,
    watchlist_range: str = WL_RANGE,
    allow_new_instruments: bool = False,
    expected_owner_ref: str | None = OWNER_REF,
) -> WatchlistWriterConfig:
    return WatchlistWriterConfig(
        enabled=enabled,
        spreadsheet_id=spreadsheet_id,
        watchlist_range=watchlist_range,
        allow_new_instruments=allow_new_instruments,
        expected_owner_ref=expected_owner_ref,
    )


def _inst_headers() -> list[dict[str, object]]:
    return [cell_value(col) for col in INSTRUMENT_COLUMNS]


def _inst_row(
    *,
    isin: str = ISIN_1,
    name: str = "Synthetik AG",
    typ: str = "Aktie",
    aktienform: str = "share",
    anteilsklasse: str = "",
    basiswert_isin: str = "",
    kategorie: str = "Demo",
    google_symbol: str = "ETR:SYN",
    yahoo_symbol: str = "SYN.DE",
    yahoo_venue: str = "GER",
    waehrung: str = "EUR",
    geprueft: str | int = "",
) -> list[dict[str, object]]:
    vals = [
        isin, name, typ, aktienform, anteilsklasse, basiswert_isin,
        kategorie, google_symbol, yahoo_symbol, yahoo_venue, waehrung, geprueft,
    ]
    return [cell_empty() if v == "" else cell_value(v) for v in vals]


def _wl_header_row(headers: tuple[str, ...] = WL_HEADERS) -> list[dict[str, object]]:
    return [cell_value(h) for h in headers]


def _formula_wl_row(
    row_num: int,
    *,
    name: str = "",
    isin: str = "",
    price: object = "",
    change: object = "",
    net: object = "",
    symbol: object = "",
    venue: object = "",
    currency: object = "",
    ticker: str = "",
    typ: str = "",
    category: str = "",
) -> list[dict[str, object]]:
    return [
        cell_empty() if name == "" else cell_value(name),
        cell_formula(f'=IF(K{row_num}="","",VLOOKUP(K{row_num},Prices!A:B,2,FALSE))', price),
        cell_formula(f'=IF(K{row_num}="","",VLOOKUP(K{row_num},Prices!A:C,3,FALSE))', change),
        cell_formula(f'=IF(K{row_num}="","",VLOOKUP(K{row_num},Prices!A:D,4,FALSE))', net),
        cell_empty() if ticker == "" else cell_value(ticker),
        cell_empty() if typ == "" else cell_value(typ),
        cell_formula(f'=IF(K{row_num}="","",VLOOKUP(K{row_num},Instrumente!A:L,9,FALSE))', symbol),
        cell_formula(f'=IF(K{row_num}="","",VLOOKUP(K{row_num},Instrumente!A:L,10,FALSE))', venue),
        cell_formula(f'=IF(K{row_num}="","",VLOOKUP(K{row_num},Instrumente!A:L,11,FALSE))', currency),
        cell_empty() if category == "" else cell_value(category),
        cell_empty() if isin == "" else cell_value(isin),
    ]


def _input_wl_row(
    row_num: int,
    *,
    name: str = "",
    isin: str = "",
    symbol: str = "",
    venue: str = "",
    currency: str = "",
    typ: str = "",
    price_formula: bool = True,
    price_eval: object = "",
) -> list[dict[str, object]]:
    price_cell = (
        cell_formula(f'=IF(G{row_num}="","",GOOGLEFINANCE(G{row_num}))', price_eval)
        if price_formula
        else cell_empty()
    )
    return [
        cell_empty() if name == "" else cell_value(name),
        price_cell,
        cell_empty(),
        cell_empty(),
        cell_empty(),
        cell_empty() if typ == "" else cell_value(typ),
        cell_empty() if symbol == "" else cell_value(symbol),
        cell_empty() if venue == "" else cell_value(venue),
        cell_empty() if currency == "" else cell_value(currency),
        cell_empty(),
        cell_empty() if isin == "" else cell_value(isin),
    ]


def _candidate(
    *,
    name: str = "Synthetik AG",
    symbol: str = "SYN.DE",
    venue: str = "GER",
    currency: str = "EUR",
    isin: str | None = ISIN_1,
    instrument_type: InstrumentType | None = InstrumentType.STOCK,
    equity_form: EquityForm | None = EquityForm.SHARE,
    share_class: str | None = None,
    category: str | None = "Demo",
) -> WatchlistCandidate:
    return WatchlistCandidate(
        name=name,
        symbol=symbol,
        venue=venue,
        currency=currency,
        isin=isin,
        instrument_type=instrument_type,
        equity_form=equity_form,
        share_class=share_class,
        category=category,
    )


def _private_dir(tmp_path: Path) -> Path:
    store_dir = tmp_path / "private_writer"
    store_dir.mkdir(mode=0o700)
    return store_dir


def test_config_is_disabled_by_default_and_checks_separation(tmp_path):
    base = {
        "REPORTS_ENABLED": "1",
        "REPORTS_WRITER_ENABLED": "1",
        "WATCHLIST_WRITER_ENABLED": "1",
        "PORTFOLIO_SHEET_ID": SHEET_ID,
        "WATCHLIST_WRITER_SHEET_ID": SHEET_ID,
        "PORTFOLIO_WATCHLIST_RANGE": WL_RANGE,
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": str(tmp_path / "reader.json"),
        "WATCHLIST_WRITER_CREDENTIALS_FILE": str(tmp_path / "writer.json"),
        "REPORTS_OIDC_ISSUER": "https://issuer.example.invalid",
        "REPORTS_OIDC_OWNER_SUBJECT": "owner-sub-1",
    }
    assert load_watchlist_writer_config({}).enabled is False
    for flag in ("REPORTS_ENABLED", "REPORTS_WRITER_ENABLED", "WATCHLIST_WRITER_ENABLED"):
        env = dict(base)
        env[flag] = "0"
        assert load_watchlist_writer_config(env).enabled is False

    cfg = load_watchlist_writer_config(base)
    assert cfg.enabled is True
    assert cfg.allow_new_instruments is False
    assert cfg.expected_owner_ref == OWNER_REF
    assert SHEET_ID not in repr(cfg)
    assert OWNER_REF not in repr(cfg)

    wrong_wb = dict(base, WATCHLIST_WRITER_SHEET_ID=OTHER_SHEET_ID)
    with pytest.raises(ConfigurationError) as exc:
        load_watchlist_writer_config(wrong_wb)
    assert OTHER_SHEET_ID not in str(exc.value)

    same_key = dict(base, WATCHLIST_WRITER_CREDENTIALS_FILE=base["PORTFOLIO_SHEETS_CREDENTIALS_FILE"])
    with pytest.raises(ConfigurationError):
        load_watchlist_writer_config(same_key)

    bad_tab = dict(base, PORTFOLIO_WATCHLIST_RANGE="'Instrumente'!A1:K10")
    with pytest.raises(ConfigurationError):
        load_watchlist_writer_config(bad_tab)

    partial_oidc = dict(base)
    partial_oidc.pop("REPORTS_OIDC_OWNER_SUBJECT")
    with pytest.raises(ConfigurationError):
        load_watchlist_writer_config(partial_oidc)


def test_writer_session_is_opt_in_separate_and_reader_stays_readonly(tmp_path, monkeypatch):
    reader_key = tmp_path / "reader.json"
    writer_key = tmp_path / "writer.json"
    payload = {"type": "service_account", "synthetic": "secret-material"}
    reader_key.write_text(json.dumps(payload), encoding="utf-8")
    writer_key.write_text(json.dumps(payload), encoding="utf-8")

    # Disabled by default and refuses reader key reuse.
    with pytest.raises(SheetsWriterCredentialError) as caught:
        build_writer_session(str(writer_key), enabled=False)
    assert "secret-material" not in repr(caught.value)
    assert str(writer_key) not in repr(caught.value)

    with pytest.raises(SheetsWriterCredentialError):
        build_writer_session(
            str(reader_key), enabled=True, readonly_credentials_file=str(reader_key)
        )

    from google.oauth2 import service_account

    seen_scopes: list[list[str]] = []

    def fake_from_info(info, scopes):
        seen_scopes.append(list(scopes))
        return service_account.Credentials(
            signer=None,
            service_account_email="synthetic@example.invalid",
            token_uri="https://example.invalid/token",
            scopes=scopes,
        )

    monkeypatch.setattr(service_account.Credentials, "from_service_account_info", fake_from_info)

    writer_session = build_writer_session(
        str(writer_key), enabled=True, readonly_credentials_file=str(reader_key)
    )
    reader_session = build_readonly_session_from_info(MappingProxyType(payload))

    assert writer_session.credentials.scopes == [SHEETS_WRITE_SCOPE]
    assert reader_session.credentials.scopes == [SHEETS_READONLY_SCOPE]
    assert seen_scopes == [[SHEETS_WRITE_SCOPE], [SHEETS_READONLY_SCOPE]]
    assert SHEETS_WRITE_SCOPE != SHEETS_READONLY_SCOPE

    with pytest.raises(SheetsWriterCredentialError) as bad_info:
        build_writer_session_from_info({"type": "authorized_user", "secret": "secret-material"}, enabled=True)
    assert "secret-material" not in repr(bad_info.value)
    assert bad_info.value.__cause__ is None


def test_ac1_disabled_missing_grant_wrong_workbook_and_owner_refuse_without_io():
    session = FakeSheetsSession({SHEET_ID: {"Watchlist": [_wl_header_row()], "Instrumente": [_inst_headers()]}})
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())

    # Request exposes no range, tab, workbook ID or credential fields.
    assert set(req.__slots__) == {"intent_id", "report_id", "candidate"}
    assert "Synthetik AG" not in repr(req)

    disabled = SheetsWatchlistMembershipWriter(_config(enabled=False), session)
    assert disabled.ensure_membership(req, grant=_grant()).reason == "writer_disabled"

    writer = SheetsWatchlistMembershipWriter(_config(), session)
    assert writer.ensure_membership(req, grant=None).reason == "missing_grant"
    assert writer.ensure_membership(req, grant=_grant(spreadsheet_id=OTHER_SHEET_ID)).reason == "wrong_workbook"
    assert writer.ensure_membership(req, grant=_grant(owner_ref=OTHER_OWNER_REF)).reason == "owner_mismatch"
    assert writer.ensure_membership(req, grant=_grant(intent_id=INTENT_2)).reason == "grant_mismatch"
    assert writer.ensure_membership(req, grant=_grant(report_id=REPORT_2)).reason == "grant_mismatch"

    bad_text = MembershipWriteRequest(
        intent_id=INTENT_1,
        report_id=REPORT_1,
        candidate=_candidate(name="Bad\x00Name"),
    )
    assert writer.ensure_membership(bad_text, grant=_grant()).reason == "invalid_cell_text"
    assert session.requests == []


def test_ac1_changed_headers_and_unexpected_tabs_refuse_before_mutation():
    bad_headers = (*BASIC_HEADERS[:-1], "Geändert", *OPTIONAL_HEADERS)
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(bad_headers), _formula_wl_row(2)],
            "Instrumente": [_inst_headers()],
        }
    })
    writer = SheetsWatchlistMembershipWriter(_config(), session)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())

    res = writer.ensure_membership(req, grant=_grant())
    assert res.status is MembershipWriteStatus.REFUSED
    assert res.reason == "changed_headers"
    assert all(r["method"] == "GET" for r in session.requests)

    # Duplicate optional header must be refused (reader only warns).
    dup_headers = (*BASIC_HEADERS, "Ticker", "Ticker", "Yahoo-Symbol", "Handelsplatz", "Währung", "ISIN")
    dup_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(dup_headers)],
            "Instrumente": [_inst_headers()],
        }
    })
    res_dup = SheetsWatchlistMembershipWriter(_config(), dup_session).ensure_membership(req, grant=_grant())
    assert res_dup.status is MembershipWriteStatus.REFUSED
    assert res_dup.reason == "changed_headers"
    assert all(r["method"] == "GET" for r in dup_session.requests)

    # Unexpected tab title returned by server refuses before mutation.
    tab_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [_inst_headers()],
        }
    })
    tab_session.unexpected_tab_title = "Watchlist_Copy"
    res_tab = SheetsWatchlistMembershipWriter(_config(), tab_session).ensure_membership(req, grant=_grant())
    assert res_tab.status is MembershipWriteStatus.REFUSED
    assert res_tab.reason == "unexpected_tab"
    assert all(r["method"] == "GET" for r in tab_session.requests)

    # Formula in an Instrumente header refuses before mutation.
    inst_hdr = _inst_headers()
    inst_hdr[0] = cell_formula('="isin"', "isin")
    hdr_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [inst_hdr],
        }
    })
    res_ih = SheetsWatchlistMembershipWriter(_config(), hdr_session).ensure_membership(req, grant=_grant())
    assert res_ih.status is MembershipWriteStatus.REFUSED
    assert res_ih.reason == "changed_headers"
    assert all(r["method"] == "GET" for r in hdr_session.requests)


def test_ac2_formula_backed_layout_writes_only_position_and_isin_and_preserves_formulas():
    wl_row_2 = _formula_wl_row(
        2, name="Alt AG", isin="DE0000000090", price=Decimal("50.5"),
        symbol="ALT.DE", venue="GER", currency="EUR",
    )
    wl_row_3 = _formula_wl_row(3)  # Unused prefilled formula slot.
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), wl_row_2, wl_row_3],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1, geprueft=46000)],
        }
    })
    original_formulas = {
        col: session.workbooks[SHEET_ID]["Watchlist"][2][col]["userEnteredValue"]["formulaValue"]
        for col in (1, 2, 3, 6, 7, 8)
    }

    writer = SheetsWatchlistMembershipWriter(_config(), session)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())
    res = writer.ensure_membership(req, grant=_grant())

    assert res.status is MembershipWriteStatus.WRITTEN
    assert res.resolution_action is ResolutionAction.ADD_WATCHLIST_EXISTING_INSTRUMENT
    assert res.identity_status is IdentityStatus.VERIFIED
    assert res.verified_instrument_id == ISIN_1
    assert res.written_ranges == ("'Watchlist'!A3:A3", "'Watchlist'!K3:K3")
    assert res.retryable is False

    posts = [r for r in session.requests if r["method"] == "POST"]
    assert len(posts) == 1
    body = posts[0]["json"]
    assert body["valueInputOption"] == "RAW"
    assert [entry["range"] for entry in body["data"]] == ["'Watchlist'!A3:A3", "'Watchlist'!K3:K3"]
    assert posts[0]["allow_redirects"] is False
    assert posts[0]["verify"] is True
    assert SHEET_ID in posts[0]["url"]

    # Every prefilled formula in row 3 remained byte-for-byte identical.
    after_row_3 = session.workbooks[SHEET_ID]["Watchlist"][2]
    for col, formula in original_formulas.items():
        assert after_row_3[col]["userEnteredValue"] == {"formulaValue": formula}
    assert after_row_3[0]["userEnteredValue"] == {"stringValue": "Synthetik AG"}
    assert after_row_3[10]["userEnteredValue"] == {"stringValue": ISIN_1}


def test_ac2_incompatible_and_full_formula_ranges_refuse():
    # Missing prefilled formulas on row 3 when row 2 is formula-backed -> range full.
    full_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [
                _wl_header_row(),
                _formula_wl_row(2, name="Alt AG", isin="DE0000000090", symbol="ALT.DE", venue="GER", currency="EUR"),
                [cell_empty()] * len(WL_HEADERS),
            ],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1)],
        }
    })
    writer = SheetsWatchlistMembershipWriter(_config(), full_session)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())
    res_full = writer.ensure_membership(req, grant=_grant())
    assert res_full.status is MembershipWriteStatus.REFUSED
    assert res_full.reason == "watchlist_range_full"
    assert all(r["method"] == "GET" for r in full_session.requests)

    # Only one mapping column has a formula -> incompatible layout.
    partial_formula_row = [cell_empty()] * len(WL_HEADERS)
    partial_formula_row[6] = cell_formula('=IF(K2="","",VLOOKUP(K2,Instrumente!A:L,9,FALSE))', "")
    incomp_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), partial_formula_row],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1)],
        }
    })
    res_incomp = SheetsWatchlistMembershipWriter(_config(), incomp_session).ensure_membership(req, grant=_grant())
    assert res_incomp.status is MembershipWriteStatus.REFUSED
    assert res_incomp.reason == "incompatible_layout"
    assert all(r["method"] == "GET" for r in incomp_session.requests)

    # Formula in Position input column -> incompatible layout.
    formula_pos_row = _formula_wl_row(2)
    formula_pos_row[0] = cell_formula('="Auto"', "Auto")
    pos_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), formula_pos_row],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1)],
        }
    })
    res_pos = SheetsWatchlistMembershipWriter(_config(), pos_session).ensure_membership(req, grant=_grant())
    assert res_pos.status is MembershipWriteStatus.REFUSED
    assert res_pos.reason == "incompatible_layout"

    # Formula in unused slot returning an error -> slot rejected -> range full.
    err_row = _formula_wl_row(2)
    err_row[6] = cell_formula('=VLOOKUP(K2,Missing!A:B,2,FALSE)', {"type": "REF"})
    err_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), err_row],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1)],
        }
    })
    res_err = SheetsWatchlistMembershipWriter(_config(), err_session).ensure_membership(req, grant=_grant())
    assert res_err.status is MembershipWriteStatus.REFUSED
    assert res_err.reason == "watchlist_range_full"


def test_ac2_name_only_and_blank_symbol_rows_never_prove_membership():
    # Name-only row with blank ISIN and blank computed symbol.
    name_only_row = _formula_wl_row(2, name="Synthetik AG", isin="", symbol="", venue="", currency="")
    unused_row = _formula_wl_row(3)
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), name_only_row, unused_row],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1, geprueft="")],
        }
    })
    writer = SheetsWatchlistMembershipWriter(_config(), session)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())
    res = writer.ensure_membership(req, grant=_grant())
    # Must NOT treat row 2 as membership; writes to unused row 3 instead.
    assert res.status is MembershipWriteStatus.WRITTEN
    assert res.written_ranges == ("'Watchlist'!A3:A3", "'Watchlist'!K3:K3")

    # On repeat read, row 3 matches by ISIN (even with blank computed symbol), NOT verified.
    res_repeat = writer.ensure_membership(req, grant=_grant())
    assert res_repeat.status is MembershipWriteStatus.ALREADY_PRESENT
    assert res_repeat.identity_status is IdentityStatus.PROVISIONAL
    assert res_repeat.verified_instrument_id is None


def test_ac2_isinless_candidate_persists_tuple_association_privately(tmp_path):
    store_dir = _private_dir(tmp_path)
    assoc_store = SqliteTupleAssociationStore(store_dir)
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _input_wl_row(2)],
            "Instrumente": [_inst_headers()],
        }
    })
    writer = SheetsWatchlistMembershipWriter(_config(), session, association_store=assoc_store)
    cand = _candidate(name="Neu Ohne ISIN AG", symbol="NOI.DE", venue="GER", currency="EUR", isin=None)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=cand)

    # Without an association store, ISIN-less proposal is refused after fresh read (no writes).
    no_store_writer = SheetsWatchlistMembershipWriter(_config(), session)
    assert no_store_writer.ensure_membership(req, grant=_grant()).reason == "association_store_required"
    assert all(r["method"] == "GET" for r in session.requests)

    # With private SQLite store, writes exact input cells, preserves price formula, stores tuple link.
    res = writer.ensure_membership(req, grant=_grant())
    assert res.status is MembershipWriteStatus.WRITTEN
    assert res.resolution_action is ResolutionAction.ADD_WATCHLIST_CANDIDATE
    assert res.identity_status is IdentityStatus.PROVISIONAL
    assert res.verified_instrument_id is None
    assert res.provisional_match.symbol == "NOI.DE"
    assert session.workbooks[SHEET_ID]["Watchlist"][1][1]["userEnteredValue"] == {
        "formulaValue": '=IF(G2="","",GOOGLEFINANCE(G2))'
    }
    assert "'Watchlist'!B2" not in " ".join(res.written_ranges)

    db_file = store_dir / TUPLE_ASSOC_FILENAME
    assert stat.S_IMODE(db_file.stat().st_mode) == 0o600
    link = assoc_store.get_by_tuple("noi.de", "ger", "eur")
    assert link is not None
    assert link.intent_id == INTENT_1
    assert link.report_id == REPORT_1
    assert link.state is TupleAssociationState.CONFIRMED

    # Formula-backed mapping layout rejects ISIN-less candidates without writing.
    formula_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [_inst_headers()],
        }
    })
    res_formula = SheetsWatchlistMembershipWriter(
        _config(), formula_session, association_store=InMemoryTupleAssociationStore()
    ).ensure_membership(req, grant=_grant())
    assert res_formula.status is MembershipWriteStatus.REFUSED
    assert res_formula.reason == "formula_layout_requires_isin"
    assert all(r["method"] == "GET" for r in formula_session.requests)


def test_ac3_new_instrument_and_watchlist_written_in_one_batch_with_blank_geprueft_and_literal_eq():
    evil_name = "=CMD|'/C calc'!A0"
    evil_cat = "=SUM(1,2)"
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [_inst_headers()],
        }
    })
    cand = _candidate(
        name=evil_name,
        symbol="SYN.DE",
        venue="GER",
        currency="EUR",
        isin=ISIN_1,
        category=evil_cat,
    )
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=cand)

    # Without config + grant permission, refuses before mutation.
    denied_cfg = SheetsWatchlistMembershipWriter(_config(allow_new_instruments=False), session)
    assert denied_cfg.ensure_membership(req, grant=_grant(allow_new_instrument=True)).reason == (
        "instrument_write_not_permitted"
    )
    allowed_cfg = SheetsWatchlistMembershipWriter(_config(allow_new_instruments=True), session)
    assert allowed_cfg.ensure_membership(req, grant=_grant(allow_new_instrument=False)).reason == (
        "instrument_write_not_permitted"
    )
    assert all(r["method"] == "GET" for r in session.requests)

    # With both config and grant permission, writes both tabs in one RAW batch.
    session.requests.clear()
    res = allowed_cfg.ensure_membership(req, grant=_grant(allow_new_instrument=True))
    assert res.status is MembershipWriteStatus.WRITTEN
    assert res.resolution_action is ResolutionAction.PROPOSE_INSTRUMENT_AND_WATCHLIST
    assert res.identity_status is IdentityStatus.PROVISIONAL
    assert res.verified_instrument_id is None

    posts = [r for r in session.requests if r["method"] == "POST"]
    assert len(posts) == 1
    body = posts[0]["json"]
    assert body["valueInputOption"] == "RAW"
    ranges = [entry["range"] for entry in body["data"]]
    # geprueft (L), basiswert_isin (F) and google_symbol (H) are strictly excluded.
    assert not any("L2" in rng or "F2" in rng or "H2" in rng for rng in ranges)
    assert "'Watchlist'!A2:A2" in ranges and "'Watchlist'!K2:K2" in ranges

    inst_after = session.workbooks[SHEET_ID]["Instrumente"][1]
    assert inst_after[1]["userEnteredValue"] == {"stringValue": evil_name}
    assert inst_after[1]["effectiveValue"] == {"stringValue": evil_name}
    assert inst_after[6]["userEnteredValue"] == {"stringValue": evil_cat}
    # geprueft (col 11) was never written and stays completely blank.
    assert len(inst_after) <= 11 or inst_after[11] == {}

    wl_after = session.workbooks[SHEET_ID]["Watchlist"][1]
    assert wl_after[0]["userEnteredValue"] == {"stringValue": evil_name}
    assert wl_after[10]["userEnteredValue"] == {"stringValue": ISIN_1}
    assert wl_after[6]["userEnteredValue"]["formulaValue"].startswith("=IF(")


def test_ac3_partial_existing_rows_are_never_repaired():
    # Partial Instrumente row missing name (dropped by parse_tables) matching candidate ISIN.
    partial_inst = _inst_row(isin=ISIN_1, name="", yahoo_symbol="SYN.DE")
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [_inst_headers(), partial_inst],
        }
    })
    writer = SheetsWatchlistMembershipWriter(_config(allow_new_instruments=True), session)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())
    res = writer.ensure_membership(req, grant=_grant(allow_new_instrument=True))
    assert res.status is MembershipWriteStatus.CONFLICT
    assert res.reason == "partial_existing_instrument"
    assert all(r["method"] == "GET" for r in session.requests)

    # Partial Watchlist row carrying ISIN without Position.
    partial_wl_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2, name="", isin=ISIN_1), _formula_wl_row(3)],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1)],
        }
    })
    res_wl = SheetsWatchlistMembershipWriter(_config(), partial_wl_session).ensure_membership(
        req, grant=_grant()
    )
    assert res_wl.status is MembershipWriteStatus.CONFLICT
    assert res_wl.reason == "partial_existing_watchlist_row"
    assert all(r["method"] == "GET" for r in partial_wl_session.requests)


def test_ac4_equivalent_row_appearing_since_planning_skips_write():
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [
                _wl_header_row(),
                _formula_wl_row(2, name="Synthetik AG", isin=ISIN_1, symbol="SYN.DE", venue="GER", currency="EUR"),
                _formula_wl_row(3),
            ],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1, geprueft=46000)],
        }
    })
    writer = SheetsWatchlistMembershipWriter(_config(), session)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())
    res = writer.ensure_membership(req, grant=_grant())
    assert res.status is MembershipWriteStatus.ALREADY_PRESENT
    assert res.verified_instrument_id == ISIN_1
    assert res.written_ranges == ()
    assert all(r["method"] == "GET" for r in session.requests)


def test_ac4_divergent_data_formula_tamper_formula_bug_and_response_loss():
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())

    # 1. Divergent listing in Instrumente -> CONFLICT, no write.
    div_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1, yahoo_venue="FRA")],
        }
    })
    res_div = SheetsWatchlistMembershipWriter(_config(), div_session).ensure_membership(req, grant=_grant())
    assert res_div.status is MembershipWriteStatus.CONFLICT
    assert res_div.reason == "listing_venue_conflict"
    assert all(r["method"] == "GET" for r in div_session.requests)

    # 2. Server converts leading '=' string into a formula -> UNKNOWN, no retry.
    eq_cand = _candidate(name="=1+1")
    eq_req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=eq_cand)
    bug_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [_inst_headers()],
        }
    })
    bug_session.evaluate_formula_bug = True
    res_bug = SheetsWatchlistMembershipWriter(
        _config(allow_new_instruments=True), bug_session
    ).ensure_membership(eq_req, grant=_grant(allow_new_instrument=True))
    assert res_bug.status is MembershipWriteStatus.UNKNOWN
    assert res_bug.reason == "verification_mismatch"
    assert res_bug.retryable is False
    assert sum(1 for r in bug_session.requests if r["method"] == "POST") == 1

    # 3. Formula altered during write -> UNKNOWN, no retry.
    tamper_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1)],
        }
    })
    tamper_session.tamper_formula_on_post = ("Watchlist", 2, 6, "=EVIL()")
    res_tamper = SheetsWatchlistMembershipWriter(_config(), tamper_session).ensure_membership(req, grant=_grant())
    assert res_tamper.status is MembershipWriteStatus.UNKNOWN
    assert res_tamper.reason == "formula_not_preserved"
    assert sum(1 for r in tamper_session.requests if r["method"] == "POST") == 1

    # 4. Response loss after commit on ISIN-less write marks link UNKNOWN and blocks blind retry.
    assoc = InMemoryTupleAssociationStore()
    loss_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _input_wl_row(2)],
            "Instrumente": [_inst_headers()],
        }
    })
    loss_session.drop_post_response = True
    isinless_cand = _candidate(name="Lost Reply AG", symbol="LST.DE", venue="GER", currency="EUR", isin=None)
    isinless_req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=isinless_cand)
    loss_writer = SheetsWatchlistMembershipWriter(_config(), loss_session, association_store=assoc)
    res_loss = loss_writer.ensure_membership(isinless_req, grant=_grant())
    assert res_loss.status is MembershipWriteStatus.UNKNOWN
    assert res_loss.reason == "write_outcome_unknown"
    assert res_loss.retryable is False
    assert assoc.get_by_tuple("LST.DE", "GER", "EUR").state is TupleAssociationState.UNKNOWN

    # Second call with same intent while row is absent does NOT write again.
    loss_session.drop_post_response = False
    loss_session.workbooks[SHEET_ID]["Watchlist"][1] = _input_wl_row(2)
    res_no_retry = loss_writer.ensure_membership(isinless_req, grant=_grant())
    assert res_no_retry.status is MembershipWriteStatus.UNKNOWN
    assert res_no_retry.reason == "uncertain_previous_write"
    assert sum(1 for r in loss_session.requests if r["method"] == "POST") == 1

    # Different intent for the same uncertain tuple sees CONFLICT without writing.
    other_req = MembershipWriteRequest(intent_id=INTENT_2, report_id=REPORT_2, candidate=isinless_cand)
    res_other = loss_writer.ensure_membership(other_req, grant=_grant(intent_id=INTENT_2, report_id=REPORT_2))
    assert res_other.status is MembershipWriteStatus.CONFLICT
    assert res_other.reason == "tuple_intent_conflict"
    assert sum(1 for r in loss_session.requests if r["method"] == "POST") == 1

    # Once the committed row appears on fresh read, same intent reconciles to CONFIRMED without writing.
    loss_session.workbooks[SHEET_ID]["Watchlist"][1] = _input_wl_row(
        2, name="Lost Reply AG", symbol="LST.DE", venue="GER", currency="EUR"
    )
    res_reconciled = loss_writer.ensure_membership(isinless_req, grant=_grant())
    assert res_reconciled.status is MembershipWriteStatus.ALREADY_PRESENT
    assert assoc.get_by_tuple("LST.DE", "GER", "EUR").state is TupleAssociationState.CONFIRMED
    assert sum(1 for r in loss_session.requests if r["method"] == "POST") == 1

    # 5. Mismatched updatedRange in POST response -> UNKNOWN.
    range_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1)],
        }
    })
    range_session.corrupt_updated_range = "'Watchlist'!Z99:Z99"
    res_range = SheetsWatchlistMembershipWriter(_config(), range_session).ensure_membership(req, grant=_grant())
    assert res_range.status is MembershipWriteStatus.UNKNOWN
    assert res_range.reason == "write_response_mismatch"


def test_post_rejected_clears_prepared_association_and_readback_failure_is_unknown():
    assoc = InMemoryTupleAssociationStore()
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _input_wl_row(2)],
            "Instrumente": [_inst_headers()],
        }
    })
    session.post_hook = lambda _n: _FakeHttpResponse(403, {"error": "synthetic-secret"})
    cand = _candidate(name="Denied AG", symbol="DEN.DE", venue="GER", currency="EUR", isin=None)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=cand)
    res = SheetsWatchlistMembershipWriter(_config(), session, association_store=assoc).ensure_membership(
        req, grant=_grant()
    )
    assert res.status is MembershipWriteStatus.REFUSED
    assert res.reason == "sheet_permission_denied"
    assert "synthetic-secret" not in res.message
    assert assoc.get_by_tuple("DEN.DE", "GER", "EUR") is None

    # Read-back GET failure after POST returns UNKNOWN without retrying POST.
    rb_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1)],
        }
    })
    rb_session.get_hook = lambda count: Timeout("lost readback") if count > 1 else None
    rb_req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())
    res_rb = SheetsWatchlistMembershipWriter(_config(), rb_session).ensure_membership(rb_req, grant=_grant())
    assert res_rb.status is MembershipWriteStatus.UNKNOWN
    assert res_rb.reason == "readback_failed"
    assert sum(1 for r in rb_session.requests if r["method"] == "POST") == 1


def test_sqlite_tuple_store_enforces_permissions_and_protocol_conformance(tmp_path):
    store_dir = _private_dir(tmp_path)
    store = SqliteTupleAssociationStore(store_dir)
    store.record_prepared("SYN.DE", "GER", "EUR", intent_id=INTENT_1, report_id=REPORT_1, updated_at=NOW)
    with pytest.raises(TupleAssociationError) as dup:
        store.record_prepared("SYN.DE", "GER", "EUR", intent_id=INTENT_2, report_id=REPORT_2, updated_at=NOW)
    assert dup.value.code == "conflict"

    # Relative path and world-readable dir fail closed.
    with pytest.raises(TupleAssociationError):
        SqliteTupleAssociationStore("relative/path")
    wide_dir = tmp_path / "wide"
    wide_dir.mkdir(mode=0o755)
    os.chmod(wide_dir, 0o755)
    with pytest.raises(TupleAssociationError) as perm:
        SqliteTupleAssociationStore(wide_dir).get_by_tuple("SYN.DE", "GER", "EUR")
    assert perm.value.code == "permissions"

    # Symlink path fails closed.
    link = tmp_path / "symlink_dir"
    link.symlink_to(store_dir)
    with pytest.raises(TupleAssociationError) as sym:
        SqliteTupleAssociationStore(link).get_by_tuple("SYN.DE", "GER", "EUR")
    assert sym.value.code == "permissions"

    # Narrow membership interface is satisfied by both real adapter and offline fake.
    fake_writer = FakeWatchlistMembershipWriter(spreadsheet_id=SHEET_ID)
    assert isinstance(fake_writer, WatchlistMembershipWriter)
    assert isinstance(SheetsWatchlistMembershipWriter(_config(enabled=False), None), WatchlistMembershipWriter)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())
    assert fake_writer.ensure_membership(req, grant=None).reason == "missing_grant"
    assert fake_writer.ensure_membership(req, grant=_grant()).status is MembershipWriteStatus.WRITTEN
    assert fake_writer.ensure_membership(req, grant=_grant()).status is MembershipWriteStatus.ALREADY_PRESENT


def test_no_credential_material_in_logs_and_transport_error_is_neutral(caplog):
    session = FakeSheetsSession({SHEET_ID: {"Watchlist": [_wl_header_row()], "Instrumente": [_inst_headers()]}})
    session.get_hook = lambda _n: ConnectionError("https://example.invalid?access_token=synthetic-token-xyz")
    writer = SheetsWatchlistMembershipWriter(_config(), session)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())
    with caplog.at_level("DEBUG"):
        res = writer.ensure_membership(req, grant=_grant())
    assert res.status is MembershipWriteStatus.REFUSED
    assert res.reason == "sheet_transport_error"
    assert "synthetic-token-xyz" not in repr(res) + res.message + caplog.text


def test_empty_instrument_range_refuses_without_touching_watchlist():
    inst_full = [_inst_headers()] + [_inst_row(isin=f"DE{i:09d}0", yahoo_symbol=f"S{i}.DE") for i in range(1, 2000)]
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": inst_full,
        }
    })
    writer = SheetsWatchlistMembershipWriter(_config(allow_new_instruments=True), session)
    req = MembershipWriteRequest(
        intent_id=INTENT_1,
        report_id=REPORT_1,
        candidate=_candidate(isin=ISIN_2, symbol="NEW.DE"),
    )
    res = writer.ensure_membership(req, grant=_grant(allow_new_instrument=True))
    assert res.status is MembershipWriteStatus.REFUSED
    assert res.reason == "instrument_range_full"
    assert all(r["method"] == "GET" for r in session.requests)
    assert session.workbooks[SHEET_ID]["Watchlist"][1][0] == {}
    assert watchlist_writer.TUPLE_ASSOC_SCHEMA_VERSION == 1


def test_reordered_instrument_headers_exclude_geprueft_and_readback_divergence_is_conflict():
    # Place geprueft first (column A) to verify header-based masking never touches it.
    reordered_cols = ("geprueft", *(col for col in INSTRUMENT_COLUMNS if col != "geprueft"))
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [[cell_value(col) for col in reordered_cols]],
        }
    })
    writer = SheetsWatchlistMembershipWriter(_config(allow_new_instruments=True), session)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=_candidate())
    res = writer.ensure_membership(req, grant=_grant(allow_new_instrument=True))
    assert res.status is MembershipWriteStatus.WRITTEN
    post_ranges = [
        entry["range"]
        for req_log in session.requests
        if req_log["method"] == "POST"
        for entry in req_log["json"]["data"]
    ]
    assert not any(rng.startswith("'Instrumente'!A2") for rng in post_ranges)
    assert session.workbooks[SHEET_ID]["Instrumente"][1][0] == {}

    # Concurrent edit overwriting Position before read-back reports CONFLICT.
    div_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _formula_wl_row(2)],
            "Instrumente": [_inst_headers(), _inst_row(isin=ISIN_1)],
        }
    })

    def overwrite_before_readback(get_count):
        if get_count == 3:
            div_session.workbooks[SHEET_ID]["Watchlist"][1][0] = cell_value("Anderes Papier")
        return None

    div_session.get_hook = overwrite_before_readback
    res_div = SheetsWatchlistMembershipWriter(_config(), div_session).ensure_membership(
        req, grant=_grant()
    )
    assert res_div.status is MembershipWriteStatus.CONFLICT
    assert res_div.reason == "concurrent_divergence"


def test_http_5xx_is_unknown_and_delete_prepared_keeps_unknown_and_confirmed(tmp_path):
    store = SqliteTupleAssociationStore(_private_dir(tmp_path))
    session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [_wl_header_row(), _input_wl_row(2)],
            "Instrumente": [_inst_headers()],
        }
    })
    session.post_hook = lambda _n: _FakeHttpResponse(503, {})
    cand = _candidate(name="Temp Fail AG", symbol="TMP.DE", venue="GER", currency="EUR", isin=None)
    req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=cand)
    res = SheetsWatchlistMembershipWriter(_config(), session, association_store=store).ensure_membership(
        req, grant=_grant()
    )
    assert res.status is MembershipWriteStatus.UNKNOWN
    assert res.reason == "write_outcome_unknown"
    assert res.retryable is False
    store.delete_prepared(INTENT_1)
    assert store.get_by_tuple("TMP.DE", "GER", "EUR").state is TupleAssociationState.UNKNOWN
    store.mark_confirmed(INTENT_1, updated_at=NOW)
    store.delete_prepared(INTENT_1)
    assert store.get_by_tuple("TMP.DE", "GER", "EUR").state is TupleAssociationState.CONFIRMED


def test_non_ascii_writer_sheet_id_raises_configuration_error(tmp_path):
    env = {
        "REPORTS_ENABLED": "1",
        "REPORTS_WRITER_ENABLED": "1",
        "WATCHLIST_WRITER_ENABLED": "1",
        "PORTFOLIO_SHEET_ID": SHEET_ID,
        "WATCHLIST_WRITER_SHEET_ID": "ü" * 10,
        "PORTFOLIO_WATCHLIST_RANGE": WL_RANGE,
        "WATCHLIST_WRITER_CREDENTIALS_FILE": str(tmp_path / "writer.json"),
    }
    with pytest.raises(ConfigurationError):
        load_watchlist_writer_config(env)


def test_review_hardlink_fallback_row_whitespace_isin_and_uninit_view(tmp_path):
    import sqlite3

    # 1. Hardlinked reader/writer credential files must be refused by config and session builder.
    reader_key = tmp_path / "reader.json"
    writer_link = tmp_path / "writer_hardlink.json"
    reader_key.write_text(json.dumps({"type": "service_account"}), encoding="utf-8")
    os.link(reader_key, writer_link)
    hardlink_env = {
        "REPORTS_ENABLED": "1",
        "REPORTS_WRITER_ENABLED": "1",
        "WATCHLIST_WRITER_ENABLED": "1",
        "PORTFOLIO_SHEET_ID": SHEET_ID,
        "WATCHLIST_WRITER_SHEET_ID": SHEET_ID,
        "PORTFOLIO_WATCHLIST_RANGE": WL_RANGE,
        "PORTFOLIO_SHEETS_CREDENTIALS_FILE": str(reader_key),
        "WATCHLIST_WRITER_CREDENTIALS_FILE": str(writer_link),
    }
    with pytest.raises(ConfigurationError):
        load_watchlist_writer_config(hardlink_env)
    with pytest.raises(SheetsWriterCredentialError):
        build_writer_session(
            str(writer_link), enabled=True, readonly_credentials_file=str(reader_key)
        )

    # 2. FALLBACK Watchlist row carrying a matching symbol (missing venue) must CONFLICT, never duplicate.
    fb_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [
                _wl_header_row(),
                _input_wl_row(2, name="Alt Eintrag", symbol="NOI.DE", venue="", currency="EUR"),
                _input_wl_row(3),
            ],
            "Instrumente": [_inst_headers()],
        }
    })
    assoc = InMemoryTupleAssociationStore()
    fb_cand = _candidate(name="Neu Ohne ISIN AG", symbol="NOI.DE", venue="GER", currency="EUR", isin=None)
    fb_req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=fb_cand)
    res_fb = SheetsWatchlistMembershipWriter(_config(), fb_session, association_store=assoc).ensure_membership(
        fb_req, grant=_grant()
    )
    assert res_fb.status is MembershipWriteStatus.CONFLICT
    assert res_fb.reason == "partial_existing_watchlist_row"
    assert all(r["method"] == "GET" for r in fb_session.requests)

    # 3. Whitespace-only candidate ISIN reconciles an UNKNOWN tuple association once row appears.
    ws_assoc = InMemoryTupleAssociationStore()
    ws_assoc.record_prepared(
        "WSI.DE", "GER", "EUR", intent_id=INTENT_1, report_id=REPORT_1, updated_at=NOW
    )
    ws_assoc.mark_unknown(INTENT_1, updated_at=NOW)
    ws_session = FakeSheetsSession({
        SHEET_ID: {
            "Watchlist": [
                _wl_header_row(),
                _input_wl_row(2, name="Blank ISIN AG", symbol="WSI.DE", venue="GER", currency="EUR"),
            ],
            "Instrumente": [_inst_headers()],
        }
    })
    ws_cand = _candidate(name="Blank ISIN AG", symbol="WSI.DE", venue="GER", currency="EUR", isin="   ")
    ws_req = MembershipWriteRequest(intent_id=INTENT_1, report_id=REPORT_1, candidate=ws_cand)
    res_ws = SheetsWatchlistMembershipWriter(_config(), ws_session, association_store=ws_assoc).ensure_membership(
        ws_req, grant=_grant()
    )
    assert res_ws.status is MembershipWriteStatus.ALREADY_PRESENT
    assert ws_assoc.get_by_tuple("WSI.DE", "GER", "EUR").state is TupleAssociationState.CONFIRMED

    # 4. Uninitialized SQLite file with a foreign view (app_id=0, version=0) is rejected unchanged.
    foreign_dir = _private_dir(tmp_path)
    foreign_db = foreign_dir / TUPLE_ASSOC_FILENAME
    conn = sqlite3.connect(foreign_db)
    conn.execute("CREATE VIEW foreign_view AS SELECT 1 AS ok")
    conn.commit()
    conn.close()
    os.chmod(foreign_db, 0o600)
    with pytest.raises(TupleAssociationError) as incompat:
        SqliteTupleAssociationStore(foreign_dir).record_prepared(
            "SYN.DE", "GER", "EUR", intent_id=INTENT_1, report_id=REPORT_1, updated_at=NOW
        )
    assert incompat.value.code == "incompatible"
    conn = sqlite3.connect(foreign_db)
    assert conn.execute("PRAGMA application_id").fetchone()[0] == 0
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 0
    conn.close()
