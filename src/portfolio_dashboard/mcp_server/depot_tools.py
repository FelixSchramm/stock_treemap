"""Pure serialization and cached journal access for the Depot MCP tools (#518).

Every numeric figure uses one shared answer shape: ``{value, unit, as_of, reason}``
where ``value`` is exact plain decimal text (or ``None`` for a missing figure) and
``reason`` is a German explanation whenever ``value`` is ``None``. Numbers come
straight from the domain results, never from formatted web strings or floats.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from mcp.server.mcpserver.exceptions import ToolError

from portfolio_dashboard.ledger import Transaction, TransactionKind
from portfolio_dashboard.models import PositionActivity, SnapshotStatus
from portfolio_dashboard.performance import DepotPerformance
from portfolio_dashboard.portfolio_risk import DepotRisk, StressRule
from portfolio_dashboard.refresh import PERIOD_KEY_TO_ENUM, DashboardBundle
from portfolio_dashboard.sheets_adapter import JournalReadResult
from portfolio_dashboard.snapshot_source import SnapshotCoordinator, SnapshotError
from portfolio_dashboard.treemap import (
    _RETURN_STATUS_LABELS,
    _TYPE_LABELS,
    _VALUATION_STATUS_LABELS,
    NO_CATEGORY_LABEL,
    build_kpis,
    group_categories,
    group_status_label,
    import_warning_note,
)
from portfolio_dashboard.valuations import ValuationGroup
from portfolio_dashboard.web.views.depot_performance import (
    ETFS,
    NOT_CALCULATED_MESSAGE,
    _start_note,
)
from portfolio_dashboard.web.views.depot_risk import (
    _STRESS_RULES,
)
from portfolio_dashboard.web.views.depot_risk import (
    NOT_CALCULATED_MESSAGE as RISK_NOT_CALCULATED_MESSAGE,
)

JOURNAL_CACHE_TTL_SECONDS = 60
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
DEFAULT_MISSING_REASON = "Wert nicht verfügbar."
AMBIGUOUS_NAME_REASON = "Mehrere Instrumente passen zum Namen; bitte ISIN angeben."
UNKNOWN_KIND_MESSAGE = (
    "Ungültige Buchungsart. Erlaubt sind: Kauf, Sparplan, Einbuchung, Verkauf, Ausbuchung."
)
INVALID_DATE_MESSAGE = "Ungültiges Datum; erwartet wird JJJJ-MM-TT."
INVALID_RANGE_MESSAGE = "Ungültiger Zeitraum: from_date darf nicht nach to_date liegen."
INVALID_PAGE_MESSAGE = "Ungültige Seite: page muss mindestens 1 sein."
INVALID_PAGE_SIZE_MESSAGE = (
    f"Ungültige Seitengröße: page_size muss zwischen 1 und {MAX_PAGE_SIZE} liegen."
)
NO_WEIGHT_REASON = "Ohne positiven Gesamtwert gibt es keinen Anteil."

_ISO_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_KINDS_BY_NAME = {kind.value.casefold(): kind for kind in TransactionKind}
_PERIOD_KEYS = tuple((label.casefold(), label) for label in PERIOD_KEY_TO_ENUM)


def journal_not_configured_message(source_label: str) -> str:
    """Return the unavailable reason when the selected journal source is not configured."""
    return f"Buchungsjournal ({source_label}) ist nicht konfiguriert."


def journal_unavailable_message(source_label: str) -> str:
    """Return the unavailable reason when the selected journal source cannot be read."""
    return f"Buchungsjournal ({source_label}) konnte nicht gelesen werden."


def _format_decimal(value: Decimal, *, min_decimals: int = 0) -> str:
    """Format a finite ``Decimal`` as exact plain decimal text without rounding.

    :param value: Finite ``Decimal`` value.
    :param min_decimals: Minimum fractional digits kept; trailing zeros beyond are trimmed.
    :return: Exact decimal string without scientific notation or ``-0``.
    """
    if value == 0:
        return f"0.{'0' * min_decimals}" if min_decimals else "0"
    text = f"{value:f}"
    if "." in text:
        integer, frac = text.split(".", 1)
        frac = frac.rstrip("0")
    else:
        integer, frac = text, ""
    if len(frac) < min_decimals:
        frac = frac.ljust(min_decimals, "0")
    return f"{integer}.{frac}" if frac else integer


def _figure(
    value: Decimal | int | None,
    unit: str,
    as_of: str | None,
    *,
    reason: str | None = None,
    min_decimals: int = 0,
) -> dict[str, object]:
    """Build one value in the shared MCP answer shape.

    :param value: Domain number or ``None`` when unavailable.
    :param unit: Measurement unit (e.g. ``EUR``, ``%``, ``Stück``, ``Tage``).
    :param as_of: ISO date or timezone-aware timestamp of the value, or ``None``.
    :param reason: German explanation returned when ``value`` is ``None``.
    :param min_decimals: Minimum fractional digits for exact decimal text.
    :return: Dict with keys ``value``, ``unit``, ``as_of`` and ``reason``.
    """
    if value is None:
        return {
            "value": None,
            "unit": unit,
            "as_of": as_of,
            "reason": reason or DEFAULT_MISSING_REASON,
        }
    dec = Decimal(value) if type(value) is int else value
    return {
        "value": _format_decimal(dec, min_decimals=min_decimals),
        "unit": unit,
        "as_of": as_of,
        "reason": None,
    }


def _resolve_candidates(
    name: str,
    catalog: Sequence[dict[str, str | None]],
) -> list[dict[str, str | None]]:
    """Return every instrument matching ``name`` case-insensitively by name, ticker or ISIN.

    :param name: User-provided search string.
    :param catalog: Sequence of candidate dicts containing ``isin``, ``name`` and ``ticker``.
    :return: Sorted list of all matching candidates (never guessing a single winner).
    """
    needle = name.strip().casefold()
    if not needle:
        return []
    matches = [
        item
        for item in catalog
        if needle in (item["name"] or "").casefold()
        or (item["isin"] is not None and needle in item["isin"].casefold())
        or (item["ticker"] is not None and needle in item["ticker"].casefold())
    ]
    return sorted(matches, key=lambda item: (item["name"] or "", item["isin"] or ""))


def _quote_observed_at(group: ValuationGroup) -> str | None:
    """Return the oldest observed quote ISO timestamp for a valued group, or ``None``."""
    if group.amount_eur is None:
        return None
    stamps = [
        member.position.valuation.provenance.observed_at
        for member in group.members
        if member.amount_eur is not None and member.position.valuation is not None
    ]
    if not stamps or None in stamps:
        return None
    return min(stamps).isoformat()


def _valuation_reason(group: ValuationGroup) -> str:
    """Return the German valuation failure reason for an unvalued group."""
    active = [m for m in group.members if m.position.activity is PositionActivity.ACTIVE]
    reasons: list[str] = []
    for member in active:
        if member.amount_eur is None:
            label = (
                "Wechselkurs fehlt"
                if any(warning.code == "missing_fx_rate" for warning in member.warnings)
                else _VALUATION_STATUS_LABELS.get(member.status, "Bewertung fehlt")
            )
            if label not in reasons:
                reasons.append(label)
    return "; ".join(reasons) if reasons else "Bewertung fehlt"


def _personal_reason(group: ValuationGroup, group_return, valuation_reason: str) -> str:
    """Return the German reason why a group's gain or return is missing."""
    if group.amount_eur is None:
        return valuation_reason
    reasons: list[str] = []
    for member in group_return.members:
        if member.valuation.position.activity is not PositionActivity.ACTIVE:
            continue
        if member.valuation.amount_eur is None:
            label = _VALUATION_STATUS_LABELS.get(member.valuation.status, "Bewertung fehlt")
        else:
            label = _RETURN_STATUS_LABELS.get(member.status)
        if label and label not in reasons:
            reasons.append(label)
    return "; ".join(reasons) if reasons else "Einstand fehlt"


