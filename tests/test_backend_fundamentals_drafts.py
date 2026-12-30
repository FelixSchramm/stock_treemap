"""Tests for generating private fundamentals mapping drafts from the master store."""

import json
import stat
import tomllib
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal

import pandas as pd
import pytest

from portfolio_dashboard.backend import store
from portfolio_dashboard.backend.__main__ import main
from portfolio_dashboard.backend.analysis_store import company_key, save_dataset
from portfolio_dashboard.backend.fundamentals_drafts import (
    build_fundamentals_drafts,
    load_fundamentals_file_setting,
    write_fundamentals_drafts,
)
from portfolio_dashboard.config import ConfigurationError
from portfolio_dashboard.fundamentals_config import (
    FundamentalsConfigError,
    FundamentalSubjects,
    parse_fundamental_subjects,
)
from portfolio_dashboard.instruments import EquityForm, VerifiedListing
from portfolio_dashboard.models import (
    Instrument,
    InstrumentType,
    PortfolioSnapshot,
    Position,
    ProviderMapping,
    QuoteUnit,
    SnapshotStatus,
)
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.returns import portfolio_returns
from portfolio_dashboard.valuations import value_portfolio

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
DAY = date(2026, 12, 30)


def _listing(
    isin: str,
    venue: str,
    currency: str,
    symbol: str | None = None,
    *,
    kind: InstrumentType = InstrumentType.STOCK,
    equity_form: EquityForm | None = EquityForm.SHARE,
    share_class: str | None = None,
    product_id: str | None = None,
) -> VerifiedListing:
    """Create a synthetic verified listing."""
    mapping = ProviderMapping("yfinance", symbol) if symbol is not None else None
    instrument = Instrument(
        kind,
        instrument_id=isin,
        trading_venue=venue,
        quote_unit=QuoteUnit(currency, Decimal(1)),
        provider_mapping=mapping,
    )
    return VerifiedListing(
        instrument,
        equity_form=equity_form if kind is InstrumentType.STOCK else None,
        isin=isin,
        share_class=share_class,
        product_id=product_id,
    )


def _position(name: str, quantity: str, listing: VerifiedListing | Instrument, row: int) -> Position:
    """Create a synthetic Depot position referencing a verified listing or raw instrument."""
    instrument = listing.instrument if isinstance(listing, VerifiedListing) else listing
    return Position(name, Decimal(quantity), instrument, None, row, NOW)


def _write_mapping(path, entries: list[dict[str, object]]) -> None:
    """Write a minimal TOML fundamentals mapping file."""
    blocks = []
    for item in entries:
        lines = ["[[fundamental]]"]
        for key, value in item.items():
            encoded = value.isoformat() if isinstance(value, datetime) else json.dumps(value)
            lines.append(f"{key} = {encoded}")
        blocks.append("\n".join(lines))
    path.write_text("\n\n".join(blocks) + "\n", encoding="utf-8")


def _seed_store(db_path, positions, listings, datasets=()):
    """Seed a synthetic master SQLite database with depot bundle, listings and datasets."""
    snapshot = PortfolioSnapshot(NOW, SnapshotStatus.COMPLETE, tuple(positions))
    portfolio = value_portfolio(snapshot, tuple(listings))
    bundle = DashboardBundle(True, snapshot, portfolio, portfolio_returns(portfolio), {}, {}, NOW)
    with closing(store.open_store(db_path)) as db:
        with db:
            store.upsert_result(db, store.Result("depot", "", "bundle", DAY, bundle))
            store.upsert_result(db, store.Result("depot", "", "listings", DAY, tuple(listings)))
            for symbol, name, value in datasets:
                save_dataset(db, company_key(symbol), name, value, DAY, NOW)


