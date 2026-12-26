"""View model of Depot › Risiko for ``GET /api/depot/risk`` (#365, ADR 0017).

Pure functions: the stored ``DepotRisk`` in, a JSON-ready mapping out; no risk figure is
calculated here. Figures are value cells ``{display, value, tone}`` as in ``views/depot.py``,
tables are rows of cells, and a list is rows ``{name, cells, bar, mark, detail}``: ``bar`` is
the filled share of the width in percent or None, ``mark`` is what the row is marked with in
words. The browser only draws.
"""

from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from portfolio_dashboard.performance import Figure
from portfolio_dashboard.portfolio_risk import DepotRisk, Risk, StressCase, StressRule
from portfolio_dashboard.treemap import (
    NO_CATEGORY_LABEL,
    NOT_AVAILABLE,
    _format_quantity,
    format_eur,
    format_percent,
    import_warning_note,
)
from portfolio_dashboard.web.views.depot import _cell, _kpi
from portfolio_dashboard.web.views.depot_performance import (
    _day,
    _money,
    _percent,
    _table,
)

NOT_CALCULATED_MESSAGE = "Risiko noch nicht berechnet, nächster Tageslauf."
NO_LEVERAGE_MESSAGE = "Keine Hebelprodukte im Depot."
_STRESS_RULES = {
    StressRule.LARGEST_UNDERLYINGS: "Die zwei größten Basiswerte fallen um 20 %.",
    StressRule.WORST_CATEGORY: "Die Kategorie mit dem größten Verlust fällt um 25 %.",
    StressRule.MOST_VOLATILE: "Die schwankungsstärkste Position verliert die Hälfte ihres Werts.",
    StressRule.LARGEST_LEVERAGE: (
        "Der Basiswert mit dem größten Kursrisiko aus Hebelprodukten fällt um 20 %."
    ),
    StressRule.LEVERAGE_LOST: "Alle Hebelprodukte verlieren ihren ganzen Wert.",
}


def _name(result: DepotRisk, isin: str) -> str:
    """Name an ISIN; one without a row in the Sheet names itself."""
    return result.names.get(isin, isin)


def _share(figure: Figure) -> dict[str, object]:
    """Build the value cell of a percentage that is neither a gain nor a loss."""
    return _cell(format_percent(figure.value).lstrip("+"), figure.value, reason=figure.reason)


def _missing(reason: str | None, otherwise: str) -> str:
    """Say why a list is empty: its figures are unknown, or there is nothing to list."""
    return f"{NOT_AVAILABLE}: {reason}" if reason else otherwise


def _journal_reason(risk: Risk) -> str | None:
    """Return why the journal supports no list at all, None for a sound one.

    Without products the exposure of a sound journal is a true 0, so only a faulty one has a reason.
    """
    return None if risk.products else risk.leverage_eur.reason


def _kpis(result: DepotRisk) -> list[dict[str, object]]:
    """Build the key figures; the two volatilities stand side by side below the first one."""
    risk = result.risk
    volatility = risk.volatility
    week = volatility.worst_week
    return [
        _kpi(
            "Drei größte Basiswerte", _share(risk.top_three_percent),
            "Anteil am Depotwert, Aktie plus Kursrisiko der Hebelprodukte",
            term="begriff-basiswerte",
        ),
        _kpi("Schwankung pro Jahr, Depot", _share(volatility.percent), term="begriff-schwankung"),
        _kpi(
            "Schwankung pro Jahr, MSCI World", _share(volatility.benchmark_percent),
            term="begriff-schwankung",
        ),
        _kpi(
            "Schwankung ohne Hebelprodukte", _share(volatility.without_leverage_percent),
            "Hebelprodukte wie Geld gerechnet", term="begriff-schwankung-ohne-hebel",
        ),
        _kpi(
            "Schwächste Woche", _percent(volatility.worst_week_percent),
            None if week is None else f"Woche bis {_day(week)}", term="begriff-schwaechste-woche",
        ),
        _kpi(
            "Kursrisiko der Hebelprodukte", _money(risk.leverage_eur),
            "netto; negativ heißt, sie gewinnen bei fallenden Kursen",
            term="begriff-kursrisiko-hebel",
        ),
    ]


def _row(
    name: str, cells: list[dict[str, object]], *, bar: float | None = None,
    mark: str | None = None, detail: str | None = None,
) -> dict[str, object]:
    """Describe one row of a list; see the module docstring."""
    return {"name": name, "cells": cells, "bar": bar, "mark": mark, "detail": detail}


def _bar_rows(
    entries: Sequence[tuple[str, Figure, list[dict[str, object]]]], mark: str,
) -> list[dict[str, object]]:
    """Build the rows of a bar list on one scale, on which 100 % fills the width.

    :param entries: Name, percentage that sizes the bar and value cells of each row.
    :param mark: Words for a negative percentage, so it does not rely on colour or the sign.
    :return: Rows in the given order; a row without a percentage has no bar.
    """
    full = max(
        (abs(percent.value) for _, percent, _ in entries if percent.value is not None),
        default=Decimal(0),
    )
    full = max(full, Decimal(100))
    return [
        _row(
            name, cells,
            bar=None if percent.value is None else float(abs(percent.value) / full * 100),
            mark=mark if percent.value is not None and percent.value < 0 else None,
        )
        for name, percent, cells in entries
    ]


