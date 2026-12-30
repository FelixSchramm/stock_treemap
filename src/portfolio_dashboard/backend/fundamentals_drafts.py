"""Generate owner-completable TOML drafts for the private fundamentals mapping.

Reads the master database strictly read-only and emits one ``[[fundamental]]``
block per active Depot share that has a verified listing and no existing
mapping entry. Owner-judgment fields and missing stored values are always
written as ``# TODO`` comment lines so unedited drafts are rejected by
:func:`portfolio_dashboard.fundamentals_config.parse_fundamental_subjects`.
"""

import json
import os
import sqlite3
from collections.abc import Mapping
from contextlib import closing
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import pandas as pd

from portfolio_dashboard.config import ConfigurationError, _text
from portfolio_dashboard.fundamentals_config import (
    FundamentalSubjects,
    load_fundamental_subjects,
)
from portfolio_dashboard.instruments import EquityForm, VerifiedListing, resolve_listing
from portfolio_dashboard.models import InstrumentType, PositionActivity, QuoteUnit
from portfolio_dashboard.refresh import DashboardBundle

from . import store
from .analysis_store import company_key, load_dataset

_OWNER_TODO_LINES = (
    '# TODO: issuer_id = "<Emittent>"',
    '# TODO: consolidation_scope = "<Konsolidierungskreis>"',
    '# TODO: issuer_kind = "<nonfinancial|bank|insurer|reit|unknown>"',
    '# TODO: evidence_reference = "<Beleg>"',
    "# TODO: verified_at = <YYYY-MM-DDTHH:MM:SSZ>",
)


class FundamentalsDraftsError(ValueError):
    """Safe German error message without portfolio symbols, ISINs or paths."""


def load_fundamentals_file_setting(values: Mapping[str, str] | None = None) -> str | None:
    """Read and validate only ``PORTFOLIO_FUNDAMENTALS_FILE`` from environment settings.

    :param values: Environment mapping to read; defaults to ``os.environ``.
    :return: Configured path string, or ``None`` when unset.
    """
    env = os.environ if values is None else values
    path = _text(env, "PORTFOLIO_FUNDAMENTALS_FILE") or None
    if path is not None and (path.startswith("<") or path == "CHANGE_ME"):
        raise ConfigurationError("Lokale Konfiguration ungültig: PORTFOLIO_FUNDAMENTALS_FILE.")
    return path


def _field_line(name: str, value: str | None, placeholder: str) -> str:
    """Format a TOML key/value assignment or a ``# TODO`` comment line when missing."""
    if value is not None:
        return f"{name} = {json.dumps(value, ensure_ascii=False)}"
    return f"# TODO: {name} = {json.dumps(placeholder, ensure_ascii=False)}"


def _reporting_currency(info: object) -> str | None:
    """Extract and validate ``financialCurrency`` from a stored ``info`` mapping."""
    if not isinstance(info, Mapping):
        return None
    raw = info.get("financialCurrency")
    if not isinstance(raw, str):
        return None
    currency = raw.strip()
    try:
        QuoteUnit(currency, Decimal(1))
    except ValueError:
        return None
    return currency


def _column_date(column: object) -> date | None:
    """Parse one column label from a stored ``income`` frame into a calendar date."""
    if isinstance(column, pd.Timestamp):
        return None if pd.isna(column) else column.date()
    if isinstance(column, datetime):
        return column.date()
    if isinstance(column, date):
        return column
    if isinstance(column, str):
        try:
            return datetime.fromisoformat(column.strip()).date()
        except ValueError:
            return None
    return None


def _fiscal_year_end(income: object) -> str | None:
    """Return ``MM-DD`` from the latest date column of a stored ``income`` frame."""
    if not isinstance(income, pd.DataFrame):
        return None
    dates = [parsed for column in income.columns if (parsed := _column_date(column)) is not None]
    if not dates:
        return None
    latest = max(dates)
    return f"{latest.month:02d}-{latest.day:02d}"


def _yahoo_symbol(listing: VerifiedListing) -> str | None:
    """Return the verified Yahoo ticker of a listing, if present."""
    mapping = listing.instrument.provider_mapping
    if mapping is not None and mapping.provider == "yfinance":
        return mapping.symbol
    return None


