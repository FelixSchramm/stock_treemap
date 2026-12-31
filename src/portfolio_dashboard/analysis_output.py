"""Output contract and validator for the LLM stock analysis (#154).

Standard library only, so the Raspberry Pi worker can check an answer without the
app's dependencies. ``validate_output(output, bundle)`` returns findings; every
finding except ``web_sourced_number`` rejects the answer. The contract and all
rules are described in ``docs/ADHOC_ANALYSIS.md`` and
``skills/stock-analysis/SKILL.md``.
"""

import re
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

LEGACY_SCHEMA_VERSION = 1
SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = (LEGACY_SCHEMA_VERSION, SCHEMA_VERSION)
LEGACY_TEXT_SECTIONS = ("summary", "business_model", "risks", "plausibility", "events")
TEXT_SECTIONS = ("summary", "business_model", "opportunities", "risks", "plausibility", "events")
DRIVER_SECTION = "scenario_drivers"
SCENARIOS = ("cautious", "base", "optimistic")
FORECAST_YEARS = 5
SERIES_DRIVERS = ("revenue_growth", "ebit_margin")
SCALAR_DRIVERS = (
    "tax_rate",
    "da_pct_revenue",
    "capex_pct_revenue",
    "nwc_pct_revenue_change",
    "wacc",
    "terminal_growth",
    "sustainable_roic",
)
# Allowed values as fractions. WACC, growth and margins come from the issue; the
# others mirror the DCF input contract (tax rate in [0, 1), nonnegative D&A and
# capex, revenue cannot fall by 100 % or more).
DRIVER_BOUNDS = {
    "wacc": lambda value: 0.04 <= value <= 0.20,
    "terminal_growth": lambda value: value >= 0,
    "ebit_margin": lambda value: -1 <= value <= 1,
    "tax_rate": lambda value: 0 <= value < 1,
    "da_pct_revenue": lambda value: value >= 0,
    "capex_pct_revenue": lambda value: value >= 0,
    "revenue_growth": lambda value: value > -1,
}
NUMBER_TOLERANCE = 0.005  # Relative to the cited fact value.
WEB_SOURCED_NUMBER = "web_sourced_number"  # Accepted: the number is backed by a URL.

_SPACE = "[ \u00a0\u202f]"
_MONTHS = (
    "Januar|Februar|März|Maerz|April|Mai|Juni|Juli|August|September|Oktober|"
    "November|Dezember|January|February|March|May|June|July|October|December|"
    "Jan|Feb|Mär|Mar|Apr|Jun|Jul|Aug|Sept|Sep|Okt|Oct|Nov|Dez|Dec"
)
_DATES = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b"  # 2025-12-31
    r"|\b\d{1,2}[./]\d{1,2}[./]\d{2,4}\b"  # 31.12.2025, 12/31/2025
    rf"|\b\d{{1,2}}\.?{_SPACE}(?:{_MONTHS})\b"  # 31. Dezember, 31 December
    rf"|\b(?:{_MONTHS})\.?{_SPACE}\d{{1,2}},{_SPACE}\d{{4}}\b"  # December 31, 2025
)
_TOKEN = re.compile(r"\d+(?:[.,]\d+)*")
_SCALES = {
    "k": 1e3, "tsd": 1e3, "tausend": 1e3, "thousand": 1e3,
    "m": 1e6, "mn": 1e6, "mio": 1e6, "million": 1e6, "millions": 1e6,
    "millionen": 1e6,
    "bn": 1e9, "mrd": 1e9, "milliarde": 1e9, "milliarden": 1e9, "billion": 1e9,
    "billions": 1e9,
    "tn": 1e12, "bio": 1e12, "billionen": 1e12, "trillion": 1e12, "trillions": 1e12,
    "x": 1.0,
}
_SPACED_SCALES = {k: v for k, v in _SCALES.items() if k not in {"k", "m", "x"}}
_PERCENT_WORDS = {"prozent", "percent"}
_RANGE = re.compile(rf"^{_SPACE}?[-–—]{_SPACE}?$|^{_SPACE}(?:bis|to){_SPACE}$")