def _fill_todos(draft_text: str) -> str:
    """Replace all ``# TODO:`` placeholder lines with valid synthetic owner inputs."""
    replacements = {
        "# TODO: issuer_id = ": 'issuer_id = "synthetic-issuer"',
        "# TODO: consolidation_scope = ": 'consolidation_scope = "synthetic-group"',
        "# TODO: issuer_kind = ": 'issuer_kind = "nonfinancial"',
        "# TODO: evidence_reference = ": 'evidence_reference = "synthetic-proof"',
        "# TODO: verified_at = ": "verified_at = 2026-12-30T12:00:00Z",
        "# TODO: fiscal_year_end = ": 'fiscal_year_end = "12-31"',
        "# TODO: reporting_currency = ": 'reporting_currency = "USD"',
        "# TODO: symbol = ": 'symbol = "SYN.NOSYM"',
    }
    lines = []
    for line in draft_text.splitlines():
        for prefix, replacement in replacements.items():
            if line.startswith(prefix):
                line = replacement
                break
        lines.append(line)
    return "\n".join(lines) + "\n"


def _mapped_entry(isin: str, venue: str, symbol: str, currency: str) -> dict[str, object]:
    """Return a valid synthetic entry for an already-mapped share."""
    return {
        "isin": isin,
        "venue": venue,
        "symbol": symbol,
        "trading_currency": currency,
        "equity_form": "share",
        "issuer_id": "mapped-issuer",
        "share_class_id": isin,
        "consolidation_scope": "mapped-group",
        "issuer_kind": "nonfinancial",
        "evidence_reference": "mapped-proof",
        "verified_at": NOW,
        "reporting_currency": currency,
        "fiscal_year_end": "12-31",
    }