def _group_catalog_entry(group: ValuationGroup) -> dict[str, str | None]:
    """Build a candidate entry describing one active valuation group."""
    first = next(m.position for m in group.members if m.position.activity is PositionActivity.ACTIVE)
    return {
        "isin": first.instrument.instrument_id,
        "name": first.name,
        "ticker": first.instrument.display_ticker,
    }


def _depot_payload(
    bundle: DashboardBundle,
    *,
    daily_at: str | None,
    live_at: str | None,
    isin: str | None = None,
    name: str | None = None,
) -> dict[str, object]:
    """Serialize Depot holdings, period changes and portfolio totals from domain results.

    :param bundle: Loaded ``DashboardBundle`` of a pinned snapshot version.
    :param daily_at: ISO timestamp of the daily core snapshot, if known.
    :param live_at: ISO timestamp of an active live overlay, if any.
    :param isin: Optional exact ISIN filter.
    :param name: Optional name/ticker/ISIN filter; returns candidates when ambiguous.
    :return: JSON-ready Depot answer using the shared value shape.
    """
    if not bundle.available or bundle.snapshot.status is SnapshotStatus.FAILED:
        return {
            "available": False,
            "as_of": None,
            "reason": bundle.status_message or "Keine gültigen Depotdaten vorhanden.",
        }

    valuation = bundle.valuation
    returns = bundle.returns
    as_of = bundle.snapshot.attempted_at.isoformat()
    today_perfs = bundle.performances_for("Kursentwicklung", "Heute")
    kpis = build_kpis(valuation, today_perfs, is_personal_view=True, returns=returns)

    period_perfs = {
        label: bundle.performances_for("Kursentwicklung", label) for _, label in _PERIOD_KEYS
    }
    period_reasons = {
        label: bundle.reasons_for("Kursentwicklung", label) for _, label in _PERIOD_KEYS
    }

    active_entries: list[tuple[int, ValuationGroup, object]] = []
    for idx, (group, group_return) in enumerate(zip(valuation.groups, returns.groups, strict=True)):
        if any(m.position.activity is PositionActivity.ACTIVE for m in group.members):
            active_entries.append((idx, group, group_return))

    ambiguous = False
    candidates: list[dict[str, str | None]] = []
    filter_reason: str | None = None
    selected = active_entries
    if isin is not None and isin.strip():
        target = isin.strip().upper()
        selected = [
            entry
            for entry in selected
            if (_group_catalog_entry(entry[1])["isin"] or "").upper() == target
        ]
    elif name is not None and name.strip():
        catalog = [_group_catalog_entry(group) for _, group, _ in active_entries]
        matches = _resolve_candidates(name, catalog)
        if len(matches) > 1:
            ambiguous = True
            candidates = matches
            filter_reason = AMBIGUOUS_NAME_REASON
            selected = []
        elif len(matches) == 1:
            target = matches[0]
            selected = [
                entry for entry in selected if _group_catalog_entry(entry[1]) == target
            ]
        else:
            selected = []

    positions: list[dict[str, object]] = []
    for idx, group, group_return in selected:
        active_members = [m for m in group.members if m.position.activity is PositionActivity.ACTIVE]
        first = active_members[0].position
        quote_as_of = _quote_observed_at(group)
        val_reason = _valuation_reason(group) if group.amount_eur is None else None
        weight_pct = (
            group.weight_fraction * Decimal(100) if group.weight_fraction is not None else None
        )
        weight_reason = (
            val_reason if group.amount_eur is None else NO_WEIGHT_REASON if weight_pct is None else None
        )
        gain_reason = (
            _personal_reason(group, group_return, val_reason or "Bewertung fehlt")
            if group_return.gain_eur is None or group_return.return_percent is None
            else None
        )
        quantity = sum((m.position.quantity for m in active_members), Decimal(0))
        currencies = sorted(
            {
                m.position.valuation.unit.currency
                for m in ([m for m in group.members if m.amount_eur is not None] or active_members)
                if m.position.valuation is not None and m.position.valuation.unit is not None
            }
        )
        periods: dict[str, dict[str, object]] = {}
        for key, label in _PERIOD_KEYS:
            perf = period_perfs[label][idx]
            p_reason = period_reasons[label][idx]
            status_text = group_status_label(
                group, perf, period_reason=p_reason
            )
            periods[key] = {
                "percent": _figure(
                    perf.percent,
                    "%",
                    quote_as_of,
                    reason=None if perf.percent is not None else status_text,
                    min_decimals=2,
                ),
                "reference_date": perf.reference_date.isoformat() if perf.reference_date else None,
            }
        status_summary = group_status_label(
            group,
            today_perfs[idx],
            is_personal_view=True,
            group_return=group_return,
            period_reason=period_reasons["Heute"][idx],
        )
        positions.append(
            {
                "name": first.name,
                "isin": first.instrument.instrument_id,
                "ticker": first.instrument.display_ticker,
                "instrument_type": _TYPE_LABELS[first.instrument.instrument_type],
                "categories": list(group_categories(group)),
                "currency": ", ".join(currencies) if currencies else None,
                "quantity": _figure(quantity, "Stück", quote_as_of, min_decimals=0),
                "value": _figure(
                    group.amount_eur, "EUR", quote_as_of, reason=val_reason, min_decimals=2
                ),
                "weight_percent": _figure(
                    weight_pct, "%", quote_as_of, reason=weight_reason, min_decimals=2
                ),
                "cost_basis": _figure(
                    group_return.eligible_cost_basis_eur,
                    "EUR",
                    quote_as_of,
                    reason=None if group_return.eligible_cost_basis_eur is not None else gain_reason,
                    min_decimals=2,
                ),
                "gain": _figure(
                    group_return.gain_eur,
                    "EUR",
                    quote_as_of,
                    reason=None if group_return.gain_eur is not None else gain_reason,
                    min_decimals=2,
                ),
                "gain_percent": _figure(
                    group_return.return_percent,
                    "%",
                    quote_as_of,
                    reason=None if group_return.return_percent is not None else gain_reason,
                    min_decimals=2,
                ),
                "periods": periods,
                "status": status_summary,
            }
        )

    total_value_reason = (
        None
        if valuation.total_eur is not None
        else "Keine bewertbare Position vorhanden."
    )
    total_cost_reason = (
        kpis.personal_coverage_label or "Kein verifizierter Einstand vorhanden."
    )
    return {
        "available": True,
        "as_of": as_of,
        "daily_as_of": daily_at,
        "live_as_of": live_at,
        "ambiguous": ambiguous,
        "candidates": candidates,
        "reason": filter_reason,
        "totals": {
            "status": valuation.status.value,
            "is_partial": kpis.is_partial_total,
            "status_note": kpis.total_status_note,
            "active_count": kpis.active_group_count,
            "valued_count": kpis.valued_group_count,
            "partially_valued_count": kpis.partially_valued_group_count,
            "active_row_count": kpis.active_row_count,
            "valued_row_count": kpis.valued_row_count,
            "value": _figure(
                valuation.total_eur, "EUR", as_of, reason=total_value_reason, min_decimals=2
            ),
            "cost_basis": _figure(
                returns.total.eligible_cost_basis_eur,
                "EUR",
                as_of,
                reason=None if returns.total.eligible_cost_basis_eur is not None else total_cost_reason,
                min_decimals=2,
            ),
            "gain": _figure(
                returns.total.gain_eur,
                "EUR",
                as_of,
                reason=None if returns.total.gain_eur is not None else total_cost_reason,
                min_decimals=2,
            ),
            "gain_percent": _figure(
                returns.total.return_percent,
                "%",
                as_of,
                reason=None if returns.total.return_percent is not None else total_cost_reason,
                min_decimals=2,
            ),
            "personal_eligible_count": returns.total.eligible_count,
            "personal_active_count": returns.total.active_count,
        },
        "positions": positions,
    }