@dataclass(frozen=True, slots=True)
class Finding:
    """One rule violation or note; ``path`` points into the output."""

    code: str
    path: str
    detail: str = ""

    @property
    def blocking(self) -> bool:
        """:return: False only for the accepted ``web_sourced_number`` note."""
        return self.code != WEB_SOURCED_NUMBER


@dataclass(frozen=True, slots=True)
class _Token:
    text: str
    start: int
    end: int
    excluded: bool  # Glued to letters or an SEC item number.
    percent: bool = False
    factor: float | None = None  # Scale word; None without one.


def _is_number(value: object) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        # False for NaN, infinity and integers beyond float range.
        and abs(value) <= sys.float_info.max
    )


def _grouped(groups: list[str]) -> bool:
    """:return: True for thousands groups such as ``1``, ``234``, ``567``."""
    return (
        1 <= len(groups[0]) <= 3
        and not groups[0].startswith("0")
        and all(len(group) == 3 for group in groups[1:])
    )


def _readings(token: str) -> set[float]:
    """German and English readings of a digit token; empty if malformed.

    ``1.234`` and ``1,234`` are ambiguous (thousands or decimals) and give both.
    """
    separators = {c for c in token if c in ".,"}
    groups = re.split(r"[.,]", token)
    if not separators:
        return {float(token)}
    if len(separators) == 2:
        decimal = token[max(token.rfind("."), token.rfind(","))]
        integer, _, fraction = token.rpartition(decimal)
        thousands = integer.split("," if decimal == "." else ".")
        if decimal in integer or not _grouped(thousands):
            return set()
        return {float("".join(thousands) + "." + fraction)}
    if len(groups) > 2:
        return {float("".join(groups))} if _grouped(groups) else set()
    readings = {float(".".join(groups))}
    if len(groups[1]) == 3 and _grouped(groups):
        readings.add(float("".join(groups)))
    return readings


def _tokens(text: str) -> list[_Token]:
    """Digit tokens with their suffix; dates are masked first."""
    text = _DATES.sub(lambda match: " " * len(match.group()), text)
    tokens = []
    for match in _TOKEN.finditer(text):
        start, end = match.span()
        # A few characters suffice ("Items ", " Milliarden"); copying the whole text
        # for every number would take quadratic time.
        before, rest = text[max(0, start - 8):start], text[end:end + 16]
        excluded = bool(
            (before and (before[-1].isalnum() or before[-1] == "_"))
            or re.search(r"[A-Za-z]-$", before)  # S-1, COVID-19
            or re.search(r"\bItems?" + _SPACE + "$", before, re.IGNORECASE)
        )
        percent, factor = False, None
        glued = re.match(r"[A-Za-z]+", rest)
        spaced = re.match(rf"(?:{_SPACE}|-)?([A-Za-zÄÖÜäöü]+)", rest)
        if glued:
            factor = _SCALES.get(glued.group().lower())
            excluded = excluded or factor is None  # 1st, 5G, 2026e
        elif re.match(_SPACE + "?%", rest):
            percent = True
        elif spaced:
            word = spaced.group(1).lower()
            percent = word in _PERCENT_WORDS
            factor = _SPACED_SCALES.get(word)
        # A hyphen joins a name (10-K, 52-Wochen-Hoch), but an amount stays an
        # amount (40-Milliarden-Programm, 30-Prozent-Anteil).
        if re.match(r"-[A-Za-z]", rest) and not percent and factor is None:
            excluded = True
        tokens.append(_Token(match.group(), start, end, excluded, percent, factor))
    # In a range such as "8–12 %" the first number takes the suffix of the second.
    for index in range(len(tokens) - 2, -1, -1):
        token, following = tokens[index], tokens[index + 1]
        if (
            not token.percent
            and token.factor is None
            and _RANGE.match(text[token.end:following.start])
        ):
            tokens[index] = _Token(
                token.text, token.start, token.end, token.excluded,
                following.percent, following.factor,
            )
    return tokens