def test_ac1_ac2_ac5_ac6_generates_valid_drafts_and_restricts_output(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "master.sqlite"
    out_path = tmp_path / "drafts.toml"
    us_share = _listing("XX0000000001", "NMS", "USD", "SYN")
    de_share = _listing("XX0000000002", "GER", "EUR", "SYN.DE")
    income_us = pd.DataFrame(
        [[100.0, 90.0]],
        index=["Total Revenue"],
        columns=pd.to_datetime(["2026-07-31", "2025-07-31"]),
    )
    income_de = pd.DataFrame(
        [[200.0]],
        index=["Total Revenue"],
        columns=["2026-12-31"],
    )
    _seed_store(
        db_path,
        [
            _position("Synthetic US Corp", "10", us_share, 1),
            _position("Synthetic DE AG", "5", de_share, 2),
        ],
        [us_share, de_share],
        datasets=[
            ("SYN", "info", {"financialCurrency": "USD"}),
            ("SYN", "income", income_us),
            ("SYN.DE", "info", {"financialCurrency": "EUR"}),
            ("SYN.DE", "income", income_de),
        ],
    )
    monkeypatch.setenv("DEPOT_DB_PATH", str(db_path))
    monkeypatch.delenv("PORTFOLIO_FUNDAMENTALS_FILE", raising=False)

    code = main(["fundamentals-drafts", "--out", str(out_path)])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    # AC6: stdout contains only the draft count, never share names, symbols or ISINs.
    assert captured.out.strip() == "2 Entwürfe erstellt."
    for secret in ("Synthetic", "SYN", "XX0000000001", "XX0000000002"):
        assert secret not in captured.out

    # AC5: file mode is strictly 0600.
    assert stat.S_IMODE(out_path.stat().st_mode) == 0o600

    # AC1: fields extracted from stored data, no source_symbol written.
    text = out_path.read_text(encoding="utf-8")
    assert "source_symbol" not in text
    parsed = tomllib.loads(text)["fundamental"]
    assert len(parsed) == 2
    assert parsed[0] == {
        "isin": "XX0000000001",
        "venue": "NMS",
        "symbol": "SYN",
        "trading_currency": "USD",
        "equity_form": "share",
        "share_class_id": "XX0000000001",
        "reporting_currency": "USD",
        "fiscal_year_end": "07-31",
    }
    assert parsed[1] == {
        "isin": "XX0000000002",
        "venue": "GER",
        "symbol": "SYN.DE",
        "trading_currency": "EUR",
        "equity_form": "share",
        "share_class_id": "XX0000000002",
        "reporting_currency": "EUR",
        "fiscal_year_end": "12-31",
    }

    # AC2: unedited draft is rejected; filled draft is accepted.
    with pytest.raises(FundamentalsConfigError):
        parse_fundamental_subjects(parsed)
    filled = tomllib.loads(_fill_todos(text))["fundamental"]
    subjects = parse_fundamental_subjects(filled)
    assert len(subjects) == 2


def test_ac3_skips_mapped_sold_adr_etf_derivative_and_unverified(tmp_path):
    db_path = tmp_path / "master.sqlite"
    mapping_path = tmp_path / "fundamentals.toml"
    out_path = tmp_path / "drafts.toml"

    mapped = _listing("XX0000000010", "GER", "EUR", "MAP.DE")
    sold = _listing("XX0000000011", "GER", "EUR", "SLD.DE")
    adr = _listing("XX0000000012", "NYQ", "USD", "ADR", equity_form=EquityForm.ADR)
    etf = _listing(
        "XX0000000013", "GER", "EUR", "ETF.DE",
        kind=InstrumentType.ETF, share_class="Acc",
    )
    derivative = _listing(
        "XX0000000014", "GER", "EUR", None,
        kind=InstrumentType.DERIVATIVE, product_id="DER-1",
    )
    unverified = Instrument(
        InstrumentType.STOCK,
        instrument_id="XX0000000015",
        trading_venue="GER",
        quote_unit=QuoteUnit("EUR", Decimal(1)),
    )
    open_share = _listing("XX0000000016", "GER", "EUR", "OPEN.DE")
    _write_mapping(mapping_path, [_mapped_entry("XX0000000010", "GER", "MAP.DE", "EUR")])

    _seed_store(
        db_path,
        [
            _position("Mapped", "3", mapped, 1),
            _position("Sold", "0", sold, 2),
            _position("ADR", "4", adr, 3),
            _position("ETF", "2", etf, 4),
            _position("Derivative", "1", derivative, 5),
            _position("Unverified", "1", unverified, 6),
            _position("Open Lot 1", "1", open_share, 7),
            _position("Open Lot 2", "2", open_share, 8),
        ],
        [mapped, sold, adr, etf, derivative, open_share],
        datasets=[("OPEN.DE", "info", {"financialCurrency": "EUR"})],
    )

    count = write_fundamentals_drafts(db_path, out_path, fundamentals_file=mapping_path)
    assert count == 1
    parsed = tomllib.loads(out_path.read_text(encoding="utf-8"))["fundamental"]
    assert len(parsed) == 1
    assert parsed[0]["isin"] == "XX0000000016"
    assert parsed[0]["symbol"] == "OPEN.DE"


def test_ac3_skips_watchlist_only_and_dual_listed_mapped_share(tmp_path):
    db_path = tmp_path / "master.sqlite"
    mapping_path = tmp_path / "fundamentals.toml"
    out_path = tmp_path / "drafts.toml"
    de_listing = _listing("XX0000000020", "GER", "EUR", "DUAL.DE")
    us_listing = _listing("XX0000000020", "NMS", "USD", "DUAL")
    _write_mapping(mapping_path, [_mapped_entry("XX0000000020", "NMS", "DUAL", "USD")])
    _seed_store(
        db_path,
        [
            _position("Dual DE", "1", de_listing, 1),
            _position("Dual US", "1", us_listing, 2),
        ],
        [de_listing, us_listing],
    )
    # Add a watchlist-only company row to confirm companies table is ignored.
    with closing(store.open_store(db_path)) as db:
        with db:
            store.upsert_company(
                db,
                store.Company(
                    "WATCH", "WATCH", "XX0000000021", "Watch Only",
                    "stock", "USD", "NMS", ("watchlist",), Decimal(1), "share",
                ),
            )

    count = write_fundamentals_drafts(db_path, out_path, fundamentals_file=mapping_path)
    assert count == 0
    assert tomllib.loads(out_path.read_text(encoding="utf-8")) == {}


def test_ac4_missing_income_and_info_become_todo_comments(tmp_path):
    db_path = tmp_path / "master.sqlite"
    share = _listing("XX0000000030", "NMS", "USD", "MISS")
    no_symbol = _listing("XX0000000031", "GER", "EUR", None)
    bad_income = pd.DataFrame([[1.0]], columns=["not-a-date"])
    _seed_store(
        db_path,
        [
            _position("Missing Data", "1", share, 1),
            _position("No Symbol", "1", no_symbol, 2),
        ],
        [share, no_symbol],
        datasets=[
            ("MISS", "info", {"financialCurrency": "usd"}),  # Lowercase is invalid.
            ("MISS", "income", bad_income),
        ],
    )
    with closing(store.open_store(db_path)) as db:
        text, count = build_fundamentals_drafts(db, FundamentalSubjects())

    assert count == 2
    assert '# TODO: reporting_currency = "<Währung>"' in text
    assert '# TODO: fiscal_year_end = "<MM-TT>"' in text
    assert '# TODO: symbol = "<Yahoo-Symbol>"' in text
    parsed = tomllib.loads(text)["fundamental"]
    assert "reporting_currency" not in parsed[0]
    assert "fiscal_year_end" not in parsed[0]
    assert "symbol" not in parsed[1]
    assert "reporting_currency" not in parsed[1]
    assert "fiscal_year_end" not in parsed[1]


def test_ac5_existing_file_is_not_overwritten(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "master.sqlite"
    out_path = tmp_path / "existing.toml"
    out_path.write_text("# keep me\n", encoding="utf-8")
    share = _listing("XX0000000040", "GER", "EUR", "KEEP.DE")
    _seed_store(db_path, [_position("Keep Share", "1", share, 1)], [share])
    monkeypatch.setenv("DEPOT_DB_PATH", str(db_path))
    monkeypatch.delenv("PORTFOLIO_FUNDAMENTALS_FILE", raising=False)

    code = main(["fundamentals-drafts", "--out", str(out_path)])
    captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert "existiert bereits" in captured.err
    assert out_path.read_text(encoding="utf-8") == "# keep me\n"


def test_single_draft_stdout_and_error_paths(tmp_path, monkeypatch, capsys):
    db_path = tmp_path / "master.sqlite"
    out_path = tmp_path / "single.toml"
    share = _listing("XX0000000050", "GER", "EUR", "ONE.DE")
    _seed_store(db_path, [_position("One Share", "1", share, 1)], [share])
    monkeypatch.setenv("DEPOT_DB_PATH", str(db_path))
    monkeypatch.delenv("PORTFOLIO_FUNDAMENTALS_FILE", raising=False)

    code = main(["fundamentals-drafts", "--out", str(out_path)])
    assert code == 0
    assert capsys.readouterr().out.strip() == "1 Entwurf erstellt."

    # Missing database leaves no output file behind.
    missing_out = tmp_path / "missing.toml"
    monkeypatch.setenv("DEPOT_DB_PATH", str(tmp_path / "nope.sqlite"))
    assert main(["fundamentals-drafts", "--out", str(missing_out)]) == 1
    assert "Hauptdatenbank" in capsys.readouterr().err
    assert not missing_out.exists()

    # Database without depot results fails cleanly.
    empty_db = tmp_path / "empty.sqlite"
    with closing(store.open_store(empty_db)):
        pass
    empty_out = tmp_path / "empty.toml"
    monkeypatch.setenv("DEPOT_DB_PATH", str(empty_db))
    assert main(["fundamentals-drafts", "--out", str(empty_out)]) == 1
    assert "Depot-Stand" in capsys.readouterr().err
    assert not empty_out.exists()

    # Placeholder mapping path is rejected.
    with pytest.raises(ConfigurationError):
        load_fundamentals_file_setting({"PORTFOLIO_FUNDAMENTALS_FILE": "<path>"})
