"""Verify the journal-only valuation fallback through the daily, web and MCP paths."""

import shutil
from contextlib import closing
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright
from test_journal_source_db import STOCK_A, STOCK_B, _import_into
from test_journal_source_db import db_path as db_path
from test_journal_source_db import parity_export as parity_export
from test_refresh import _FakeMarketProvider
from test_watchlist_refresh import Response, Session

from portfolio_dashboard import local_source
from portfolio_dashboard.backend import daily, live, store
from portfolio_dashboard.backend.settings import load_settings
from portfolio_dashboard.config import SourceKind
from portfolio_dashboard.journal_db import backup, open_journal
from portfolio_dashboard.market_data import FxObservation
from portfolio_dashboard.mcp_server.depot_tools import _depot_payload
from portfolio_dashboard.mcp_server.journal_db_booking import DatabaseBookingService
from portfolio_dashboard.models import QuoteUnit, ValuationSource, ValueStatus
from portfolio_dashboard.refresh import DashboardBundle
from portfolio_dashboard.snapshot_source import SnapshotSource
from portfolio_dashboard.treemap import TECH_RSI
from portfolio_dashboard.valuation_overview import collect_subjects
from portfolio_dashboard.valuations import EurValuationStatus
from portfolio_dashboard.web.server import create_app
from portfolio_dashboard.web.views.depot import depot_view

NOW = datetime(2026, 1, 8, 16, tzinfo=UTC)
JAN_5 = date(2026, 1, 5)
JAN_7 = date(2026, 1, 7)
MANUAL_NOTE = "Letzter Kurs vom 07.01.2026, von Hand"
CLOSE_NOTE = "Letzter Kurs vom 05.01.2026"


@pytest.fixture
def refresh_depot(tmp_path, db_path, parity_export, monkeypatch):
    """Run the depot step with a synthetic journal, quotes, and a seeded close store."""
    def refresh(*, target=STOCK_A, manual=((JAN_7, "17"),), close_day=JAN_5,
                quote=False, fx=True, sheet=False, mapped=True, confirmed_price=None):
        """Return the bundle persisted by the depot step."""
        class Provider(_FakeMarketProvider):
            """Keep the other holding priced so missing amounts exercise the total."""

            def latest_quote(self, instrument):
                """Return a quote or an unavailable observation for the selected holding."""
                self.fail_quotes = instrument.instrument_id == target and not quote
                return super().latest_quote(instrument)

            def fx(self, pair):
                """Simulate an available or missing verified FX observation."""
                obs = super().fx(pair)
                return obs if fx else FxObservation(pair, None, ValueStatus.MISSING, obs.provenance)

        provider = Provider(quote_price=Decimal(40), observed_at=NOW)
        monkeypatch.setattr(local_source, "YFinanceProvider", lambda *args, **kwargs: provider)
        # A failed run must also keep its run-status output in the synthetic workspace.
        monkeypatch.setattr(daily, "write_run_status", lambda run: None)
        monkeypatch.setattr(daily, "_observe_watchlist_safely", lambda *args: None)
        tables = parity_export["tables"]
        tables["watchlist"] = tables["watchlist"][:1]
        tables["transaktionen"][1:] = [
            ["T00001", "2026-01-02", STOCK_A, "Kauf", 2, "", "", "", 10],
            ["T00002", "2026-01-02", STOCK_B, "Kauf", 2, "", "", "", 10],
        ]
        tables["kurse_manuell"][1:] = [
            [target, day.isoformat() if day is not None else "", price] for day, price in manual
        ]
        if not mapped:
            target_row = next(row for row in tables["instrumente"][1:] if row[0] == target)
            target_row[8:12] = ["", "", "", ""]
        db_file = tmp_path / "master.db"
        settings = {"DEPOT_DB_PATH": str(db_file)}
        if sheet:
            settings.update(PORTFOLIO_SHEET_ID="synthetic", PORTFOLIO_SHEETS_CREDENTIALS_FILE="/fake/key")
            values = [tables[name] for name in ("instrumente", "transaktionen", "kurse_manuell")]
            session = Session(Response({"valueRanges": [{"values": table} for table in values]}))
            session.close = lambda: None
            monkeypatch.setattr(daily, "build_readonly_session", lambda credentials: session)
        else:
            _import_into(db_path, parity_export)
            settings.update(PORTFOLIO_SOURCE="journal_db", JOURNAL_DB_FILE=str(db_path))
            if confirmed_price is not None:
                with closing(open_journal(db_path)) as db, db:
                    db.execute("INSERT INTO journal_aktiv VALUES (1, ?)", (NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),))
                monkeypatch.setattr(backup, "backup_after_write", lambda path: None)
                service = DatabaseBookingService(
                    db_path, source=SourceKind.JOURNAL_DB, writes_enabled=True, clock=lambda: NOW,
                )
                preview = service.preview_manual_price(isin=target, day=JAN_7.isoformat(), price_eur=confirmed_price)
                assert service.commit_booking(preview["token"])["written"]
        if close_day is not None:
            listing = ("GER", "ALF.DE", "EUR") if target == STOCK_A else ("NYQ", "BETA", "USD")
            venue, symbol, currency = listing
            with closing(store.open_store(db_file)) as db, db:
                store.upsert_result(db, store.Result("live", "", "closes", JAN_5, {
                    (venue, symbol, QuoteUnit(currency, Decimal(1))): {
                        date(2026, 1, 2): Decimal(18), close_day: Decimal(20),
                    },
                }))
        run = daily.run_daily(load_settings(settings), step="depot-watchlist", clock=lambda: NOW)
        assert run.status in {"ok", "partial"}, run.error
        with closing(store.open_store(db_file)) as db:
            return store.get_result(db, "depot", "", "bundle", DashboardBundle).payload

    return refresh