def extract_numbers(text: str) -> Iterator[tuple[str, set[float]]]:
    """Yield each number of a statement text with its possible values.

    Years 1900 to 2100, dates and tokens glued to letters (``10-K``, ``Q3``,
    ``FY2025``) or following ``Item`` are not numbers, unless a hyphen joins a
    scale or percent word (``40-Milliarden``). Signs are ignored.

    :param text: statement text in German or English number format.
    :return: pairs of the token text and its candidate values.
    """
    for token in _tokens(text):
        if token.excluded:
            continue
        plain = not token.percent and token.factor is None
        if plain and token.text.isdigit() and 1900 <= float(token.text) <= 2100:
            continue
        values = _readings(token.text)
        if token.percent:
            # "12,3 %" may cite a fraction (0.123) or a value in percent (12.3).
            values |= {value / 100 for value in values}
        if token.factor is not None:
            values = {value * token.factor for value in values}
        yield token.text, values


def _matches(values: set[float], facts: set[float]) -> bool:
    return any(
        abs(value - abs(fact)) <= NUMBER_TOLERANCE * abs(fact)
        for value in values
        for fact in facts
    )


def _check_numbers(
    text: str, facts: list[float], url_backed: bool, path: str, findings: list
) -> None:
    # One citation repeated thousands of times would cost numbers x citations steps.
    distinct = set(facts)
    for token, values in extract_numbers(text):
        if not _matches(values, distinct):
            code = WEB_SOURCED_NUMBER if url_backed else "unverified_number"
            findings.append(Finding(code, path, token))


def _statement(
    statement: object,
    path: str,
    facts: Mapping[str, Mapping],
    findings: list,
    own: tuple[float, ...] = (),
) -> tuple[list[float], bool] | None:
    """Check citations and numbers of one statement.

    :param own: further allowed numbers (a scenario's own driver values).
    :return: cited numbers and whether a valid URL backs the statement, or None
        if the statement is malformed.
    """
    if (
        not isinstance(statement, dict)
        or not isinstance(statement.get("text"), str)
        or not statement["text"].strip()
    ):
        findings.append(Finding("invalid_statement", path, "text is required"))
        return None
    fact_ids, urls = statement.get("fact_ids", []), statement.get("urls", [])
    if not all(
        isinstance(items, list) and all(isinstance(i, str) for i in items)
        for items in (fact_ids, urls)
    ):
        findings.append(Finding("invalid_statement", path, "fact_ids/urls: lists of text"))
        return None
    if not fact_ids and not urls:
        findings.append(Finding("uncited_statement", path))
    values = list(own)
    for fact_id in fact_ids:
        fact = facts.get(fact_id)
        if fact is None:
            findings.append(Finding("unknown_fact_id", path, fact_id))
        elif _is_number(fact.get("value")):
            values.append(fact["value"])
    secure = False
    for url in urls:
        try:
            parts = urlsplit(url)
        except ValueError:  # e.g. an unclosed bracket in the host
            findings.append(Finding("invalid_url", path, url))
            continue
        if parts.scheme == "https" and parts.hostname:
            secure = True
        else:
            code = "insecure_url" if parts.scheme == "http" else "invalid_url"
            findings.append(Finding(code, path, url))
    _check_numbers(statement["text"], values, secure, path, findings)
    return values, secure


