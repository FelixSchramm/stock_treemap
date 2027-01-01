"""Private, versioned JSON exports of raw journal Sheet cells."""

import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile

from portfolio_dashboard.config import SourceConfig, parse_watchlist_range
from portfolio_dashboard.models import PortfolioSnapshot
from portfolio_dashboard.sheet_tables import LEVERAGE_RANGE, TABLE_RANGES
from portfolio_dashboard.sheets_adapter import (
    SheetsSession,
    _batch_url,
    _fetch_tables,
    _reject_constant,
)

from .database import _check_location, _is_private

REQUIRED_TABLES = ("instrumente", "transaktionen", "kurse_manuell")
OPTIONAL_TABLES = ("derivate", "watchlist")


class FrozenExportError(ValueError):
    """Fixed diagnostic code for a failed read or an invalid export envelope."""


def read_sheet(source: SourceConfig, session: SheetsSession) -> dict:
    """Read each configured range once with the authorized read-only transport."""
    now = datetime.now(UTC)
    ranges = TABLE_RANGES
    names = REQUIRED_TABLES
    header_row = 1
    if source.watchlist_range:
        watchlist = parse_watchlist_range(source.watchlist_range)
        tab = watchlist.cell_range.rsplit("!", 1)[0].strip("'").casefold()
        if tab in {"käufe", "verkäufe"}:
            raise FrozenExportError("invalid_watchlist_range")
        ranges += (watchlist.cell_range,)
        names += ("watchlist",)
        header_row = watchlist.first_row
    values = _fetch_tables(session, _batch_url(source, ranges), ranges, timeout_seconds=10, attempted_at=now)
    if isinstance(values, PortfolioSnapshot):
        raise FrozenExportError(values.warnings[0].code)
    tables = dict(zip(names, values))

    ranges = (LEVERAGE_RANGE,)
    leverage = _fetch_tables(session, _batch_url(source, ranges), ranges, timeout_seconds=10, attempted_at=now)
    if isinstance(leverage, PortfolioSnapshot):
        code = leverage.warnings[0].code
        if code != "sheet_range_unavailable":
            raise FrozenExportError(code)
    else:
        tables["derivate"] = leverage[0]
    return {"version": 1, "watchlist_header_row": header_row, "tables": tables}


def check_export_target(path: Path) -> Path:
    """Require a private directory outside the checkout and published folders."""
    target = path.absolute()
    if target != target.resolve() or not _is_private(target.parent.lstat(), 0o077):
        raise FrozenExportError("export_location")
    _check_location(target)
    if target.exists():
        raise FrozenExportError("export_exists")
    return target


def save_export(path: Path, frozen: dict) -> None:
    """Publish a complete file at mode 0600, without overwriting an existing export."""
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent) as output:
        output.write(f'{{"version":1,"watchlist_header_row":{frozen["watchlist_header_row"]},"tables":{{')
        for index, (table, rows) in enumerate(frozen["tables"].items()):
            output.write(("," if index else "") + json.dumps(table) + ":[")
            for offset, row in enumerate(rows):
                # Write JSON numbers directly so Sheets decimals never go through a float.
                cells = [str(cell) if isinstance(cell, Decimal) else json.dumps(cell, allow_nan=False) for cell in row]
                output.write(("," if offset else "") + "[" + ",".join(cells) + "]")
            output.write("]")
        output.write("}}\n")
        output.flush()
        os.link(output.name, path)


def load_export(path: Path) -> dict:
    """Read the frozen format and validate its shape before passing cells to parsers."""
    with path.open(encoding="utf-8") as file:
        frozen = json.load(file, parse_float=Decimal, parse_constant=_reject_constant, object_pairs_hook=_unique_keys)
    if not isinstance(frozen, dict) or set(frozen) != {"version", "watchlist_header_row", "tables"}:
        raise FrozenExportError("invalid_export")
    version, header, tables = frozen["version"], frozen["watchlist_header_row"], frozen["tables"]
    if (
        type(version) is not int or version != 1
        or type(header) is not int or not 1 <= header <= 10_000_000
        or not isinstance(tables, dict) or not set(REQUIRED_TABLES) <= tables.keys()
        or not tables.keys() <= set(REQUIRED_TABLES + OPTIONAL_TABLES)
        or any(
            not isinstance(rows, list) or any(
                not isinstance(row, list) or any(not _valid_cell(cell) for cell in row) for row in rows
            )
            for rows in tables.values()
        )
    ):
        raise FrozenExportError("invalid_export")
    return frozen


def _unique_keys(items: list[tuple[str, object]]) -> dict:
    """Reject duplicate keys that could otherwise hide a table or change its content."""
    data = dict(items)
    if len(data) != len(items):
        raise FrozenExportError("invalid_export")
    return data


def _valid_cell(cell: object) -> bool:
    """Limit numeric exponents to those representable by Sheets and reject structured cells."""
    if isinstance(cell, Decimal):
        return cell.is_finite() and -324 <= cell.as_tuple().exponent <= 308 and cell.adjusted() <= 308
    return type(cell) in (str, int, bool, type(None))