def _position(bundle, isin):
    """Return one position result by its synthetic instrument identity."""
    return next(
        member for member in bundle.valuation.positions
        if member.position.instrument.instrument_id == isin
    )


def _mcp_position(bundle, isin):
    """Serialize a single position through the MCP Depot response."""
    return _depot_payload(bundle, daily_at=None, live_at=None, isin=isin)["positions"][0]


def test_confirmed_manual_price_appears_in_next_refresh(refresh_depot):
    """AC4: use the manually confirmed quote day and amount on the next depot run."""
    bundle = refresh_depot(manual=(), confirmed_price="17")
    position = _position(bundle, STOCK_A)
    assert position.amount_eur == Decimal(34)
    assert position.position.valuation.provenance.source is ValuationSource.JOURNAL_MANUAL
    assert MANUAL_NOTE in _mcp_position(bundle, STOCK_A)["status"]


def test_ac1_available_provider_quote_wins(refresh_depot):
    """Live provider pricing wins over both stored and manual candidates."""
    bundle = refresh_depot(quote=True)
    position = _position(bundle, STOCK_A)
    assert position.amount_eur == Decimal(80)
    assert position.position.valuation.provenance.source is ValuationSource.PROVIDER
    assert "Letzter Kurs" not in _mcp_position(bundle, STOCK_A)["status"]
    assert all("price_note" not in row for row in depot_view(bundle, "heute")["positions"])
    totals = _depot_payload(bundle, daily_at=None, live_at=None)["totals"]
    assert totals["status_note"] == "Vollständig aus verifizierten Kursen bewertet"


@pytest.mark.parametrize(
    ("manual", "expected_price", "note"),
    [
        (((JAN_7, "17"), (None, "99")), 17, MANUAL_NOTE),
        (((JAN_5, "17"),), 20, CLOSE_NOTE),
        (((date(2026, 1, 2), "17"),), 20, CLOSE_NOTE),
        (((None, "99"),), 20, CLOSE_NOTE),
    ],
)
def test_ac2_dated_substitute_order_and_daily_change(refresh_depot, manual, expected_price, note):
    """The latest date wins, a stored close wins ties, and undated is last."""
    bundle = refresh_depot(manual=manual)
    position = _position(bundle, STOCK_A)
    assert position.amount_eur == Decimal(2 * expected_price)
    row = _mcp_position(bundle, STOCK_A)
    assert note in row["status"]
    assert row["periods"]["heute"]["percent"]["value"] is None
    assert position.position.valuation.provenance.observed_at is None
    totals = _depot_payload(bundle, daily_at=None, live_at=None)["totals"]
    assert totals["status_note"] == "enthält Ersatzkurse"
    prices = [
        price for subject in collect_subjects(bundle.valuation, (), ())
        for price in subject.prices if price.instrument.instrument_id == STOCK_A
    ]
    assert [price.source_label for price in prices] == [note]