def _performance_payload(result: DepotPerformance) -> dict[str, object]:
    """Serialize stored ``DepotPerformance`` without daily curve points."""
    perf = result.performance
    as_of = perf.as_of.isoformat()
    comparisons = []
    for comp in perf.comparisons:
        comp_reason = result.missing.get(comp.symbol)
        comparisons.append(
            {
                "symbol": comp.symbol,
                "name": ETFS[comp.symbol][0] if comp.symbol in ETFS else result.names.get(comp.symbol, comp.symbol),
                "value": _figure(
                    comp.value_eur.value, "EUR", as_of,
                    reason=comp.value_eur.reason or comp_reason, min_decimals=2,
                ),
                "gain": _figure(
                    comp.gain_eur.value, "EUR", as_of,
                    reason=comp.gain_eur.reason or comp_reason, min_decimals=2,
                ),
                "lead": _figure(
                    comp.lead_eur.value, "EUR", as_of,
                    reason=comp.lead_eur.reason or comp_reason, min_decimals=2,
                ),
                "xirr_percent": _figure(
                    comp.xirr_percent.value, "%", as_of,
                    reason=comp.xirr_percent.reason or comp_reason, min_decimals=2,
                ),
                "twr": {
                    "total_percent": _figure(
                        comp.twr.total_percent.value, "%", as_of,
                        reason=comp.twr.total_percent.reason or comp_reason, min_decimals=2,
                    ),
                    "annual_percent": _figure(
                        comp.twr.annual_percent.value, "%", as_of,
                        reason=comp.twr.annual_percent.reason or comp_reason, min_decimals=2,
                    ),
                },
            }
        )

    years = [
        {
            "year": year.year,
            "net_purchases": _figure(year.net_purchases_eur, "EUR", as_of, min_decimals=2),
            "gain": _figure(
                year.gain_eur.value, "EUR", as_of, reason=year.gain_eur.reason, min_decimals=2
            ),
            "realized": _figure(year.realized_eur, "EUR", as_of, min_decimals=2),
            "taxes": _figure(
                year.taxes_eur.value, "EUR", as_of, reason=year.taxes_eur.reason, min_decimals=2
            ),
            "xirr_percent": _figure(
                year.xirr_percent.value, "%", as_of, reason=year.xirr_percent.reason, min_decimals=2
            ),
            "twr_percent": _figure(
                year.twr_percent.value, "%", as_of, reason=year.twr_percent.reason, min_decimals=2
            ),
            "etf_percent": {
                symbol: _figure(
                    fig.value, "%", as_of,
                    reason=fig.reason or result.missing.get(symbol), min_decimals=2,
                )
                for symbol, fig in year.etf_percent.items()
            },
        }
        for year in perf.years
    ]

    sales_payload = None
    if perf.sales is not None:
        sales = perf.sales
        sales_payload = {
            "gains": sales.gains,
            "losses": sales.losses,
            "zero": sales.zero,
            "gains_eur": _figure(sales.gains_eur, "EUR", as_of, min_decimals=2),
            "losses_eur": _figure(sales.losses_eur, "EUR", as_of, min_decimals=2),
            "best": [
                {
                    "isin": item.isin,
                    "name": result.names.get(item.isin, item.isin),
                    "realized": _figure(item.realized_eur, "EUR", as_of, min_decimals=2),
                }
                for item in sales.best
            ],
            "weakest": [
                {
                    "isin": item.isin,
                    "name": result.names.get(item.isin, item.isin),
                    "realized": _figure(item.realized_eur, "EUR", as_of, min_decimals=2),
                }
                for item in sales.weakest
            ],
        }

    return {
        "available": True,
        "as_of": as_of,
        "start_day": result.start.isoformat() if result.start is not None else None,
        "start_note": _start_note(result.start) if result.start is not None else None,
        "total": {
            "net_purchases": _figure(
                perf.net_purchases_eur.value, "EUR", as_of,
                reason=perf.net_purchases_eur.reason, min_decimals=2,
            ),
            "value": _figure(
                perf.value_eur.value, "EUR", as_of,
                reason=perf.value_eur.reason, min_decimals=2,
            ),
            "gain": _figure(
                perf.gain_eur.value, "EUR", as_of,
                reason=perf.gain_eur.reason, min_decimals=2,
            ),
            "realized": _figure(
                perf.realized_eur.value, "EUR", as_of,
                reason=perf.realized_eur.reason, min_decimals=2,
            ),
            "open": _figure(
                perf.open_eur.value, "EUR", as_of,
                reason=perf.open_eur.reason, min_decimals=2,
            ),
            "after_tax_gain": _figure(
                perf.after_tax.gain_eur.value, "EUR", as_of,
                reason=perf.after_tax.gain_eur.reason, min_decimals=2,
            ),
            "after_tax_xirr_percent": _figure(
                perf.after_tax.xirr_percent.value, "%", as_of,
                reason=perf.after_tax.xirr_percent.reason, min_decimals=2,
            ),
            "with_dividends_gain": _figure(
                perf.with_dividends.gain_eur.value, "EUR", as_of,
                reason=perf.with_dividends.gain_eur.reason, min_decimals=2,
            ),
            "with_dividends_xirr_percent": _figure(
                perf.with_dividends.xirr_percent.value, "%", as_of,
                reason=perf.with_dividends.xirr_percent.reason, min_decimals=2,
            ),
        },
        "xirr_percent": _figure(
            perf.xirr_percent.value, "%", as_of,
            reason=perf.xirr_percent.reason, min_decimals=2,
        ),
        "twr": {
            "total_percent": _figure(
                perf.twr.total_percent.value, "%", as_of,
                reason=perf.twr.total_percent.reason, min_decimals=2,
            ),
            "annual_percent": _figure(
                perf.twr.annual_percent.value, "%", as_of,
                reason=perf.twr.annual_percent.reason, min_decimals=2,
            ),
        },
        "taxes": _figure(
            perf.taxes_eur.value, "EUR", as_of,
            reason=perf.taxes_eur.reason, min_decimals=2,
        ),
        "missing_tax_entries": [
            {
                "day": entry.day.isoformat(),
                "isin": entry.isin,
                "name": result.names.get(entry.isin, entry.isin),
            }
            for entry in perf.missing_tax_entries
        ],
        "dividends": _figure(
            perf.dividends_eur.value, "EUR", as_of,
            reason=perf.dividends_eur.reason, min_decimals=2,
        ),
        "years": years,
        "comparisons": comparisons,
        "sales": sales_payload,
        "estimated_isins": list(result.estimated),
        "largest_estimated_share_percent": _figure(
            result.largest_estimated_share_percent,
            "%",
            as_of,
            reason=(
                None
                if result.largest_estimated_share_percent is not None
                else "Anteil geschätzter Kursreihen nicht verfügbar."
            ),
            min_decimals=2,
        ),
        "missing": dict(result.missing),
    }


