"""Stored technical signal card, independent of calculations and Streamlit."""

import json
from dataclasses import dataclass

from ..backend.codec import decode, encode

SIGNAL_CARD_NOTE = (
    "Berechnung wie in Depot und Watchlist aus den Schlusskursen in Handelswährung, "
    "unabhängig von der Währungsauswahl. Keine Anlageempfehlung."
)


@dataclass(frozen=True, slots=True)
class CardField:
    """One German display value, handbook anchor and optional detail and reason code."""

    label: str
    value: str
    anchor: str
    detail: str | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class SignalCardData:
    """Ordered signal fields or a German warning when the whole card is unavailable."""

    fields: tuple[CardField, ...]
    reason: str | None = None

    def to_json(self) -> str:
        """Serialise the card for storage.

        :return: JSON text
        """
        return json.dumps(encode(self), ensure_ascii=False, allow_nan=False)

    @classmethod
    def from_json(cls, text: str) -> "SignalCardData":
        """Read a stored card and check the types of its fields.

        :param text: JSON text from ``to_json``
        :return: signal card data
        """
        return decode(cls, json.loads(text))
