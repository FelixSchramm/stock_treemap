"""Pure in-memory A4 PDF renderer for sanitized analysis report views (#548).

Renders a single archived report and its selected DCF revision (or base report
scenarios) using ReportLab's low-level ``canvas.Canvas`` and explicit width-based
wrapping. No XML/HTML parser (such as ``Paragraph``), image loader, link
annotation, temporary file or network call is ever invoked on report data.

Fonts are loaded once from an allowlisted local path (preferring DejaVu Sans
for full German, euro and Unicode coverage) with ReportLab's bundled Bitstream
Vera as an offline fallback.
"""

from __future__ import annotations

import io
import logging
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import reportlab
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

logger = logging.getLogger(__name__)

_PAGE_WIDTH, _PAGE_HEIGHT = A4
_MARGIN_LEFT = 48.0
_MARGIN_RIGHT = 48.0
_MARGIN_TOP = 54.0
_MARGIN_BOTTOM = 54.0
_CONTENT_WIDTH = _PAGE_WIDTH - _MARGIN_LEFT - _MARGIN_RIGHT

_COLOR_INK = colors.HexColor("#18181b")
_COLOR_MUTED = colors.HexColor("#52525b")
_COLOR_RULE = colors.HexColor("#d4d4d8")
_COLOR_ACCENT = colors.HexColor("#1e3a5f")

_FONT_REGULAR_NAME = "DepotReportSans"
_FONT_BOLD_NAME = "DepotReportSans-Bold"

_FONT_CANDIDATES: tuple[tuple[Path, Path], ...] = (
    (
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    ),
    (
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ),
    (
        Path(reportlab.__file__).resolve().parent / "fonts" / "Vera.ttf",
        Path(reportlab.__file__).resolve().parent / "fonts" / "VeraBd.ttf",
    ),
)

_FONT_LOCK = threading.Lock()
_REGISTERED_FONTS: tuple[str, str] | None = None

_HEX32_RE = re.compile(r"[0-9a-f]{32}")
_CONTROL_STRIP_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")

_METRIC_LABELS: tuple[tuple[str, str], ...] = (
    ("last_close", "Letzter Schlusskurs"),
    ("market_cap", "Marktkapitalisierung"),
    ("latest_annual_revenue", "Letzter Jahresumsatz"),
    ("revenue_yoy_growth", "Umsatzwachstum (YoY)"),
    ("eligible_fcf", "Eligible FCF"),
)
_SCENARIO_LABELS: tuple[tuple[str, str], ...] = (
    ("cautious", "Vorsichtig (cautious)"),
    ("base", "Basis (base)"),
    ("optimistic", "Optimistisch (optimistic)"),
)
_IDENTITY_LABELS: dict[str, str] = {
    "provisional": "vorläufig (unbestätigt)",
    "verified": "geprüft",
    "conflict": "Konflikt (Prüfung erforderlich)",
}
_SOURCE_KIND_LABELS: dict[str, str] = {
    "filing": "Pflichtmitteilung",
    "market_data": "Marktdaten",
    "web": "Web",
    "model": "Modell",
    "other": "Sonstige",
}


class ReportPdfError(RuntimeError):
    """Controlled PDF rendering failure containing no report content."""


def safe_pdf_filename(report_id: str, revision_number: int | None) -> str:
    """Build a strictly ASCII attachment filename without untrusted report text.

    :param report_id: Opaque 32-char lowercase hex report ID.
    :param revision_number: Selected 1-based DCF revision number, or ``None`` for base report.
    :return: Safe attachment filename containing only ``[a-z0-9-.]``.
    """
    if not _HEX32_RE.fullmatch(report_id):
        raise ValueError("invalid report_id")
    short_id = report_id[:12]
    if revision_number is None:
        return f"bericht-{short_id}-basis.pdf"
    if type(revision_number) is not int or revision_number < 1:
        raise ValueError("invalid revision_number")
    return f"bericht-{short_id}-rev{revision_number}.pdf"