def _risk_payload(result: DepotRisk) -> dict[str, object]:
    """Serialize stored ``DepotRisk`` without weekly return series."""
    risk = result.risk
    as_of = risk.as_of.isoformat()
    volatility = risk.volatility
    return {
        "available": True,
        "as_of": as_of,
        "value": _figure(
            risk.value_eur.value, "EUR", as_of, reason=risk.value_eur.reason, min_decimals=2
        ),
        "top_three_percent": _figure(
            risk.top_three_percent.value, "%", as_of,
            reason=risk.top_three_percent.reason, min_decimals=2,
        ),
        "underlyings": [
            {
                "isin": item.key,
                "name": result.names.get(item.key, item.key),
                "exposure": _figure(item.exposure_eur, "EUR", as_of, min_decimals=2),
                "percent": _figure(item.percent, "%", as_of, min_decimals=2),
            }
            for item in risk.underlyings
        ],
        "categories": [
            {
                "category": item.key or NO_CATEGORY_LABEL,
                "exposure": _figure(item.exposure_eur, "EUR", as_of, min_decimals=2),
                "percent": _figure(item.percent, "%", as_of, min_decimals=2),
            }
            for item in risk.categories
        ],
        "leverage_total": _figure(
            risk.leverage_eur.value, "EUR", as_of, reason=risk.leverage_eur.reason, min_decimals=2
        ),
        "leverage_products": [
            {
                "isin": product.isin,
                "name": result.names.get(product.isin, product.isin),
                "underlying_isin": None if product.underlying == product.isin else product.underlying,
                "underlying_name": (
                    None
                    if product.underlying == product.isin
                    else result.names.get(product.underlying, product.underlying)
                ),
                "value": _figure(
                    product.value_eur, "EUR", as_of, reason=risk.value_eur.reason, min_decimals=2
                ),
                "exposure": _figure(
                    product.exposure_eur.value, "EUR", as_of,
                    reason=product.exposure_eur.reason, min_decimals=2,
                ),
                "move_1pct": _figure(
                    product.move_eur.value, "EUR", as_of,
                    reason=product.move_eur.reason, min_decimals=2,
                ),
            }
            for product in risk.products
        ],
        "leverage_underlyings": [
            {
                "isin": item.underlying,
                "name": result.names.get(item.underlying, item.underlying),
                "exposure": _figure(
                    item.exposure_eur.value, "EUR", as_of,
                    reason=item.exposure_eur.reason, min_decimals=2,
                ),
                "move_1pct": _figure(
                    item.move_eur.value, "EUR", as_of,
                    reason=item.move_eur.reason, min_decimals=2,
                ),
            }
            for item in risk.leverage_underlyings
        ],
        "stress": [
            {
                "rule": case.rule.value,
                "description": _STRESS_RULES[case.rule],
                "affected": [
                    {
                        "key": key,
                        "label": (
                            key if case.rule is StressRule.WORST_CATEGORY
                            else result.names.get(key, key)
                        ),
                    }
                    for key in case.affected
                ],
                "effect": _figure(
                    case.effect_eur.value, "EUR", as_of,
                    reason=case.effect_eur.reason, min_decimals=2,
                ),
                "percent": _figure(
                    case.percent.value, "%", as_of,
                    reason=case.percent.reason, min_decimals=2,
                ),
            }
            for case in risk.stress
        ],
        "volatility": {
            "annual_percent": _figure(
                volatility.percent.value, "%", as_of,
                reason=volatility.percent.reason, min_decimals=2,
            ),
            "benchmark_annual_percent": _figure(
                volatility.benchmark_percent.value, "%", as_of,
                reason=volatility.benchmark_percent.reason, min_decimals=2,
            ),
            "without_leverage_annual_percent": _figure(
                volatility.without_leverage_percent.value, "%", as_of,
                reason=volatility.without_leverage_percent.reason, min_decimals=2,
            ),
            "worst_week_percent": _figure(
                volatility.worst_week_percent.value, "%", as_of,
                reason=volatility.worst_week_percent.reason, min_decimals=2,
            ),
            "worst_week": volatility.worst_week.isoformat() if volatility.worst_week else None,
            "contributions": [
                {
                    "isin": item.underlying,
                    "name": result.names.get(item.underlying, item.underlying),
                    "percent": _figure(
                        item.percent.value, "%", as_of, reason=item.percent.reason, min_decimals=2
                    ),
                }
                for item in volatility.contributions
            ],
        },
        "lots": [
            {
                "isin": lot.isin,
                "name": result.names.get(lot.isin, lot.isin),
                "day": lot.day.isoformat(),
                "quantity": _figure(lot.quantity, "Stück", as_of, min_decimals=0),
                "days": _figure(Decimal(lot.days), "Tage", as_of, min_decimals=0),
                "over_24_months": lot.over_24_months,
            }
            for lot in risk.lots
        ],
        "report_dates": [
            {
                "isin": report.isin,
                "name": result.names.get(report.isin, report.isin),
                "day": report.day.isoformat() if report.day else None,
                "reason": report.reason,
            }
            for report in sorted(
                result.report_dates,
                key=lambda r: (r.day or date.max, result.names.get(r.isin, r.isin)),
            )
        ],
        "leverage_warnings": [
            import_warning_note(warning)
            for warning in result.leverage_warnings
            if warning.source_row is not None or risk.products
        ],
    }


