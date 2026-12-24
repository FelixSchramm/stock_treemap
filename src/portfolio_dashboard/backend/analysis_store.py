"""Persist analysis datasets and reconstruct their offline bundle."""

import re
from datetime import timedelta
from decimal import Decimal
from importlib.metadata import version

import pandas as pd

from portfolio_dashboard.exploration import data

from . import analysis_codec, store

_PRICE_COLUMNS = ("Open", "High", "Low", "Close", "Adj Close", "Volume")


def company_key(symbol: str) -> str:
    """Return the master database key for a verified Yahoo symbol."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", symbol)


def weekly_refresh_due(db, key, day):
    """Use the Berlin run day and the provider's local earnings calendar date."""
    if day.weekday() == 6:
        return True
    earnings = load_dataset(db, key, "earnings")
    yesterday = day - timedelta(days=1)
    return earnings is not None and any(
        pd.notna(stamp) and stamp.date() == yesterday for stamp in earnings.index
    )


def selected_companies(db, only, limit):
    """Apply the daily analysis filters in stable company-key order."""
    companies = tuple(c for c in store.list_companies(db) if only is None or c.key == only)[:limit]
    if only is not None and not companies:
        raise ValueError("Unknown company key")
    return companies


def save_dataset(db, key, name, value, day, stamp):
    """Store a good analysis dataset and log the successful attempt."""
    store.upsert_dataset(db, store.Dataset(key, name, day, stamp, analysis_codec.pack(value)))


def load_dataset(db, key, name):
    """Return the last good analysis value, if one was saved."""
    record = store.get_dataset(db, key, name, None)
    return None if record is None else analysis_codec.unpack(record.payload)


def save_history(db, key, frame, stamp):
    """Write exact price bars and the full pandas frame in one transaction."""
    if not frame.index.is_unique:
        raise ValueError("Duplicate trading days")
    for day, *values in frame[list(_PRICE_COLUMNS)].itertuples(name=None):
        amounts = [None if pd.isna(value) else Decimal(str(value)) for value in values[:-1]]
        raw_volume = values[-1]
        volume = None if pd.isna(raw_volume) else int(raw_volume)
        if any(value is not None and not value.is_finite() for value in amounts) or (
            volume is not None and (volume < 0 or volume != raw_volume)
        ):
            raise ValueError("Invalid OHLCV data")
        store.upsert_price(db, store.Price(key, day.date(), *amounts, volume))
    save_dataset(db, key, "prices", frame, frame.index[-1].date(), stamp)


def bundle_metadata(company, stamp=None):
    """Build the snapshot identity and price references from a registered listing."""
    symbol = company.yahoo_symbol
    metadata = {
        "retrieved_at": stamp.isoformat() if stamp is not None else None,
        "version": version("yfinance"),
        "symbol": symbol,
        "name": company.name,
        "exchange": company.exchange,
        "equity_form": company.equity_form,
        "comparison_symbols": (symbol,),
        "names": {symbol: f"{company.name} ({symbol})"} if symbol else {},
        "currencies": {},
        "price_keys": {symbol: company.key} if symbol else {},
        "errors": {},
        "synthetic": False,
    }
    coverage = data.sec_coverage_status(metadata)
    if coverage is not None:
        metadata["errors"]["sec_events"] = coverage
    if stamp is not None:
        metadata["currencies"][symbol] = company.currency
        metadata["price_keys"].update({s: s for s in data.extra_symbols((company.currency,))})
    return metadata


def _dataset_or_error(db, key, name, bundle, error_key):
    """Use a last good value first, otherwise explain a failed or deferred fetch."""
    value = load_dataset(db, key, name)
    if value is None:
        attempt = store.latest_fetch(db, key, name)
        if attempt is not None and attempt.reason is not None:
            bundle["errors"][error_key] = attempt.reason
    return value


def bundle_from_store(db, key):
    """Rebuild an exploration bundle from local datasets without provider access."""
    bundle = load_dataset(db, key, "bundle")
    company = store.get_company(db, key)
    if bundle is None:
        if company is None:
            raise KeyError(key)
        bundle = bundle_metadata(company)
    price_keys = bundle.pop("price_keys")
    bundle["prices"] = {}
    for symbol, price_key in price_keys.items():
        frame = _dataset_or_error(db, price_key, "prices", bundle, symbol)
        if frame is not None:
            bundle["prices"][symbol] = frame
            if symbol in data.BENCHMARKS:
                bundle["currencies"][symbol] = "USD"
    for name in (*data.DATASET_NAMES, "info", "options", "segments", "sec_events", "edgar_fundamentals"):
        value = _dataset_or_error(db, key, name, bundle, name)
        if value is not None:
            bundle[name] = value
            bundle["errors"].pop(name, None)
    # The registry is current; stored metadata and filings can predate a change of the equity form.
    coverage = data.sec_coverage_status(
        bundle if company is None else {"exchange": company.exchange, "equity_form": company.equity_form}
    )
    if coverage is not None:
        bundle.pop("sec_events", None)
        bundle["errors"]["sec_events"] = coverage
    elif bundle["errors"].get("sec_events") == data.sec_coverage_status(bundle):
        # The form was verified after the last good fetch, so the stored reason no longer holds.
        bundle["errors"].pop("sec_events", None)
    phase = store.latest_fetch(db, key, "analysis-data")
    if phase is not None and phase.reason is not None and not bundle["prices"]:
        bundle["errors"]["analysis-data"] = phase.reason
    return bundle
