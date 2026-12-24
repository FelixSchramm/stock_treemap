"""Help below the analysis cards, shared by Streamlit and the web app; free of UI imports."""

from functools import lru_cache
from pathlib import Path

HELP_TITLE = "Bedienung und Einordnung"
CONTEXT_TEXT = (
    "Geschäftszahlen verwenden die gemeldete Berichtswährung und die jeweiligen Perioden. "
    "Nicht angebundene Datenquellen bleiben als solche sichtbar. Währung, Renditebasis und Zeitraum "
    "gelten für Kurs- und Marktvergleiche. Snapshot-Daten wie Analysten und Optionen sind keine "
    "historische Zeitreihe. Die ursprünglichen V1–V4-Analysen bleiben unverändert in der Financial Pipeline."
)
SOURCE_TEXT = (
    "[Originalanalyse und Methodik](https://github.com/FelixSchramm/real-time-stock-market-pipeline/"
    "tree/52133fcaba5a734567880cab191a826d1ade6bab/data_exploration/v4)"
)


@lru_cache(maxsize=1)
def glossary_sections() -> tuple[tuple[str, str], ...]:
    """Read ``glossary.md``.

    :return: Heading and Markdown body of every section, in file order.
    """
    text = Path(__file__).with_name("glossary.md").read_text(encoding="utf-8")
    sections = (section.partition("\n") for section in ("\n" + text).split("\n## ")[1:])
    return tuple((title, body.strip()) for title, _, body in sections)
