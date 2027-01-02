"""Offline checks for the hosted reader benchmark and its synthetic fixtures."""

import weakref
from pathlib import Path

import pytest

from portfolio_dashboard.web import server


@pytest.fixture
def benchmark(monkeypatch):
    """Import the repository script without adding the scripts directory to the package."""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from scripts import hosted_load_times

    return hosted_load_times


def _table(output):
    """Extract the report table and check that all measured cells are numeric."""
    lines = output.splitlines()
    header = lines[2].strip("|").split("|")
    assert len(header) == 8
    assert lines[3] == "|---|---:|---:|---:|---:|---:|---:|---:|"
    rows = {}
    for line in lines[4:]:
        assert line.startswith("| ") and line.endswith(" |")
        label, cold, first, warm, size, gets, warm_gets, peak = (
            cell.strip() for cell in line.strip("|").split("|")
        )
        for timing in (cold, first, warm, peak):
            float(timing)
        rows[label] = (int(size), int(gets), int(warm_gets))
    return lines[0], rows


def test_small_benchmark_is_repeatable_offline(benchmark, capsys, monkeypatch):
    """Verify the public table and repeat every view without checking durations."""
    coordinator = server.SnapshotCoordinator
    app_snapshots = []

    def track_snapshot(*args, **kwargs):
        """Track snapshot lifetimes without keeping any reader alive."""
        snapshot = coordinator(*args, **kwargs)
        app_snapshots.append(weakref.ref(snapshot))
        return snapshot

    monkeypatch.setattr(server, "SnapshotCoordinator", track_snapshot)
    benchmark.main(["--size", "small", "--delay-ms", "0"])
    title, rows = _table(capsys.readouterr().out)
    benchmark.main(["--size", "small", "--delay-ms", "0"])
    assert _table(capsys.readouterr().out) == (title, rows)

    assert title == "**small** · 4 Unternehmen · 9 Buchungen · 0 ms"
    assert tuple(rows) == (
        "Dashboard", "Datenstand", "Start", "Depotbestand", "Depotrendite", "Depotrisiko",
        "Watchlist", "Märkte", "Unternehmensauswahl", "Technik", "Fundamental",
        "Sentiment", "Innerer Wert", "Handbuch",
    )
    assert len(app_snapshots) == 2 * len(rows)
    assert all(snapshot() is None for snapshot in app_snapshots[:-1])
    for view, (size, gets, warm_gets) in rows.items():
        assert size > 0
        assert gets == (0 if view in {"Dashboard", "Handbuch"} else 7)
        assert warm_gets == 0


def test_larger_fixture_reads_a_synthetic_company_and_booking_result(benchmark, tmp_path):
    """Exercise the large-fixture builder with more companies than demo rows and all 2,000 bookings."""
    objects = benchmark._large_snapshot(tmp_path / "snapshot", company_count=12)
    storage = benchmark._Storage(objects, 0)
    with benchmark._client(storage, tmp_path / "identity") as client:
        assert client.get("/api/companies").status_code == 401
        assert storage.calls == 0
        benchmark._sign_in(client)
        companies = client.get("/api/companies").raise_for_status().json()["companies"]
        assert len(companies) == 12
        assert len(client.get("/api/watchlist").raise_for_status().json()["rows"]) == 12
        valuation = client.get("/api/valuation").raise_for_status().json()["rows"]
        assert "Synthetisches Unternehmen 10" in [row["name"] for row in valuation]
        analysis = client.get("/api/analysis/SYN004").raise_for_status().json()
        assert analysis["available"] is True
        assert analysis["company"]["key"] == "SYN004"
        performance = client.get("/api/depot/performance").raise_for_status().json()
        assert performance["available"] is True
        assert performance["sales"]["kpis"][0]["note"] == "Verkäufe: 999"
        assert storage.calls == 15


@pytest.mark.parametrize("route", ["/api/status", "/api/start"])
def test_missing_snapshot_fails_the_measurement(benchmark, tmp_path, route):
    """Prevent unavailable data from appearing as a successful timing row."""
    with pytest.raises(RuntimeError, match="Synthetische Daten für Probe fehlen"):
        benchmark._measure({}, 0, tmp_path, "Probe", route)


def test_negative_delay_is_rejected(benchmark, capsys):
    """Reject an invalid delay before opening the app or fixtures."""
    with pytest.raises(SystemExit) as exc:
        benchmark.main(["--delay-ms", "-1"])
    assert exc.value.code == 2
    assert "--delay-ms muss mindestens 0 sein." in capsys.readouterr().err


def test_synthetic_provider_rejects_unknown_credentials(benchmark):
    """Keep the benchmark provider scoped to its fixed test credentials."""
    provider = benchmark._Sessions()
    assert provider.create_session("unknown-token") is None
    assert provider.verify_session("unknown-session") is None