def _parse_iso_date(raw: str | None) -> date | None:
    """Validate and parse an optional ``YYYY-MM-DD`` date parameter."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    if not _ISO_DATE_RE.fullmatch(text):
        raise ToolError(INVALID_DATE_MESSAGE)
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ToolError(INVALID_DATE_MESSAGE) from None


def _parse_kind(raw: str | None) -> TransactionKind | None:
    """Validate and parse an optional German transaction kind name."""
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    kind = _KINDS_BY_NAME.get(text.casefold())
    if kind is None:
        raise ToolError(UNKNOWN_KIND_MESSAGE)
    return kind


def _validate_pagination(page: int, page_size: int) -> None:
    """Validate ``page >= 1`` and ``1 <= page_size <= MAX_PAGE_SIZE``."""
    if type(page) is not int or page < 1:
        raise ToolError(INVALID_PAGE_MESSAGE)
    if type(page_size) is not int or not 1 <= page_size <= MAX_PAGE_SIZE:
        raise ToolError(INVALID_PAGE_SIZE_MESSAGE)


def _transaction_payload(txn: Transaction, name: str) -> dict[str, object]:
    """Serialize one journal ``Transaction`` using the shared answer shape."""
    day_str = txn.day.isoformat()
    return {
        "txn_id": txn.txn_id,
        "day": day_str,
        "isin": txn.isin,
        "name": name,
        "kind": txn.kind.value,
        "quantity": _figure(txn.quantity, "Stück", day_str, min_decimals=0),
        "price": _figure(
            txn.price_eur,
            "EUR",
            day_str,
            reason=None if txn.price_eur is not None else "Kurs nicht erfasst.",
            min_decimals=2,
        ),
        "amount": _figure(
            txn.amount_eur,
            "EUR",
            day_str,
            reason=None if txn.amount_eur is not None else "Betrag nicht erfasst.",
            min_decimals=2,
        ),
        "tax": _figure(
            txn.tax_eur,
            "EUR",
            day_str,
            reason=None if txn.tax_eur is not None else "Steuer nicht erfasst.",
            min_decimals=2,
        ),
        "reference_txn_id": txn.reference,
    }


def _journal_unavailable(reason: str, *, code: str | None = None) -> dict[str, object]:
    """Return a consistent unavailable response when the Sheet journal cannot be read."""
    return {
        "available": False,
        "as_of": None,
        "reason": reason,
        "code": code,
        "ambiguous": False,
        "candidates": [],
        "page": 1,
        "page_size": DEFAULT_PAGE_SIZE,
        "total_count": 0,
        "has_more": False,
        "next_page": None,
        "transactions": [],
        "warnings": [],
    }


def transactions_payload(
    result: JournalReadResult,
    *,
    isin: str | None = None,
    name: str | None = None,
    kind: str | None = None,
    from_date: str | None = None,
    to_date: str | None = None,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    source_label: str = "Sheet",
) -> dict[str, object]:
    """Filter, order (newest first) and paginate bookings from a ``JournalReadResult``.

    :param result: Read result from the selected journal reader or demo fixture.
    :param isin: Optional exact ISIN filter.
    :param name: Optional name/ticker/ISIN substring filter; returns candidates when ambiguous.
    :param kind: Optional German transaction kind (e.g. ``Kauf``, ``Verkauf``).
    :param from_date: Optional inclusive ISO start date ``YYYY-MM-DD``.
    :param to_date: Optional inclusive ISO end date ``YYYY-MM-DD``.
    :param page: 1-based page number.
    :param page_size: Rows per page (default 50, maximum 100).
    :param source_label: German display name of the selected journal source.
    :return: JSON-ready paginated booking list.
    :raises ToolError: With a German message on invalid filter or pagination inputs.
    """
    _validate_pagination(page, page_size)
    parsed_kind = _parse_kind(kind)
    start = _parse_iso_date(from_date)
    end = _parse_iso_date(to_date)
    if start is not None and end is not None and start > end:
        raise ToolError(INVALID_RANGE_MESSAGE)

    if result.snapshot.status is SnapshotStatus.FAILED or result.tables is None:
        code = result.snapshot.warnings[0].code if result.snapshot.warnings else None
        return _journal_unavailable(journal_unavailable_message(source_label), code=code)

    tables = result.tables
    by_isin = {inst.isin: inst for inst in tables.instruments}
    names = {inst.isin: inst.name for inst in tables.instruments}
    catalog_isins = dict.fromkeys((*names.keys(), *(t.isin for t in tables.transactions)))
    catalog = [
        {
            "isin": code,
            "name": names.get(code, code),
            "ticker": by_isin[code].display_ticker if code in by_isin else None,
        }
        for code in catalog_isins
    ]

    ambiguous = False
    candidates: list[dict[str, str | None]] = []
    reason: str | None = None
    target_isin: str | None = isin.strip().upper() if isin and isin.strip() else None

    if target_isin is None and name is not None and name.strip():
        matches = _resolve_candidates(name, catalog)
        if len(matches) > 1:
            ambiguous = True
            candidates = matches
            reason = AMBIGUOUS_NAME_REASON
            filtered: list[Transaction] = []
        elif len(matches) == 1:
            target_isin = (matches[0]["isin"] or "").upper() or None
            filtered = list(tables.transactions)
        else:
            filtered = []
    else:
        filtered = list(tables.transactions)

    if not ambiguous:
        if target_isin is not None:
            filtered = [txn for txn in filtered if txn.isin.upper() == target_isin]
        elif name is not None and name.strip():
            # Name matched zero instruments.
            filtered = []
        if parsed_kind is not None:
            filtered = [txn for txn in filtered if txn.kind is parsed_kind]
        if start is not None:
            filtered = [txn for txn in filtered if txn.day >= start]
        if end is not None:
            filtered = [txn for txn in filtered if txn.day <= end]
        filtered.sort(key=lambda txn: (txn.day, txn.txn_id), reverse=True)

    total = len(filtered)
    offset = (page - 1) * page_size
    page_rows = filtered[offset : offset + page_size]
    has_more = offset + len(page_rows) < total
    warnings = [
        import_warning_note(warning)
        for warning in tables.warnings
        if warning.field == "transaktionen"
    ]
    return {
        "available": True,
        "as_of": result.snapshot.attempted_at.isoformat(),
        "reason": reason,
        "ambiguous": ambiguous,
        "candidates": candidates,
        "page": page,
        "page_size": page_size,
        "total_count": total,
        "has_more": has_more,
        "next_page": page + 1 if has_more else None,
        "transactions": [
            _transaction_payload(txn, names.get(txn.isin, txn.isin)) for txn in page_rows
        ],
        "warnings": warnings,
    }


class CachedJournalReader:
    """Cache successful journal reads for at most 60 seconds; never cache failures."""

    def __init__(
        self,
        read_fn: Callable[[datetime], JournalReadResult],
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        ttl_seconds: float = JOURNAL_CACHE_TTL_SECONDS,
    ) -> None:
        """Create a bounded cache around ``read_fn``.

        :param read_fn: Callable fetching a ``JournalReadResult`` for ``attempted_at``.
        :param clock: Reference clock returning timezone-aware ``datetime`` values.
        :param ttl_seconds: Cache lifetime in ``(0, 60]`` seconds.
        """
        if not 0 < ttl_seconds <= JOURNAL_CACHE_TTL_SECONDS:
            raise ValueError(f"ttl_seconds must be in (0, {JOURNAL_CACHE_TTL_SECONDS}]")
        self._read_fn = read_fn
        self._clock = clock
        self._ttl = timedelta(seconds=ttl_seconds)
        self._lock = threading.Lock()
        self._cached: tuple[datetime, JournalReadResult] | None = None

    def read(self) -> JournalReadResult:
        """Return a cached successful read within TTL, or fetch a fresh one."""
        now = self._clock()
        with self._lock:
            if (
                self._cached is not None
                and self._cached[0] <= now < self._cached[0] + self._ttl
            ):
                return self._cached[1]
        result = self._read_fn(now)
        if result.snapshot.status is not SnapshotStatus.FAILED and result.tables is not None:
            with self._lock:
                # Avoid letting a slower older read overwrite a newer cached snapshot.
                if self._cached is None or now >= self._cached[0]:
                    self._cached = (now, result)
        return result


def read_depot(
    coordinator: SnapshotCoordinator,
    lock: threading.Lock,
    *,
    isin: str | None = None,
    name: str | None = None,
) -> dict[str, object]:
    """Read and serialize Depot holdings from a pinned snapshot version."""
    with lock:
        banner = coordinator.status(pin=True)
        if not banner.available:
            return {"available": False, "as_of": None, "reason": banner.message}
        bundle = coordinator.load()
    return _depot_payload(
        bundle,
        daily_at=banner.daily_at.isoformat() if banner.daily_at else None,
        live_at=banner.live_at.isoformat() if banner.live_at else None,
        isin=isin,
        name=name,
    )


def read_performance(
    coordinator: SnapshotCoordinator,
    lock: threading.Lock,
) -> dict[str, object]:
    """Read and serialize stored performance figures from a pinned snapshot version."""
    with lock:
        banner = coordinator.status(pin=True)
        if not banner.available:
            return {"available": False, "as_of": None, "reason": banner.message}
        try:
            result = coordinator.depot_performance()
        except SnapshotError as exc:
            return {"available": False, "as_of": None, "reason": str(exc)}
    if result is None:
        return {"available": False, "as_of": None, "reason": NOT_CALCULATED_MESSAGE}
    return _performance_payload(result)


def read_risk(
    coordinator: SnapshotCoordinator,
    lock: threading.Lock,
) -> dict[str, object]:
    """Read and serialize stored risk figures from a pinned snapshot version."""
    with lock:
        banner = coordinator.status(pin=True)
        if not banner.available:
            return {"available": False, "as_of": None, "reason": banner.message}
        try:
            result = coordinator.depot_risk()
        except SnapshotError as exc:
            return {"available": False, "as_of": None, "reason": str(exc)}
    if result is None:
        return {"available": False, "as_of": None, "reason": RISK_NOT_CALCULATED_MESSAGE}
    return _risk_payload(result)
