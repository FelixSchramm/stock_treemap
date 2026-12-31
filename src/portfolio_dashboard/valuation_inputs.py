"""Pure numeric input parsing and round-trip formatting for DCF forms (#474).

The module uses only the Python standard library so callers and tests can import
it without loading an app, store, or provider. Units follow the editor labels:
money in millions of the reporting currency, share counts in millions of shares,
and rates in percent. Validation messages are German and never echo entered text.
"""

import re
from decimal import Decimal

UNIT = Decimal(1_000_000)
MAX_INPUT = Decimal(10) ** 12
MAX_FRACTION_DIGITS = 12
NUMBER_HELP = (
    "Keine gültige Zahl. Erlaubt sind Ziffern mit Dezimalkomma oder -punkt, ohne "
    "Tausendertrennzeichen und ohne Einheit, z. B. 12,5."
)
_NUMBER = re.compile(r"[+-]?[0-9]+(?:[.,][0-9]+)?")


class InputError(ValueError):
    """German explanation for one field; it never contains the entered text."""


def parse_number(text: str | None) -> Decimal:
    """Parse a finite decimal from German or plain notation without exponents or units.

    :param text: Raw user input text, or ``None``.
    :return: Parsed finite ``Decimal``.
    :raises InputError: If the text is blank, malformed, too large, or too precise.
    """
    raw = (text or "").strip()
    if not raw:
        raise InputError("Bitte einen Wert eingeben.")
    if not _NUMBER.fullmatch(raw):
        raise InputError(NUMBER_HELP)
    value = Decimal(raw.replace(",", "."))
    if abs(value) > MAX_INPUT:
        raise InputError("Der Wert ist zu groß.")
    if -value.as_tuple().exponent > MAX_FRACTION_DIGITS:
        raise InputError(f"Höchstens {MAX_FRACTION_DIGITS} Nachkommastellen.")
    return value


def parse_percent(text: str | None) -> Decimal:
    """Parse a percent input (``12,5`` or ``12,5 %``) as a fraction (``0.125``).

    :param text: Raw percentage text with optional trailing ``%``, or ``None``.
    :return: Fraction as ``Decimal``.
    """
    raw = (text or "").strip()
    if raw.endswith("%"):
        raw = raw[:-1].strip()
    return parse_number(raw) / 100


def parse_money(text: str | None) -> Decimal:
    """Parse an amount in millions as major units of the reporting currency.

    :param text: Raw amount text in millions, or ``None``.
    :return: Amount in major units as ``Decimal``.
    """
    return parse_number(text) * UNIT


def to_input(value: Decimal) -> str:
    """Format a decimal as plain German input text without exponent or trailing zeros.

    :param value: Numeric value to format.
    :return: Plain input string with a decimal comma.
    """
    return format(value.normalize(), "f").replace(".", ",")


def money_input(value: Decimal | None) -> str:
    """Format major currency units as millions input text, or empty string if missing.

    :param value: Amount in major units, or ``None``.
    :return: Input text in millions, or ``""`` for ``None``.
    """
    return "" if value is None else to_input(value / UNIT)


def money_input_rounded(value: Decimal) -> str:
    """Format a generated amount as input text accepted by ``parse_number``.

    :param value: Amount in major units (may have recurring decimals after division).
    :return: Input text in millions rounded to ``MAX_FRACTION_DIGITS``.
    """
    return to_input((value / UNIT).quantize(Decimal(1).scaleb(-MAX_FRACTION_DIGITS)))


def percent_input(value: Decimal | None) -> str:
    """Format a fraction as percent input text, or empty string if missing.

    :param value: Fraction value, or ``None``.
    :return: Percent input text, or ``""`` for ``None``.
    """
    return "" if value is None else to_input(value * 100)