def _drivers(
    proposal: object, path: str, facts: Mapping[str, Mapping], findings: list
) -> None:
    """Check one scenario's driver set, its bounds and its rationale."""
    if not isinstance(proposal, dict):
        findings.append(Finding("missing_scenario", path))
        return
    values = {}
    for name in SERIES_DRIVERS + SCALAR_DRIVERS:
        value = proposal.get(name)
        series = name in SERIES_DRIVERS
        if name not in proposal:
            findings.append(Finding("missing_driver", f"{path}.{name}"))
        elif (
            series
            and isinstance(value, list)
            and len(value) == FORECAST_YEARS
            and all(_is_number(v) for v in value)
        ) or (not series and _is_number(value)):
            values[name] = value
        else:
            detail = f"{FORECAST_YEARS} numbers" if series else "number"
            findings.append(Finding("invalid_driver", f"{path}.{name}", detail))
    for name, value in values.items():
        if name in DRIVER_BOUNDS and not all(
            map(DRIVER_BOUNDS[name], value if isinstance(value, list) else [value])
        ):
            findings.append(
                Finding(f"driver_out_of_bounds_{name}", f"{path}.{name}", str(value))
            )
    growth = values.get("terminal_growth")
    if growth is not None and "wacc" in values and growth >= values["wacc"]:
        findings.append(Finding("growth_not_below_wacc", f"{path}.terminal_growth"))
    roic = values.get("sustainable_roic")
    if growth is not None and roic is not None and roic <= growth:
        findings.append(Finding("roic_not_above_growth", f"{path}.sustainable_roic"))
    reason = proposal.get("investment_phase_reason")
    if "investment_phase_reason" not in proposal:
        findings.append(Finding("missing_driver", f"{path}.investment_phase_reason"))
    elif reason is not None and (not isinstance(reason, str) or not reason.strip()):
        findings.append(
            Finding("invalid_driver", f"{path}.investment_phase_reason", "null or text")
        )
    # The rationale may repeat the scenario's own proposed values.
    own = tuple(
        v for value in values.values() for v in (value if isinstance(value, list) else [value])
    )
    checked = _statement(
        proposal.get("rationale"), f"{path}.rationale", facts, findings, own
    )
    if checked is not None and isinstance(reason, str):
        _check_numbers(reason, *checked, f"{path}.investment_phase_reason", findings)


def fact_index(bundle: Mapping) -> dict[str, Mapping]:
    """:return: every fact of a bundle by its id."""
    return {
        fact["id"]: fact for facts in bundle["sections"].values() for fact in facts
    }


def validate_output(output: object, bundle: Mapping) -> tuple[Finding, ...]:
    """Check an LLM answer against the contract and the fact bundle.

    :param output: parsed JSON answer of the LLM.
    :param bundle: the fact bundle the LLM received (``analysis_bundle``).
    :return: findings in document order; the answer is valid if none blocks.
    """
    if not isinstance(output, dict):
        return (Finding("invalid_output", "", "JSON object required"),)
    findings: list[Finding] = []
    version = output.get("schema_version")
    supported = type(version) is int and version in SUPPORTED_SCHEMA_VERSIONS
    if not supported:
        findings.append(Finding("unsupported_schema_version", "schema_version"))
    facts = fact_index(bundle)
    required_sections = (
        LEGACY_TEXT_SECTIONS if type(version) is int and version == LEGACY_SCHEMA_VERSION else TEXT_SECTIONS
    )
    sections_to_check = (
        TEXT_SECTIONS
        if required_sections is LEGACY_TEXT_SECTIONS and "opportunities" in output
        else required_sections
    )
    for section in sections_to_check:
        if section not in output:
            findings.append(Finding("missing_section", section))
        elif not isinstance(output[section], list):
            findings.append(Finding("invalid_section", section, "list of statements"))
        else:
            for index, statement in enumerate(output[section]):
                _statement(statement, f"{section}[{index}]", facts, findings)
    drivers = output.get(DRIVER_SECTION)
    if DRIVER_SECTION not in output:
        findings.append(Finding("missing_section", DRIVER_SECTION))
    elif not isinstance(drivers, dict):
        findings.append(Finding("invalid_section", DRIVER_SECTION, "object per scenario"))
    else:
        for scenario in SCENARIOS:
            _drivers(drivers.get(scenario), f"{DRIVER_SECTION}.{scenario}", facts, findings)
    return tuple(findings)


__all__ = [
    "LEGACY_SCHEMA_VERSION",
    "SCHEMA_VERSION",
    "TEXT_SECTIONS",
    "Finding",
    "extract_numbers",
    "fact_index",
    "validate_output",
]
