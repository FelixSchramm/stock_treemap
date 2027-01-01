"""Offline tests for private report PDF downloads (#548).

Covers AC1-AC4 using synthetic v1 reports, temporary SQLite storage, an
independent PDF reader (``pypdf``) and strict authorization/failure spies.
Zero network access, real data, credentials, or committed PDF artifacts.
"""

from __future__ import annotations

import builtins
import io
import json
import logging
import re
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import copy_demo_snapshot
from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_report_access import FIXED_NOW, HOST, TAILNET
from test_report_routes import (
    RoutesHarness,
    _assert_private_no_store,
    _sample_payload,
    _save_report,
)

from portfolio_dashboard.analysis_report import (
    AvailableScenarios,
    ReportOrigin,
    ScenarioResult,
    UnavailableScenarios,
    bind_report,
    decode_report,
)
from portfolio_dashboard.analysis_report_store import (
    ReportStoreError,
    SqliteAnalysisReportStore,
)
from portfolio_dashboard.report_pdf import ReportPdfError, _wrap_text, safe_pdf_filename
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.web import report_access as ra
from portfolio_dashboard.web import report_routes
from portfolio_dashboard.web.server import create_app

_SAFE_FILENAME_RE = re.compile(r'^attachment; filename="(bericht-[0-9a-f]{12}-(?:basis|rev[1-9][0-9]*)\.pdf)"$')


def _extract_pdf_text(pdf_bytes: bytes) -> tuple[PdfReader, str]:
    """Parse PDF bytes with ``pypdf`` and return ``(reader, combined_text)``."""
    reader = PdfReader(io.BytesIO(pdf_bytes))
    text = "\n".join(page.extract_text() or "" for page in reader.pages)
    return reader, text


def _save_custom_report(
    store: SqliteAnalysisReportStore,
    payload: dict[str, object],
    *,
    origin: ReportOrigin = ReportOrigin.CLAUDE_IMPORT,
    archived_at: datetime = FIXED_NOW,
):
    """Validate, bind and store a custom synthetic payload."""
    report = decode_report(json.dumps(payload, separators=(",", ":")))
    return store.save_report(
        bind_report(report, origin=origin, archived_at=archived_at),
        original_source=origin.value,
    )


def _available_scenarios(
    *,
    origin: str,
    as_of: datetime,
    cautious: str,
    base: str,
    optimistic: str,
    unit: str = "EUR/share",
    note: str = "Synthetische Berechnung",
) -> AvailableScenarios:
    """Build deterministic three-case DCF scenarios."""
    return AvailableScenarios(
        origin=origin,
        as_of=as_of,
        cautious=ScenarioResult(Decimal(cautious), unit, ("src-dcf-model",)),
        base=ScenarioResult(Decimal(base), unit, ("src-dcf-model",)),
        optimistic=ScenarioResult(Decimal(optimistic), unit, ("src-dcf-model",)),
        note=note,
    )