def _ensure_fonts() -> tuple[str, str]:
    """Register the first available allowlisted local TTF font pair once per process."""
    global _REGISTERED_FONTS
    if _REGISTERED_FONTS is not None:
        return _REGISTERED_FONTS
    with _FONT_LOCK:
        if _REGISTERED_FONTS is not None:
            return _REGISTERED_FONTS
        for regular_path, bold_path in _FONT_CANDIDATES:
            if regular_path.is_file() and bold_path.is_file():
                pdfmetrics.registerFont(TTFont(_FONT_REGULAR_NAME, str(regular_path)))
                pdfmetrics.registerFont(TTFont(_FONT_BOLD_NAME, str(bold_path)))
                _REGISTERED_FONTS = (_FONT_REGULAR_NAME, _FONT_BOLD_NAME)
                return _REGISTERED_FONTS
        raise ReportPdfError("no_local_font")


def _sanitize_text(value: object) -> str:
    """Convert a value to printable plain text while preserving explicit newlines."""
    if value is None:
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    return _CONTROL_STRIP_RE.sub("", text)


def _split_long_token(token: str, font_name: str, font_size: float, max_width: float) -> list[str]:
    """Break a single overlong token across lines so every segment fits ``max_width``."""
    parts: list[str] = []
    start = 0
    length = len(token)
    while start < length:
        if pdfmetrics.stringWidth(token[start:], font_name, font_size) <= max_width:
            parts.append(token[start:])
            break
        lo, hi = start + 1, length
        best = start + 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if pdfmetrics.stringWidth(token[start:mid], font_name, font_size) <= max_width:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1
        parts.append(token[start:best])
        start = best
    return parts


def _wrap_text(text: str, font_name: str, font_size: float, max_width: float) -> list[str]:
    """Wrap multiline plain text strictly within ``max_width`` points."""
    cleaned = _sanitize_text(text)
    if not cleaned:
        return [""]
    lines: list[str] = []
    for paragraph in cleaned.split("\n"):
        if not paragraph.strip():
            lines.append("")
            continue
        words = paragraph.split(" ")
        current = ""
        for word in words:
            candidate = word if not current else f"{current} {word}"
            if pdfmetrics.stringWidth(candidate, font_name, font_size) <= max_width:
                current = candidate
                continue
            if current:
                lines.append(current)
                current = ""
            if pdfmetrics.stringWidth(word, font_name, font_size) <= max_width:
                current = word
            else:
                chunks = _split_long_token(word, font_name, font_size, max_width)
                lines.extend(chunks[:-1])
                current = chunks[-1]
        if current:
            lines.append(current)
    return lines or [""]


@dataclass(slots=True)
class _DrawOp:
    """One deferred page-relative draw instruction for clean page-count footers."""

    kind: str
    payload: tuple[Any, ...]


