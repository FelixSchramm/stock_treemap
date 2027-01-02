"""Environment settings for the owner-operated backend process."""

import os
import re
from collections import ChainMap
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from math import isfinite
from pathlib import Path

from portfolio_dashboard.config import (
    AppConfig,
    ConfigurationError,
    Mode,
    Provider,
    SourceConfig,
    SourceKind,
    _required,
    _text,
    load_config,
    parse_watchlist_range,
)
from portfolio_dashboard.market_sentiment_parsers import FRED_SERIES


@dataclass(frozen=True)
class BackendSettings:
    db_path: Path = field(repr=False)
    app_config: AppConfig
    fetch_pause: float = 1
    fred_series: frozenset[str] = frozenset()
    manual_sentiment_path: Path | None = field(default=None, repr=False)
    performance_start: date | None = field(default=None, repr=False)


def validate_journal_source(values: Mapping[str, str]) -> SourceKind:
    """Validate the journal source selection at startup.

    :param values: Environment mapping containing the journal source settings.
    :return: Validated ``SourceKind`` (``GOOGLE_SHEETS`` or ``JOURNAL_DB``).
    :raises ConfigurationError: The source is unknown or incomplete.
    """
    kind = _text(values, "PORTFOLIO_SOURCE", SourceKind.GOOGLE_SHEETS)
    if kind == SourceKind.JOURNAL_DB:
        _required(values, "JOURNAL_DB_FILE")
        return SourceKind.JOURNAL_DB
    if kind == SourceKind.GOOGLE_SHEETS:
        return SourceKind.GOOGLE_SHEETS
    raise ConfigurationError("Nicht unterstützte Quelle: PORTFOLIO_SOURCE.")


def _validate_provider(values: Mapping[str, str]) -> None:
    """Require the supported market data provider."""
    if _text(values, "PORTFOLIO_PROVIDER", Provider.YFINANCE) != Provider.YFINANCE:
        raise ConfigurationError("Nicht unterstützter Provider: PORTFOLIO_PROVIDER.")


def load_sheet_source(values: Mapping[str, str]) -> SourceConfig:
    """Validate the Google Sheets and provider settings used by the backend.

    :param values: Environment mapping containing the backend source variables.
    :return: Validated ``SourceConfig`` for Google Sheets access.
    """
    _validate_provider(values)
    sheet_id = _required(values, "PORTFOLIO_SHEET_ID")
    credentials_file = _required(values, "PORTFOLIO_SHEETS_CREDENTIALS_FILE")
    watchlist_range = _text(values, "PORTFOLIO_WATCHLIST_RANGE") or None
    if watchlist_range is not None:
        if watchlist_range.startswith("<") or watchlist_range == "CHANGE_ME":
            raise ConfigurationError("Konfiguration ungültig: PORTFOLIO_WATCHLIST_RANGE.")
        parse_watchlist_range(watchlist_range)
    return SourceConfig(
        SourceKind.GOOGLE_SHEETS,
        sheet_id,
        credentials_file=credentials_file,
        watchlist_range=watchlist_range,
    )


def load_db_path(values: Mapping[str, str] | None = None) -> Path:
    """Read the master database path independently of provider settings."""
    values = os.environ if values is None else values
    path = values.get("DEPOT_DB_PATH", "").strip()
    if not path or path.startswith("<") or path == "CHANGE_ME":
        raise ConfigurationError("Backend-Konfiguration fehlt: DEPOT_DB_PATH.")
    return Path(path).expanduser().resolve()


def load_settings(values: Mapping[str, str] | None = None) -> BackendSettings:
    """Read the database path, shared runtime settings and backend journal source.

    :param values: Environment mapping to read; defaults to ``os.environ``.
    :return: Validated immutable ``BackendSettings``.
    """
    values = os.environ if values is None else values
    source_kind = validate_journal_source(values)
    db_path = load_db_path(values)
    try:
        pause = float(values.get("DEPOT_FETCH_PAUSE", "1"))
        if not isfinite(pause) or pause < 0:
            raise ValueError
    except ValueError:
        raise ConfigurationError("DEPOT_FETCH_PAUSE muss eine endliche, nicht negative Sekundenzahl sein.") from None
    fred_series = frozenset(filter(None, map(str.strip, values.get("DEPOT_FRED_SERIES", "").split(","))))
    if not fred_series <= set(FRED_SERIES.values()):
        raise ConfigurationError(f"DEPOT_FRED_SERIES erlaubt nur: {', '.join(FRED_SERIES.values())}.")
    manual_path = values.get("DEPOT_MANUAL_SENTIMENT_PATH", "").strip()
    raw_start = values.get("PORTFOLIO_PERFORMANCE_START", "").strip()
    performance_start: date | None = None
    if raw_start:
        if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_start):
            raise ConfigurationError(
                "PORTFOLIO_PERFORMANCE_START muss ein gültiges Datum im Format JJJJ-MM-TT sein."
            )
        try:
            performance_start = date.fromisoformat(raw_start)
        except ValueError:
            raise ConfigurationError(
                "PORTFOLIO_PERFORMANCE_START muss ein gültiges Datum im Format JJJJ-MM-TT sein."
            ) from None
    base_config = load_config(ChainMap({"PORTFOLIO_MODE": Mode.LOCAL}, values))
    if source_kind is SourceKind.JOURNAL_DB:
        _validate_provider(values)
        source = SourceConfig(
            SourceKind.JOURNAL_DB,
            fundamentals_file=base_config.source.fundamentals_file,
            journal_db_file=_required(values, "JOURNAL_DB_FILE"),
        )
    else:
        source = replace(
            load_sheet_source(values),
            fundamentals_file=base_config.source.fundamentals_file,
        )
    app_config = replace(base_config, source=source)
    return BackendSettings(
        db_path, app_config, pause, fred_series,
        Path(manual_path).expanduser() if manual_path else None,
        performance_start,
    )