def test_pdf_ac1_headers_filename_and_content_match_detail(tmp_path: Path) -> None:
    """AC1: Valid request yields application/pdf, safe filename, no-store headers and matching text."""
    harness = RoutesHarness(tmp_path)
    saved = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW,
        run_id="pdf-ac1-run-01",
        isin="DE0000000017",
    ).report
    client = harness.client()
    detail_resp = client.get(f"/api/reports/{saved.report_id}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()

    pdf_resp = client.get(f"/api/reports/{saved.report_id}/pdf")
    assert pdf_resp.status_code == 200
    assert pdf_resp.headers["content-type"] == "application/pdf"
    _assert_private_no_store(pdf_resp)
    disposition = pdf_resp.headers.get("content-disposition", "")
    match = _SAFE_FILENAME_RE.fullmatch(disposition)
    assert match is not None
    assert match.group(1) == f"bericht-{saved.report_id[:12]}-basis.pdf"

    reader, text = _extract_pdf_text(pdf_resp.content)
    assert len(reader.pages) >= 1
    assert saved.report_id in text
    assert detail["run_id"] in text
    assert detail["origin_label"] in text
    assert detail["listing"]["name"] in text
    assert detail["listing"]["symbol"] in text
    assert detail["listing"]["venue"] in text
    assert detail["listing"]["currency"] in text
    assert detail["listing"]["isin"] in text
    assert detail["timestamps"]["completed_at"] in text
    assert detail["timestamps"]["as_of"] in text
    assert detail["timestamps"]["archived_at"] in text

    for section in ("summary", "opportunities", "risks"):
        for item in detail[section]:
            # Normalize whitespace because PDF wrapping inserts line breaks.
            assert " ".join(item["text"].split()) in " ".join(text.split())
    for source in detail["sources"]:
        assert source["label"] in text
        assert source["id"] in text
    expected_metrics = {
        "last_close": ("Letzter Schlusskurs", "124,50 EUR je Aktie"),
        "market_cap": ("Marktkapitalisierung", "18,5 Mrd. EUR"),
        "latest_annual_revenue": ("Letzter Jahresumsatz", "4,2 Mrd. USD"),
        "revenue_yoy_growth": ("Umsatzwachstum (Vorjahr)", "8,4 %"),
        "eligible_fcf": ("Freier Cashflow (DCF)", "710 Mio. USD"),
    }
    expected_scenarios = {
        "cautious": ("Vorsichtig", "102,50 EUR je Aktie"),
        "base": ("Basis", "131,75 EUR je Aktie"),
        "optimistic": ("Optimistisch", "162,20 EUR je Aktie"),
    }
    for fields, expected in (
        (detail["metrics"], expected_metrics),
        (detail["scenarios"]["results"], expected_scenarios),
    ):
        assert {key: (row["label"], row["display_value"]) for key, row in fields.items()} == expected
        for label, display_value in expected.values():
            assert label in text
            assert display_value in text
    for metric in detail["metrics"].values():
        assert metric["provenance"] in text
    assert "EUR/share" not in text
    assert "fraction" not in text
    # Zero clickable URI annotations in the rendered PDF.
    assert all("/Annots" not in page for page in reader.pages)


def test_pdf_ac1_unavailable_scenarios_and_missing_metric_reasons(tmp_path: Path) -> None:
    """AC1: Unavailable DCF scenarios and missing metrics print explicit n. v. reasons."""
    harness = RoutesHarness(tmp_path)
    payload = _sample_payload(run_id="pdf-ac1-unavail-01")
    payload["metrics"]["eligible_fcf"] = {
        "value": None,
        "unit": None,
        "period": None,
        "provenance": "sec-edgar",
        "as_of": "2026-03-15",
        "source_ids": ["src-annual-report"],
        "reason": "Freier Cashflow für Banken nicht aussagekräftig",
    }
    payload["scenarios"] = {
        "status": "unavailable",
        "origin": "claude-value-analysis",
        "reason": "Kein konsistentes FCFF-Modell ohne bereinigte Leasingdaten",
        "source_ids": ["src-annual-report"],
        "as_of": "2026-10-30",
    }
    saved = _save_custom_report(harness.store, payload).report

    resp = harness.client().get(f"/api/reports/{saved.report_id}/pdf")
    assert resp.status_code == 200
    _, text = _extract_pdf_text(resp.content)
    flat = " ".join(text.split())
    assert "n. v." in flat
    assert "Freier Cashflow für Banken nicht aussagekräftig" in flat
    assert "Nicht verfügbar" in flat
    assert "Kein konsistentes FCFF-Modell ohne bereinigte Leasingdaten" in flat


def test_pdf_ac2_revisions_and_no_fallback(tmp_path: Path) -> None:
    """AC2: Earlier revision stays printable; unknown, deleted or foreign revisions yield 404."""
    harness = RoutesHarness(tmp_path)
    report_a = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW,
        run_id="pdf-ac2-report-a",
        isin="DE0000000017",
    ).report
    report_b = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW + timedelta(minutes=1),
        run_id="pdf-ac2-report-b",
        symbol="OTHR.DE",
        isin="DE0000000025",
    ).report

    t1 = FIXED_NOW + timedelta(hours=1)
    t2 = FIXED_NOW + timedelta(hours=2)
    rev1, _ = harness.store.attach_dcf_revision(
        report_a.report_id,
        _available_scenarios(
            origin="web-dcf-v1",
            as_of=t1,
            cautious="91.11",
            base="111.22",
            optimistic="141.33",
            note="Erste Revision mit altem Zinsfuß",
        ),
        idempotency_key="dcf-rev-1",
        calculated_at=t1,
    )
    rev2, _ = harness.store.attach_dcf_revision(
        report_a.report_id,
        UnavailableScenarios(
            origin="web-dcf-v2",
            reason="Neuberechnung wegen fehlender Fremdkapitalquote pausiert",
            source_ids=("src-dcf-model",),
            as_of=t2,
        ),
        idempotency_key="dcf-rev-2",
        calculated_at=t2,
    )
    rev_b, _ = harness.store.attach_dcf_revision(
        report_b.report_id,
        _available_scenarios(
            origin="web-dcf-b",
            as_of=t1,
            cautious="300.00",
            base="333.00",
            optimistic="399.00",
        ),
        idempotency_key="dcf-rev-b1",
        calculated_at=t1,
    )

    client = harness.client()
    # Default selects latest revision (rev2).
    latest = client.get(f"/api/reports/{report_a.report_id}/pdf")
    assert latest.status_code == 200
    assert latest.headers["content-disposition"].endswith(f'bericht-{report_a.report_id[:12]}-rev2.pdf"')
    _, latest_text = _extract_pdf_text(latest.content)
    assert "Neuberechnung wegen fehlender Fremdkapitalquote pausiert" in " ".join(latest_text.split())
    assert "111,22 EUR je Aktie" not in latest_text

    # Explicit revision number selects previous revision (rev1).
    old_by_num = client.get(f"/api/reports/{report_a.report_id}/pdf?revision=1")
    assert old_by_num.status_code == 200
    assert old_by_num.headers["content-disposition"].endswith(f'bericht-{report_a.report_id[:12]}-rev1.pdf"')
    _, old_text = _extract_pdf_text(old_by_num.content)
    assert "111,22 EUR je Aktie" in old_text
    assert "91,11 EUR je Aktie" in old_text
    assert "141,33 EUR je Aktie" in old_text
    assert "Erste Revision mit altem Zinsfuß" in " ".join(old_text.split())
    assert t1.isoformat() in old_text
    assert "Neuberechnung wegen fehlender Fremdkapitalquote pausiert" not in old_text

    # Explicit revision_id selects previous revision (rev1).
    old_by_id = client.get(f"/api/reports/{report_a.report_id}/pdf?revision_id={rev1.revision_id}")
    assert old_by_id.status_code == 200
    _, old_id_text = _extract_pdf_text(old_by_id.content)
    assert "111,22 EUR je Aktie" in old_id_text
    assert rev1.revision_id in old_id_text

    # Never falls back to latest on unknown, wrong-report, malformed, or deleted revisions.
    for bad_url in (
        f"/api/reports/{report_a.report_id}/pdf?revision=99",
        f"/api/reports/{report_a.report_id}/pdf?revision_id={rev_b.revision_id}",
        f"/api/reports/{report_a.report_id}/pdf?revision_id={'f' * 32}",
        f"/api/reports/{report_a.report_id}/pdf?revision_id=not-hex",
        f"/api/reports/{'0' * 32}/pdf",
        "/api/reports/invalid-id/pdf",
    ):
        denied = client.get(bad_url)
        assert denied.status_code == 404, bad_url
        _assert_private_no_store(denied)

    # Invalid/ambiguous revision query parameters are rejected with 422.
    for invalid_url in (
        f"/api/reports/{report_a.report_id}/pdf?revision=0",
        f"/api/reports/{report_a.report_id}/pdf?revision=-1",
        f"/api/reports/{report_a.report_id}/pdf?revision=abc",
        f"/api/reports/{report_a.report_id}/pdf?revision=1&revision_id={rev1.revision_id}",
        f"/api/reports/{report_a.report_id}/pdf?revision=1&extra=1",
        f"/api/reports/{report_a.report_id}/pdf?revision=1&revision=2",
    ):
        invalid = client.get(invalid_url)
        assert invalid.status_code == 422, invalid_url
        _assert_private_no_store(invalid)

    # Base report without revisions returns 404 if revision=1 is requested.
    report_c = _save_report(
        harness.store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW + timedelta(minutes=2),
        run_id="pdf-ac2-report-c",
        symbol="BASE.DE",
        isin="DE0000000033",
    ).report
    assert client.get(f"/api/reports/{report_c.report_id}/pdf?revision=1").status_code == 404

    # Deleting report A hides both default and explicit historical revision PDFs.
    harness.store.delete_report_if_version(report_a.report_id, rev2.generation)
    assert client.get(f"/api/reports/{report_a.report_id}/pdf").status_code == 404
    assert client.get(f"/api/reports/{report_a.report_id}/pdf?revision=1").status_code == 404
    assert (
        client.get(f"/api/reports/{report_a.report_id}/pdf?revision_id={rev1.revision_id}").status_code
        == 404
    )
    # Report B remains unaffected.
    assert client.get(f"/api/reports/{report_b.report_id}/pdf").status_code == 200