class _A4PageBuilder:
    """Minimal pure-canvas A4 page builder with strict margins and ``Seite X von Y`` footers."""

    def __init__(
        self,
        *,
        regular_font: str,
        bold_font: str,
        footer_left: str,
    ) -> None:
        self.regular_font = regular_font
        self.bold_font = bold_font
        self.footer_left = _sanitize_text(footer_left)
        self.pages: list[list[_DrawOp]] = [[]]
        self.y = _PAGE_HEIGHT - _MARGIN_TOP

    def _current(self) -> list[_DrawOp]:
        return self.pages[-1]

    def new_page(self) -> None:
        """Start a fresh A4 page at the top content margin."""
        self.pages.append([])
        self.y = _PAGE_HEIGHT - _MARGIN_TOP

    def ensure_space(self, needed: float) -> None:
        """Break to a new page if fewer than ``needed`` points remain above the bottom margin."""
        if self.y - needed < _MARGIN_BOTTOM + 14.0:
            self.new_page()

    def spacer(self, height: float) -> None:
        """Advance vertically without extending past the bottom margin."""
        self.y = max(_MARGIN_BOTTOM + 14.0, self.y - height)

    def rule(self, *, color: Any = _COLOR_RULE, width: float = 0.6, gap_after: float = 8.0) -> None:
        """Draw a horizontal divider within content margins."""
        self.ensure_space(gap_after + 2.0)
        self._current().append(_DrawOp("rule", (self.y, color, width)))
        self.y -= gap_after

    def write_wrapped(
        self,
        text: str,
        *,
        font: str | None = None,
        size: float = 9.0,
        leading: float | None = None,
        color: Any = _COLOR_INK,
        indent: float = 0.0,
        max_width: float | None = None,
        gap_after: float = 0.0,
    ) -> None:
        """Emit wrapped plain text lines across as many A4 pages as required."""
        active_font = self.regular_font if font is None else font
        line_height = round(size * 1.38, 2) if leading is None else leading
        width = (_CONTENT_WIDTH - indent) if max_width is None else max_width
        width = max(width, 40.0)
        lines = _wrap_text(text, active_font, size, width)
        for line in lines:
            self.ensure_space(line_height)
            self._current().append(
                _DrawOp("text", (_MARGIN_LEFT + indent, self.y - size, active_font, size, color, line))
            )
            self.y -= line_height
        if gap_after:
            self.spacer(gap_after)

    def section_heading(self, title: str) -> None:
        """Render a section heading kept together with at least two lines of content."""
        self.spacer(6.0)
        self.ensure_space(48.0)
        self.write_wrapped(
            title,
            font=self.bold_font,
            size=11.0,
            leading=15.0,
            color=_COLOR_ACCENT,
            gap_after=2.0,
        )
        self.rule(color=_COLOR_ACCENT, width=0.8, gap_after=6.0)

    def key_value(self, label: str, value: str, *, label_width: float = 132.0) -> None:
        """Render a two-column metadata row wrapped cleanly within content margins."""
        val_width = max(_CONTENT_WIDTH - label_width - 8.0, 80.0)
        label_lines = _wrap_text(label, self.bold_font, 8.5, label_width)
        value_lines = _wrap_text(value, self.regular_font, 8.5, val_width)
        line_height = 11.8
        total_lines = max(len(label_lines), len(value_lines))
        # Split row across pages only if a single value is taller than a page.
        if total_lines * line_height < (_PAGE_HEIGHT - _MARGIN_TOP - _MARGIN_BOTTOM - 20.0):
            self.ensure_space(total_lines * line_height + 2.0)
        for idx in range(total_lines):
            self.ensure_space(line_height)
            if idx < len(label_lines):
                self._current().append(
                    _DrawOp(
                        "text",
                        (_MARGIN_LEFT, self.y - 8.5, self.bold_font, 8.5, _COLOR_MUTED, label_lines[idx]),
                    )
                )
            if idx < len(value_lines):
                self._current().append(
                    _DrawOp(
                        "text",
                        (
                            _MARGIN_LEFT + label_width + 8.0,
                            self.y - 8.5,
                            self.regular_font,
                            8.5,
                            _COLOR_INK,
                            value_lines[idx],
                        ),
                    )
                )
            self.y -= line_height
        self.spacer(2.0)

    def render(self) -> bytes:
        """Render all queued A4 pages into an in-memory PDF byte string."""
        buffer = io.BytesIO()
        pdf = canvas.Canvas(buffer, pagesize=A4, pageCompression=1)
        pdf.setTitle("Aktienbericht")
        pdf.setAuthor("Depot-Dashboard")
        pdf.setSubject("Privates Berichtsarchiv")
        pdf.setCreator("Depot-Dashboard")

        total_pages = len(self.pages)
        for page_index, ops in enumerate(self.pages, start=1):
            for op in ops:
                if op.kind == "text":
                    x, y, font_name, size, color, line = op.payload
                    pdf.setFillColor(color)
                    pdf.setFont(font_name, size)
                    pdf.drawString(x, y, line)
                elif op.kind == "rule":
                    y, color, width = op.payload
                    pdf.setStrokeColor(color)
                    pdf.setLineWidth(width)
                    pdf.line(_MARGIN_LEFT, y, _PAGE_WIDTH - _MARGIN_RIGHT, y)

            footer_y = _MARGIN_BOTTOM - 22.0
            pdf.setStrokeColor(_COLOR_RULE)
            pdf.setLineWidth(0.5)
            pdf.line(_MARGIN_LEFT, footer_y + 11.0, _PAGE_WIDTH - _MARGIN_RIGHT, footer_y + 11.0)
            pdf.setFillColor(_COLOR_MUTED)
            pdf.setFont(self.regular_font, 7.5)
            pdf.drawString(_MARGIN_LEFT, footer_y, self.footer_left)
            page_label = f"Seite {page_index} von {total_pages}"
            label_width = pdfmetrics.stringWidth(page_label, self.regular_font, 7.5)
            pdf.drawString(_PAGE_WIDTH - _MARGIN_RIGHT - label_width, footer_y, page_label)
            pdf.showPage()

        pdf.save()
        return buffer.getvalue()