def _format_block(db: sqlite3.Connection, listing: VerifiedListing) -> str:
    """Build one ``[[fundamental]]`` TOML draft block without ``source_symbol``."""
    isin = listing.isin
    venue = listing.instrument.trading_venue
    symbol = _yahoo_symbol(listing)
    unit = listing.instrument.quote_unit
    trading_currency = unit.currency if unit is not None else None
    equity_form = listing.equity_form.value if listing.equity_form is not None else None
    reporting_currency = None
    fiscal_year_end = None
    if symbol is not None:
        key = company_key(symbol)
        reporting_currency = _reporting_currency(load_dataset(db, key, "info"))
        fiscal_year_end = _fiscal_year_end(load_dataset(db, key, "income"))
    lines = [
        "[[fundamental]]",
        _field_line("isin", isin, "<ISIN>"),
        _field_line("venue", venue, "<Handelsplatz>"),
        _field_line("symbol", symbol, "<Yahoo-Symbol>"),
        _field_line("trading_currency", trading_currency, "<Währung>"),
        _field_line("equity_form", equity_form, "share"),
        _field_line("share_class_id", isin, "<ISIN>"),
        _field_line("reporting_currency", reporting_currency, "<Währung>"),
        _field_line("fiscal_year_end", fiscal_year_end, "<MM-TT>"),
        *_OWNER_TODO_LINES,
    ]
    return "\n".join(lines)


def build_fundamentals_drafts(db: sqlite3.Connection, owners: FundamentalSubjects) -> tuple[str, int]:
    """Build draft TOML content for all unmapped active Depot shares.

    :param db: Open SQLite connection to the master database.
    :param owners: Currently configured fundamentals mapping entries.
    :return: Pair ``(toml_content, draft_count)``.
    """
    depot = store.get_result(db, "depot", "", "bundle", DashboardBundle)
    registry = store.get_result(db, "depot", "", "listings", tuple[VerifiedListing, ...])
    if depot is None or registry is None:
        raise FundamentalsDraftsError(
            "Depot-Stand oder geprüfte Listings fehlen in der Hauptdatenbank."
        )
    grouped: dict[str, list[VerifiedListing]] = {}
    for position in depot.payload.snapshot.positions:
        if position.activity is not PositionActivity.ACTIVE:
            continue
        listing = resolve_listing(position.instrument, registry.payload)
        if (
            listing is None
            or listing.instrument.instrument_type is not InstrumentType.STOCK
            or listing.equity_form is not EquityForm.SHARE
        ):
            continue
        grouped.setdefault(listing.instrument.instrument_id, []).append(listing)

    selected: list[VerifiedListing] = []
    for group in grouped.values():
        if any(owners.resolve(item.instrument) is not None for item in group):
            continue
        # Prefer a listing with a Yahoo symbol so stored info/income can be read.
        chosen = next((item for item in group if _yahoo_symbol(item) is not None), group[0])
        selected.append(chosen)

    selected.sort(
        key=lambda item: (
            item.isin or item.instrument.instrument_id,
            item.instrument.trading_venue or "",
            _yahoo_symbol(item) or "",
        )
    )
    if not selected:
        return "# Keine offenen Entwürfe.\n", 0
    blocks = [_format_block(db, listing) for listing in selected]
    return "\n\n".join(blocks) + "\n", len(blocks)


def _write_private_new_file(path: Path, content: str) -> None:
    """Create a new file exclusively with mode ``0600`` and refuse to overwrite."""
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            handle.write(content)
    finally:
        if fd >= 0:
            os.close(fd)


def write_fundamentals_drafts(
    db_path: Path,
    out_path: Path,
    *,
    fundamentals_file: str | Path | None = None,
) -> int:
    """Read the master database read-only and write draft entries to a new ``0600`` file.

    :param db_path: Path to the master SQLite database.
    :param out_path: Destination path that must not already exist.
    :param fundamentals_file: Optional path to the existing private mapping TOML.
    :return: Number of generated draft blocks.
    """
    path = Path(db_path).resolve()
    if not path.is_file():
        raise FundamentalsDraftsError("Hauptdatenbank nicht gefunden.")
    owners = load_fundamental_subjects(str(fundamentals_file)) if fundamentals_file else FundamentalSubjects()
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.autocommit = False
        try:
            content, count = build_fundamentals_drafts(db, owners)
        finally:
            db.rollback()
    _write_private_new_file(Path(out_path), content)
    return count