def _concentration(result: DepotRisk) -> list[dict[str, object]]:
    """Build the bar lists by underlying and by category."""
    risk = result.risk
    lists = []
    for title, entries in (
        ("Je Basiswert", [(_name(result, c.key), c) for c in risk.underlyings]),
        ("Je Kategorie", [(c.key or NO_CATEGORY_LABEL, c) for c in risk.categories]),
    ):
        rows = [
            (name, Figure(c.percent), [_share(Figure(c.percent)), _money(Figure(c.exposure_eur))])
            for name, c in entries
        ]
        lists.append({
            "title": title,
            "rows": _bar_rows(rows, "netto short"),
            "empty": _missing(risk.value_eur.reason, "Keine Positionen."),
        })
    return lists


def _leverage(result: DepotRisk) -> dict[str, object]:
    """Build the leverage products and the notes on the tab Derivate."""
    risk = result.risk
    rows = [
        [
            _cell(_name(result, product.isin)),
            # ``underlying`` is the product itself if the Sheet names none.
            _cell(
                "nicht angegeben" if product.underlying == product.isin
                else _name(result, product.underlying)),
            _money(Figure(product.value_eur), reason=risk.value_eur.reason),
            _money(product.exposure_eur),
            _money(product.move_eur, signed=True),
        ]
        for product in risk.products
    ]
    return {
        "table": _table(
            "Hebelprodukte",
            ("Produkt", "Basiswert", "Wert", "Kursrisiko", "Bei +1 % im Basiswert"),
            rows,
            _missing(_journal_reason(risk), NO_LEVERAGE_MESSAGE),
            terms={
                "Kursrisiko": "begriff-kursrisiko-hebel",
                "Bei +1 % im Basiswert": "begriff-plus-ein-prozent",
            },
        ),
        "notes": [
            # A note without a row concerns the whole tab, which only matters with products.
            import_warning_note(warning) for warning in result.leverage_warnings
            if warning.source_row is not None or risk.products
        ],
    }


def _affected(result: DepotRisk, case: StressCase) -> str | None:
    """Name what the rule of a stress case picked; None if only its reason can be shown."""
    if case.affected:
        names = (
            case.affected if case.rule is StressRule.WORST_CATEGORY
            else (_name(result, isin) for isin in case.affected)
        )
        return f"Betroffen: {', '.join(names)}"
    return None if case.effect_eur.value is None else "Betroffen: keine Position"


def _stress(result: DepotRisk) -> list[dict[str, object]]:
    """Build the stress cases with their rule in words; without a figure one "n. v." says why."""
    return [
        {
            "label": _STRESS_RULES[case.rule],
            "figures": [_money(case.effect_eur, signed=True)]
            + ([] if case.effect_eur.value is None else [_percent(case.percent)]),
            "affected": _affected(result, case),
        }
        for case in result.risk.stress
    ]


def _contributions(result: DepotRisk) -> dict[str, object]:
    """Build the bar list of the risk contribution per underlying."""
    volatility = result.risk.volatility
    rows = [
        (_name(result, one.underlying), one.percent, [_share(one.percent)])
        for one in volatility.contributions
    ]
    return {
        "rows": _bar_rows(rows, "dämpft"),
        "empty": _missing(volatility.percent.reason, "Keine Basiswerte."),
    }


def _holdings(result: DepotRisk) -> dict[str, object]:
    """Build the remaining purchases, oldest first, as stored; a list, so the mark stays in view."""
    risk = result.risk
    return {
        "rows": [
            _row(
                _name(result, lot.isin),
                [_cell(f"{_format_quantity(Decimal(lot.days))} {'Tag' if lot.days == 1 else 'Tage'}")],
                mark="über 24 Monate" if lot.over_24_months else None,
                detail=f"{_format_quantity(lot.quantity)} Stück, gekauft am {_day(lot.day)}",
            )
            for lot in risk.lots
        ],
        "empty": _missing(_journal_reason(risk), "Keine offenen Käufe."),
    }


def _reports(result: DepotRisk) -> dict[str, object]:
    """Build the next report date per open stock, the soonest first and unknown ones last."""
    entries = sorted(
        result.report_dates,
        key=lambda r: (r.day or date.max, _name(result, r.isin)))
    return _table(
        "Nächste Quartalszahlen", ("Aktie", "Termin"),
        [
            [
                _cell(_name(result, report.isin)),
                _cell(
                    NOT_AVAILABLE if report.day is None else _day(report.day),
                    reason=report.reason),
            ]
            for report in entries
        ],
        _missing(_journal_reason(result.risk), "Keine offenen Aktien."),
    )


def _notes(result: DepotRisk) -> list[str]:
    """Say what the figures are, what they refer to and what they are not."""
    value = result.risk.value_eur
    total = (
        f"{NOT_AVAILABLE}: {value.reason}" if value.value is None
        else format_eur(value.value))
    return [
        "Alle Zahlen sind lineare Näherungen mit den heutigen Gewichten. Die Rückschläge "
        "überschneiden sich und dürfen nicht addiert werden. Nichts davon ist eine Anlageberatung.",
        f"Stand {_day(result.risk.as_of)} aus dem letzten Lauf des Backends. Die Prozente "
        f"beziehen sich auf diesen Depotwert: {total}. Er kann vom Bestand abweichen.",
    ]


def risk_view(result: DepotRisk) -> dict[str, object]:
    """Build everything Depot › Risiko shows.

    :param result: Stored risk of the snapshot.
    :return: JSON-ready view model.
    """
    return {
        "available": True,
        "kpis": _kpis(result),
        "notes": _notes(result),
        "concentration": _concentration(result),
        "leverage": _leverage(result),
        "stress": _stress(result),
        "contributions": _contributions(result),
        "holdings": _holdings(result),
        "reports": _reports(result),
    }