def _format_period(period: Mapping[str, Any] | None) -> str:
    """Format a metric period dictionary for plain-text PDF display."""
    if not period:
        return "n. v."
    label = _sanitize_text(period.get("label"))
    start = period.get("start")
    end = period.get("end")
    if start and end:
        return f"{label} ({start} bis {end})"
    if end:
        return f"{label} ({end})"
    return label or "n. v."


def _format_sources_ref(source_ids: Sequence[Any]) -> str:
    """Format source ID citations compactly."""
    cleaned = [_sanitize_text(sid) for sid in source_ids if sid]
    if not cleaned:
        return ""
    return f"Quellen: {', '.join(cleaned)}"


def _render_statements(
    builder: _A4PageBuilder,
    items: Sequence[Mapping[str, Any]],
    *,
    empty_text: str,
) -> None:
    """Render a list of cited prose statements (summary, opportunities or risks)."""
    if not items:
        builder.write_wrapped(empty_text, size=8.8, color=_COLOR_MUTED, gap_after=4.0)
        return
    for index, item in enumerate(items, start=1):
        text = _sanitize_text(item.get("text"))
        source_line = _format_sources_ref(item.get("source_ids") or ())
        body_lines = _wrap_text(f"{index}. {text}", builder.regular_font, 9.0, _CONTENT_WIDTH)
        est_height = len(body_lines) * 12.6 + (12.0 if source_line else 0.0)
        if est_height < (_PAGE_HEIGHT - _MARGIN_TOP - _MARGIN_BOTTOM - 20.0):
            builder.ensure_space(est_height + 2.0)
        builder.write_wrapped(
            f"{index}. {text}",
            size=9.0,
            leading=12.6,
            color=_COLOR_INK,
            gap_after=1.5 if source_line else 4.5,
        )
        if source_line:
            builder.write_wrapped(
                source_line,
                size=7.8,
                leading=10.5,
                color=_COLOR_MUTED,
                indent=12.0,
                gap_after=5.0,
            )


def _render_metrics(builder: _A4PageBuilder, metrics: Mapping[str, Mapping[str, Any]]) -> None:
    """Render the five supporting metrics with exact values, units, periods and gap reasons."""
    for field_name, label in _METRIC_LABELS:
        metric = metrics.get(field_name)
        if not isinstance(metric, Mapping):
            continue
        value = metric.get("value")
        unit = metric.get("unit")
        reason = metric.get("reason")
        if value is None:
            headline = f"n. v. — Grund: {_sanitize_text(reason) or 'nicht angegeben'}"
        else:
            headline = f"{_sanitize_text(value)} {_sanitize_text(unit)}".strip()
        period_text = _format_period(metric.get("period"))
        provenance = _sanitize_text(metric.get("provenance")) or "n. v."
        as_of = _sanitize_text(metric.get("as_of")) or "n. v."
        source_line = _format_sources_ref(metric.get("source_ids") or ())

        details = [f"Zeitraum: {period_text}", f"Quelle/Typ: {provenance}", f"Stand: {as_of}"]
        if source_line:
            details.append(source_line)
        builder.key_value(label, f"{headline}\n{' | '.join(details)}")


def _render_scenarios(
    builder: _A4PageBuilder,
    scenarios: Mapping[str, Any],
    *,
    heading_note: str,
) -> None:
    """Render the selected DCF scenarios (three cases or explicit unavailability reason)."""
    builder.write_wrapped(heading_note, size=8.3, color=_COLOR_MUTED, gap_after=4.0)
    status = scenarios.get("status")
    origin = _sanitize_text(scenarios.get("origin")) or "n. v."
    as_of = _sanitize_text(scenarios.get("as_of"))
    if status == "available":
        builder.key_value("Status", "Verfügbar (3 Szenarien)")
        builder.key_value("Herkunft", origin)
        if as_of:
            builder.key_value("Stand", as_of)
        results = scenarios.get("results")
        if isinstance(results, Mapping):
            for key, label in _SCENARIO_LABELS:
                entry = results.get(key)
                if not isinstance(entry, Mapping):
                    continue
                val = _sanitize_text(entry.get("value_per_share"))
                unit = _sanitize_text(entry.get("unit"))
                source_line = _format_sources_ref(entry.get("source_ids") or ())
                rendered = f"{val} {unit}".strip()
                if source_line:
                    rendered = f"{rendered} ({source_line})"
                builder.key_value(label, rendered)
        note = scenarios.get("note")
        if note:
            builder.spacer(2.0)
            builder.key_value("Hinweis", _sanitize_text(note))
        return

    reason = _sanitize_text(scenarios.get("reason")) or "nicht angegeben"
    builder.key_value("Status", "Nicht verfügbar")
    builder.key_value("Herkunft", origin)
    if as_of:
        builder.key_value("Stand", as_of)
    builder.key_value("Grund", reason)
    source_line = _format_sources_ref(scenarios.get("source_ids") or ())
    if source_line:
        builder.key_value("Belege", source_line)


