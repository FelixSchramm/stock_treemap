"""Pure treemap color scale, mixing and WCAG contrast helpers (#475).

The module uses only the Python standard library so callers and tests can import
it without loading position aggregation, Streamlit, Plotly, or data providers.
Colors may be capped for display; callers keep the uncapped numeric values.
"""

from collections.abc import Sequence
from decimal import Decimal

# Display-only bound of the symmetric color scale, in percent.
COLOR_CAP_PERCENT = Decimal("50")
MIN_SCALE_PERCENT = Decimal("1")

NEGATIVE_COLOR = (179, 38, 30)
NEUTRAL_COLOR = (95, 99, 104)
POSITIVE_COLOR = (24, 128, 56)
MISSING_COLOR = "#3c4043"


def _relative_luminance(hex_color: str) -> float:
    """Calculate WCAG 2.1 relative luminance for a 6-digit hex color.

    :param hex_color: Hex color string like ``"#188038"``.
    :return: Relative luminance in ``[0.0, 1.0]``.
    """
    cleaned = hex_color.lstrip("#")
    if len(cleaned) != 6:
        raise ValueError(f"expected 6-digit hex color, got {hex_color!r}")
    channels = [int(cleaned[i : i + 2], 16) / 255.0 for i in (0, 2, 4)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        for c in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast_ratio(foreground_hex: str, background_hex: str) -> float:
    """Calculate WCAG 2.1 contrast ratio between two hex colors.

    :param foreground_hex: Foreground hex color string.
    :param background_hex: Background hex color string.
    :return: Contrast ratio ``>= 1.0``.
    """
    lum_a = _relative_luminance(foreground_hex)
    lum_b = _relative_luminance(background_hex)
    lighter, darker = max(lum_a, lum_b), min(lum_a, lum_b)
    return (lighter + 0.05) / (darker + 0.05)


def color_scale(percents: Sequence[Decimal | None]) -> tuple[Decimal, bool]:
    """Calculate the symmetric color scale limit from visible values.

    :param percents: Sequence of percentage values for visible tiles.
    :return: Tuple of (symmetric scale bound, whether any value exceeds the cap).
    """
    largest = max((abs(p) for p in percents if p is not None), default=Decimal(0))
    return (
        min(max(largest, MIN_SCALE_PERCENT), COLOR_CAP_PERCENT),
        largest > COLOR_CAP_PERCENT,
    )


def color_for(percent: Decimal | None, scale: Decimal) -> str:
    """Compute hex color for a percentage; only color position is clamped, never value.

    :param percent: Percentage value or None.
    :param scale: Positive symmetric bound of the color scale.
    :return: Hex RGB color string.
    """
    if percent is None:
        return MISSING_COLOR
    position = max(Decimal(-1), min(Decimal(1), percent / scale))
    target = POSITIVE_COLOR if position > 0 else NEGATIVE_COLOR
    mix = float(abs(position))
    channels = (
        round(base + (end - base) * mix) for base, end in zip(NEUTRAL_COLOR, target)
    )
    return "#{:02x}{:02x}{:02x}".format(*channels)