@pytest.mark.parametrize("manual", [(), ((None, "17"),)])
def test_ac3_unusable_fx_skips_close_and_preserves_reason(refresh_depot, manual):
    """Skip a foreign close without EUR conversion and keep the reason even with a manual substitute."""
    bundle = refresh_depot(target=STOCK_B, manual=manual, fx=False)
    row = _mcp_position(bundle, STOCK_B)
    assert ("Wechselkurs fehlt" if manual else "FX-Kurs fehlt") in row["status"]
    assert "Letzter Kurs" not in row["status"]
    assert _position(bundle, STOCK_B).amount_eur == (Decimal(34) if manual else None)
    if not manual:
        assert row["value"]["reason"] == "FX-Kurs fehlt"


def test_foreign_close_uses_verified_eur_conversion(refresh_depot):
    """A usable USD/EUR rate values the stored close without making it a live quote."""
    bundle = refresh_depot(target=STOCK_B, manual=())
    position = _position(bundle, STOCK_B)
    assert position.amount_eur == Decimal("36")
    assert position.fx_rate.rate == Decimal("0.90")
    assert CLOSE_NOTE in _mcp_position(bundle, STOCK_B)["status"]


def test_unconvertible_provider_quote_uses_manual_eur_price(refresh_depot):
    """Without USD/EUR FX, the available native quote cannot serve as a Today endpoint."""
    bundle = refresh_depot(target=STOCK_B, quote=True, fx=False)
    row = _mcp_position(bundle, STOCK_B)
    assert _position(bundle, STOCK_B).amount_eur == Decimal(34)
    assert MANUAL_NOTE in row["status"]
    assert "Wechselkurs fehlt" in row["status"]
    assert row["periods"]["heute"]["percent"]["value"] is None
    view = next(row for row in depot_view(bundle, "heute")["positions"] if row.get("price_note"))
    rsi = next(field for field in view["fields"] if field["label"] == TECH_RSI)
    assert rsi["reason"] == "Ersatzkurs ohne Kurshistorie"


def test_unconvertible_provider_quote_stays_visible_without_substitute(refresh_depot):
    """Only the EUR conversion is missing, so the quote itself must not be reported as missing."""
    bundle = refresh_depot(target=STOCK_B, quote=True, fx=False, manual=())
    position = _position(bundle, STOCK_B)
    assert position.amount_eur is None
    assert position.status is EurValuationStatus.MISSING_FX
    assert position.position.valuation.price == Decimal(40)


def test_unmapped_holding_can_use_manual_price(refresh_depot):
    """A stored close requires a verified listing, while the manual EUR price stands on its own."""
    bundle = refresh_depot(mapped=False, manual=((None, "17"),))
    assert _position(bundle, STOCK_A).amount_eur == Decimal(34)
    row = _mcp_position(bundle, STOCK_A)
    assert "Kursstand unbekannt, von Hand" in row["status"]
    assert "Keine Kurszuordnung" in row["status"]


def test_ac4_only_undated_manual_price(refresh_depot):
    """An undated manual price carries no inferred date or daily performance."""
    bundle = refresh_depot(close_day=None, manual=((None, "17"),))
    row = _mcp_position(bundle, STOCK_A)
    assert _position(bundle, STOCK_A).amount_eur == Decimal(34)
    assert "Kursstand unbekannt, von Hand" in row["status"]
    assert row["periods"]["heute"]["percent"]["value"] is None


def test_ac5_no_candidate_excludes_position_from_total(refresh_depot):
    """Missing EUR value stays unavailable while other holdings still count."""
    bundle = refresh_depot(close_day=None, manual=())
    assert _position(bundle, STOCK_A).amount_eur is None
    assert bundle.valuation.total_eur == _position(bundle, STOCK_B).amount_eur == Decimal(72)
    row = _mcp_position(bundle, STOCK_A)
    assert row["value"]["value"] is None
    assert row["value"]["reason"]
    assert any(row["value_eur"]["display"] == "n. v." for row in depot_view(bundle, "heute")["positions"])