def _render_sources(builder: _A4PageBuilder, sources: Sequence[Mapping[str, Any]]) -> None:
    """Render all attribution sources as inert plain text (no clickable links)."""
    if not sources:
        builder.write_wrapped("Keine Quellen vorhanden.", size=8.8, color=_COLOR_MUTED)
        return
    for source in sources:
        sid = _sanitize_text(source.get("id"))
        kind = _SOURCE_KIND_LABELS.get(str(source.get("kind") or ""), _sanitize_text(source.get("kind")))
        label = _sanitize_text(source.get("label"))
        meta_parts: list[str] = []
        if source.get("published_at"):
            meta_parts.append(f"Datum: {_sanitize_text(source['published_at'])}")
        if source.get("reference"):
            meta_parts.append(f"Referenz: {_sanitize_text(source['reference'])}")
        if source.get("url"):
            meta_parts.append(f"URL: {_sanitize_text(source['url'])}")
        header_text = f"[{sid}] ({kind}) {label}"
        meta_text = " | ".join(meta_parts)
        est_height = len(_wrap_text(header_text, builder.bold_font, 8.6, _CONTENT_WIDTH)) * 11.6
        if meta_text:
            est_height += 1.0 + len(
                _wrap_text(meta_text, builder.regular_font, 7.9, _CONTENT_WIDTH - 10.0)
            ) * 10.6
        if est_height < (_PAGE_HEIGHT - _MARGIN_TOP - _MARGIN_BOTTOM - 20.0):
            builder.ensure_space(est_height + 2.0)
        builder.write_wrapped(
            header_text,
            font=builder.bold_font,
            size=8.6,
            leading=11.6,
            color=_COLOR_INK,
            gap_after=1.0,
        )
        if meta_text:
            builder.write_wrapped(
                meta_text,
                size=7.9,
                leading=10.6,
                color=_COLOR_MUTED,
                indent=10.0,
                gap_after=4.5,
            )
        else:
            builder.spacer(3.5)