def test_pdf_ac3_multipage_wrapping_german_euro_negatives_and_inert_markup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC3: Long citations, umlauts, €, negative numbers and many risks wrap on A4; markup stays text."""
    sentinel = tmp_path / "secret-sentinel.txt"
    sentinel.write_text("TOP_SECRET_SENTINEL", encoding="utf-8")

    long_token = "A" * 240
    markup_img = f'<img src="{sentinel.as_posix()}"/>'
    markup_url = '<img src="https://evil.example/track.png"/>'
    markup_script = "<script>alert(1)</script> <b>fett</b> &amp; <a href=\"https://evil.example\">klick</a>"

    payload = _sample_payload(
        run_id="pdf-ac3-multipage-01",
        name="Übersee Vermögensverwaltung GmbH & Co. KG",
        isin="DE0000000017",
    )
    payload["summary"] = [
        {
            "text": (
                f"Geschäftsführung bestätigt Überschuss in Größe von -12,50 € je Aktie.\n"
                f"Langzitat: {long_token}\n"
                f"Rohtext-Prüfung: {markup_img} {markup_url} {markup_script}"
            ),
            "source_ids": ["src-annual-report"],
        }
    ]
    payload["metrics"]["revenue_yoy_growth"]["value"] = -0.084
    payload["metrics"]["eligible_fcf"]["value"] = -710000000
    payload["risks"] = [
        {
            "text": (
                f"Risiko {idx:02d}: Rückläufige Marge (-{idx}.50 €), Währungsrisiko USD/EUR, "
                f"Zinsanstieg und langfristige Refinanzierung für größere Akquisitionen.\n"
                f"Quelle zitiert wörtlich: {markup_script}"
            ),
            "source_ids": ["src-annual-report"],
        }
        for idx in range(1, 46)
    ]

    harness = RoutesHarness(tmp_path)
    saved = _save_custom_report(harness.store, payload).report

    real_open = builtins.open
    opened_paths: list[str] = []

    def _guarded_open(file, *args, **kwargs):
        path_str = str(file)
        opened_paths.append(path_str)
        if sentinel.name in path_str:
            raise AssertionError("PDF renderer attempted to read untrusted sentinel file")
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", _guarded_open)
    resp = harness.client().get(f"/api/reports/{saved.report_id}/pdf")
    monkeypatch.setattr(builtins, "open", real_open)

    assert resp.status_code == 200
    assert not any(sentinel.name in p for p in opened_paths)

    reader, text = _extract_pdf_text(resp.content)
    assert len(reader.pages) >= 3

    for page_index, page in enumerate(reader.pages, start=1):
        width = float(page.mediabox.width)
        height = float(page.mediabox.height)
        assert abs(width - 595.28) < 1.0
        assert abs(height - 841.89) < 1.0
        x_positions: list[float] = []

        def _visit(frag, _cm, tm, _font_dict, _font_size):
            if frag.strip():
                x_positions.append(float(tm[4]))

        page.extract_text(visitor_text=_visit)
        assert x_positions
        assert min(x_positions) >= 44.0
        assert max(x_positions) <= width - 44.0
        assert f"Seite {page_index} von {len(reader.pages)}" in (page.extract_text() or "")
        assert "/Annots" not in page

    flat = " ".join(text.split())
    compact = "".join(text.split())
    assert "Übersee" in text
    assert "Geschäftsführung" in text
    assert "Überschuss" in text
    assert "Größe" in text
    assert "€" in text
    assert "-12,50" in text
    assert "-8,4 %" in text
    assert "-710 Mio. USD" in text
    assert long_token in compact
    assert markup_img.replace(" ", "") in compact
    assert markup_url in flat or markup_url.replace(" ", "") in compact
    assert "<script>alert(1)</script>" in flat
    assert "<b>fett</b>" in flat
    assert "&amp;" in flat
    assert "TOP_SECRET_SENTINEL" not in text
    assert "Risiko 45:" in flat


def test_pdf_ac4_private_reader_without_login_and_external_denied_before_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC4: Private reader downloads without OIDC/login; external callers fail before store/render."""
    store_dir = tmp_path / "reports"
    store_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    snap_dir = tmp_path / "snapshot"
    copy_demo_snapshot(snap_dir)
    store = SqliteAnalysisReportStore(store_dir, clock=lambda: FIXED_NOW)
    saved = _save_report(
        store,
        origin=ReportOrigin.CLAUDE_IMPORT,
        archived_at=FIXED_NOW,
        run_id="pdf-ac4-no-oidc",
    ).report

    # No OIDC configured and writer disabled: private reader may still download.
    app = create_app(
        SnapshotSource.from_dir(snap_dir),
        adhoc=None,
        report_access=ra.ReportAccessConfig(
            enabled=True,
            writer_enabled=False,
            oidc=None,
            allowed_hosts=frozenset({HOST}),
        ),
        report_store=store,
        clock=lambda: FIXED_NOW,
    )
    tailnet_client = TestClient(
        app, base_url=f"https://{HOST}", client=(TAILNET, 50000),
    )
    ok_resp = tailnet_client.get(f"/api/reports/{saved.report_id}/pdf")
    assert ok_resp.status_code == 200
    assert ok_resp.headers["content-type"] == "application/pdf"
    _assert_private_no_store(ok_resp)

    # External, proxied and untrusted-host callers must be blocked BEFORE storage or rendering.
    store_calls = 0
    render_calls = 0
    real_get_report = store.get_report
    real_render = report_routes.render_report_pdf

    def _spy_get_report(report_id: str):
        nonlocal store_calls
        store_calls += 1
        return real_get_report(report_id)

    def _spy_render(*args, **kwargs):
        nonlocal render_calls
        render_calls += 1
        return real_render(*args, **kwargs)

    monkeypatch.setattr(store, "get_report", _spy_get_report)
    monkeypatch.setattr(report_routes, "render_report_pdf", _spy_render)

    external_client = TestClient(app, base_url=f"https://{HOST}", client=("203.0.113.10", 50000))
    assert external_client.get(f"/api/reports/{saved.report_id}/pdf").status_code == 403
    proxied_resp = tailnet_client.get(
        f"/api/reports/{saved.report_id}/pdf",
        headers={"X-Forwarded-For": "100.64.0.99"},
    )
    assert proxied_resp.status_code == 403
    bad_host_resp = tailnet_client.get(
        f"/api/reports/{saved.report_id}/pdf",
        headers={"Host": "evil.example"},
    )
    assert bad_host_resp.status_code == 403
    assert store_calls == 0
    assert render_calls == 0