def test_sheet_still_uses_sheet_price(refresh_depot):
    """The stored close winning a tie for journal_db has no effect on a Sheet holding."""
    bundle = refresh_depot(sheet=True, manual=((JAN_5, "17"),))
    position = _position(bundle, STOCK_A)
    assert position.amount_eur == Decimal(34)
    assert position.position.valuation.provenance.source is ValuationSource.SHEET
    assert "Letzter Kurs" not in _mcp_position(bundle, STOCK_A)["status"]


def test_ac6_ineligible_live_quote_keeps_journal_substitute(refresh_depot):
    """An intraday USD quote without usable FX cannot give a manual EUR value a daily change."""
    bundle = refresh_depot(target=STOCK_B, fx=False)
    item = _position(bundle, STOCK_B).position
    provider = _FakeMarketProvider(observed_at=NOW)
    price = live.LivePrice(provider.latest_quote(item.instrument), NOW.date(), Decimal(5), None)
    result = live._depot_view(bundle, (), {item.source_row: "fixture"}, {"fixture": price}, set())
    row = next(row for row in result["positions"] if row["source_row"] == item.source_row)
    assert row["source"] == "daily"
    assert row["amount_eur"] == Decimal(34)
    assert row["today"] is None


def test_ac6_close_dated_today_has_no_daily_change(refresh_depot):
    """A completed close from the run date still never supplies Today performance."""
    bundle = refresh_depot(manual=(), close_day=NOW.date())
    row = _mcp_position(bundle, STOCK_A)
    assert "Letzter Kurs vom 08.01.2026" in row["status"]
    assert row["periods"]["heute"]["percent"]["value"] is None


@pytest.fixture
def substitute_view(refresh_depot):
    """Generate the Web view from a persisted manual substitute."""
    bundle = refresh_depot()
    return depot_view(bundle, "heute")


def test_ac6_view_labels_row_and_tooltip(substitute_view):
    """The Web position and its tooltip disclose why Today has no return."""
    position = next(row for row in substitute_view["positions"] if row.get("price_note"))
    assert position["price_note"] == MANUAL_NOTE
    assert f"Datenstand: {MANUAL_NOTE}" in position["tooltip"]
    assert position["period"]["display"] == "n. v."


def test_ac6_browser_note_at_390px(substitute_view):
    """Render the Depot in both themes and verify the whole note fits the row and detail sheet."""
    client = TestClient(create_app(SnapshotSource.from_demo(), clock=lambda: NOW))

    def respond(route):
        """Serve the synthetic view and real application assets without network access."""
        url = route.request.url
        if url.startswith(f"{client.base_url}/api/depot?"):
            route.fulfill(json=substitute_view)
        elif url.startswith(f"{client.base_url}/"):
            response = client.get(url)
            route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)
        else:
            route.abort()

    with sync_playwright() as driver:
        chromium = shutil.which("chromium")
        if chromium is None and not Path(driver.chromium.executable_path).is_file():
            pytest.skip("Chromium is unavailable")
        browser = driver.chromium.launch(executable_path=chromium)
        try:
            for theme in ("light", "dark"):
                page = browser.new_page(viewport={"width": 390, "height": 844}, color_scheme=theme)
                page.add_init_script(f"localStorage.setItem('theme', '{theme}')")
                page.route("**/*", respond)
                page.goto(f"{client.base_url}/#/depot")
                expect(page.locator("html")).to_have_attribute("data-theme", theme)
                note = page.locator(".position-price-note")
                expect(note).to_have_text(MANUAL_NOTE)
                note.scroll_into_view_if_needed()
                assert note.evaluate("(el) => el.scrollWidth <= el.clientWidth")
                box = note.bounding_box()
                assert box and 0 <= box["x"] < box["x"] + box["width"] <= 390
                page.get_by_role("button", name="Synthetic Alpha Share", exact=True).click()
                expect(page.locator("#sheet-body .facts").get_by_text(
                    f"Datenstand: {MANUAL_NOTE}", exact=True,
                )).to_be_visible()
                page.close()
        finally:
            browser.close()