def render_report_pdf(
    detail: Mapping[str, Any],
    *,
    selected_revision: Mapping[str, Any] | None = None,
    total_revisions: int = 0,
) -> bytes:
    """Render a sanitized report detail payload to an in-memory A4 PDF document.

    :param detail: Sanitized detail dictionary matching ``GET /api/reports/{id}``.
    :param selected_revision: Serialized selected :class:`DcfRevision`, or ``None``
        to render the embedded base-report scenarios.
    :param total_revisions: Total number of attached DCF revisions for context labels.
    :return: Complete PDF document bytes generated strictly in memory.
    :raises ReportPdfError: On rendering errors without embedding report text.
    """
    try:
        regular_font, bold_font = _ensure_fonts()
        report_id = _sanitize_text(detail.get("report_id"))
        short_id = report_id[:12]
        if selected_revision is not None:
            rev_label = f"Rev. {selected_revision.get('revision_number')}"
        else:
            rev_label = "Basisbericht"

        builder = _A4PageBuilder(
            regular_font=regular_font,
            bold_font=bold_font,
            footer_left=f"Privates Berichtsarchiv | {short_id} | {rev_label}",
        )

        listing = detail.get("listing") or {}
        identity = detail.get("identity") or {}
        timestamps = detail.get("timestamps") or {}
        statuses = detail.get("statuses") or {}

        title_name = _sanitize_text(listing.get("name")) or "Unbenanntes Wertpapier"
        subtitle = (
            f"{_sanitize_text(listing.get('symbol'))} · "
            f"{_sanitize_text(listing.get('venue'))} · "
            f"{_sanitize_text(listing.get('currency'))}"
        )

        builder.write_wrapped(
            "AKTIENBERICHT — PRIVATES ARCHIV",
            font=bold_font,
            size=8.0,
            leading=10.5,
            color=_COLOR_MUTED,
            gap_after=2.0,
        )
        builder.write_wrapped(
            title_name,
            font=bold_font,
            size=16.0,
            leading=20.0,
            color=_COLOR_ACCENT,
            gap_after=2.0,
        )
        builder.write_wrapped(
            subtitle,
            size=9.5,
            leading=13.0,
            color=_COLOR_MUTED,
            gap_after=6.0,
        )
        builder.rule(color=_COLOR_ACCENT, width=1.2, gap_after=8.0)

        builder.key_value("Berichts-ID", report_id)
        builder.key_value("Lauf-ID", _sanitize_text(detail.get("run_id")))
        builder.key_value("Version", str(detail.get("version", "")))
        builder.key_value("Herkunft", _sanitize_text(detail.get("origin_label") or detail.get("origin")))
        builder.key_value("ISIN", _sanitize_text(listing.get("isin")) or "n. v.")
        builder.key_value("Wertpapierform", _sanitize_text(listing.get("share_form")) or "n. v.")
        id_status = str(identity.get("status") or "")
        id_label = _IDENTITY_LABELS.get(id_status, id_status or "n. v.")
        if identity.get("verified_instrument_id"):
            id_label = f"{id_label} ({_sanitize_text(identity['verified_instrument_id'])})"
        builder.key_value("Identitätsstatus", id_label)

        builder.spacer(3.0)
        builder.key_value("Abgeschlossen", _sanitize_text(timestamps.get("completed_at")) or "n. v.")
        builder.key_value("Datenstand", _sanitize_text(timestamps.get("as_of")) or "n. v.")
        builder.key_value("Archiviert", _sanitize_text(timestamps.get("archived_at")) or "n. v.")

        if selected_revision is not None:
            rev_num = selected_revision.get("revision_number")
            rev_id = _sanitize_text(selected_revision.get("revision_id"))
            rev_text = f"Revision {rev_num}"
            if total_revisions > 0:
                rev_text = f"{rev_text} von {total_revisions}"
            rev_text = f"{rev_text} (ID: {rev_id})"
            builder.key_value("DCF-Revision", rev_text)
            builder.key_value(
                "DCF berechnet am",
                _sanitize_text(selected_revision.get("calculated_at")) or "n. v.",
            )
            builder.key_value(
                "DCF erfasst am",
                _sanitize_text(selected_revision.get("recorded_at")) or "n. v.",
            )
            active_scenarios = selected_revision.get("scenarios") or {}
            scenario_note = (
                f"Ausgewählte DCF-Revision {rev_num}"
                + (f" von {total_revisions}" if total_revisions > 0 else "")
                + "."
            )
        else:
            builder.key_value("DCF-Revision", "Basisbericht (keine spätere Revision)")
            active_scenarios = detail.get("scenarios") or {}
            scenario_note = "Szenarien aus dem ursprünglichen Basisbericht."

        local_label = _sanitize_text((statuses.get("local") or {}).get("label")) or "n. v."
        replica_label = _sanitize_text((statuses.get("replica") or {}).get("label")) or "n. v."
        watchlist_label = _sanitize_text((statuses.get("watchlist") or {}).get("label")) or "n. v."
        builder.key_value(
            "Speicherstatus",
            f"Lokal: {local_label} | R2: {replica_label} | Watchlist: {watchlist_label}",
        )

        builder.section_heading("Zusammenfassung")
        _render_statements(builder, detail.get("summary") or (), empty_text="Keine Zusammenfassung vorhanden.")

        builder.section_heading("Chancen")
        _render_statements(builder, detail.get("opportunities") or (), empty_text="Keine Chancen angegeben.")

        builder.section_heading("Risiken")
        _render_statements(builder, detail.get("risks") or (), empty_text="Keine Risiken angegeben.")

        builder.section_heading("Kennzahlen")
        _render_metrics(builder, detail.get("metrics") or {})

        builder.section_heading("DCF-Szenarien")
        _render_scenarios(builder, active_scenarios, heading_note=scenario_note)

        builder.section_heading("Quellen")
        _render_sources(builder, detail.get("sources") or ())

        return builder.render()
    except ReportPdfError:
        raise
    except Exception as exc:
        logger.error("report_pdf_render_failed error_type=%s", type(exc).__name__)
        raise ReportPdfError("render_failed") from None


__all__ = [
    "ReportPdfError",
    "render_report_pdf",
    "safe_pdf_filename",
]