def test_pdf_ac4_render_failure_leaves_no_file_and_leaks_no_text(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AC4: Render failures return safe 500, leave no files and expose no report text."""
    harness = RoutesHarness(tmp_path)
    secret_phrase = "CONFIDENTIAL_SYNTH_PHRASE_987654"
    payload = _sample_payload(run_id="pdf-ac4-render-fail", name=secret_phrase)
    saved = _save_custom_report(harness.store, payload).report

    before_files = set(tmp_path.rglob("*"))

    def _boom(*args, **kwargs):
        raise RuntimeError(f"boom containing {secret_phrase}")

    monkeypatch.setattr(report_routes, "render_report_pdf", _boom)
    with caplog.at_level(logging.ERROR):
        resp = harness.client().get(f"/api/reports/{saved.report_id}/pdf")
    assert resp.status_code == 500
    _assert_private_no_store(resp)
    assert secret_phrase not in resp.text
    assert "boom" not in resp.text
    assert secret_phrase not in caplog.text
    assert "boom" not in caplog.text
    assert "report_pdf_render_failed" in caplog.text
    assert set(tmp_path.rglob("*")) == before_files

    def _controlled_boom(*args, **kwargs):
        raise ReportPdfError("render_failed")

    monkeypatch.setattr(report_routes, "render_report_pdf", _controlled_boom)
    resp2 = harness.client().get(f"/api/reports/{saved.report_id}/pdf")
    assert resp2.status_code == 500
    _assert_private_no_store(resp2)
    assert secret_phrase not in resp2.text
    assert set(tmp_path.rglob("*")) == before_files


def test_pdf_demo_mode_store_missing_and_store_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Demo mode disables PDF route; missing or failing store fails closed with 503."""
    demo_harness = RoutesHarness(tmp_path / "demo", demo=True)
    assert demo_harness.client().get(f"/api/reports/{'a' * 32}/pdf").status_code == 404

    no_store_harness = RoutesHarness(tmp_path / "nostore", with_store=False)
    missing = no_store_harness.client().get(f"/api/reports/{'a' * 32}/pdf")
    assert missing.status_code == 503
    _assert_private_no_store(missing)

    err_harness = RoutesHarness(tmp_path / "err")
    monkeypatch.setattr(
        err_harness.store,
        "get_report",
        lambda _rid: (_ for _ in ()).throw(ReportStoreError("busy")),
    )
    busy = err_harness.client().get(f"/api/reports/{'a' * 32}/pdf")
    assert busy.status_code == 503
    _assert_private_no_store(busy)


def test_safe_pdf_filename_and_wrap_helpers() -> None:
    """Unit checks for safe ASCII attachment names and overlong-token wrapping."""
    rid = "0123456789abcdef0123456789abcdef"
    assert safe_pdf_filename(rid, None) == "bericht-0123456789ab-basis.pdf"
    assert safe_pdf_filename(rid, 3) == "bericht-0123456789ab-rev3.pdf"
    with pytest.raises(ValueError):
        safe_pdf_filename("../evil", 1)
    with pytest.raises(ValueError):
        safe_pdf_filename(rid, 0)
    with pytest.raises(ValueError):
        safe_pdf_filename(rid, True)  # type: ignore[arg-type]

    wrapped = _wrap_text("first\n\n" + ("X" * 100), "Helvetica", 9.0, 60.0)
    assert wrapped[0] == "first"
    assert wrapped[1] == ""
    assert "".join(wrapped[2:]) == "X" * 100
