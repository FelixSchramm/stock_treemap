"""Exercise journal recovery using disposable SQLite, synthetic rows and fake R2."""

import gzip
import json
import os
import shutil
import sqlite3
import stat
from contextlib import closing
from datetime import UTC, datetime, timedelta

import pytest
from botocore.exceptions import EndpointConnectionError
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from test_backend_r2 import SETTINGS, FakeS3
from test_journal_db_import import ISIN, NAME

from portfolio_dashboard.backend import r2
from portfolio_dashboard.journal_db import __main__ as cli
from portfolio_dashboard.journal_db import backup, database, open_journal, sheet_import
from portfolio_dashboard.journal_db.bookings import JournalRepository
from portfolio_dashboard.ledger import build_ledger
from portfolio_dashboard.sheet_tables import (
    INSTRUMENT_COLUMNS,
    PRICE_COLUMNS,
    TRANSACTION_COLUMNS,
)

PREFIX = "backup/journal/"
SQLITE_HEADER = b"SQLite format 3\x00"


@pytest.fixture
def r2_client(monkeypatch):
    """Use the production R2 settings loader without constructing a network client."""
    fake = FakeS3()
    for key, value in SETTINGS.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(r2.boto3, "client", lambda *args, **kwargs: fake)
    return fake


@pytest.fixture
def paths(tmp_path, monkeypatch):
    """Provide isolated absolute journal and key paths without touching operator paths."""
    for setting in ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR"):
        monkeypatch.delenv(setting, raising=False)
    live = tmp_path / "journal.db"
    key = tmp_path / "recovery.key"
    monkeypatch.setenv("JOURNAL_DB_FILE", str(live))
    monkeypatch.setenv("JOURNAL_BACKUP_KEY_FILE", str(key))
    return live, key


@pytest.fixture
def journal(paths, capsys):
    """Set up the journal and generate a key through the normal owner command."""
    live, key = paths
    with closing(open_journal(live, create=True)):
        pass
    assert _command(capsys, "backup-key", "--create", key) == {"code": "backup_key_created"}
    return live, key, live.with_name(live.name + ".backups")


def _command(capsys, *args, status=0):
    """Check the exit status and read the private CLI's fixed JSON response."""
    assert cli.main([str(arg) for arg in args]) == status
    output = capsys.readouterr()
    assert not output.err
    return json.loads(output.out)


def _import(capsys, live, *, sell=True, quantity=3, removals=False, apply=True):
    """Import synthetic FIFO inputs through the same command used by the owner."""
    transactions = [
        list(TRANSACTION_COLUMNS),
        ["T00001", "2026-01-02", ISIN, "Kauf", quantity, 10, "", "", quantity * 10, "", "buy-1", ""],
    ]
    if sell:
        transactions.append(["T00002", "2026-01-03", ISIN, "Verkauf", 1, 15, "", "", 15, "", "sell-1", ""])
    frozen = {"version": 1, "watchlist_header_row": 1, "tables": {
        "instrumente": [list(INSTRUMENT_COLUMNS), [ISIN, NAME, "Aktie", "share"]],
        "transaktionen": transactions,
        "kurse_manuell": [list(PRICE_COLUMNS), [ISIN, 46025, "17,5"]],
    }}
    source = live.with_name("export.json")
    source.write_text(json.dumps(frozen), encoding="utf-8")
    flags = ["--apply"] if apply else []
    if removals:
        flags.append("--allow-removals")
    return _command(capsys, "import", source, *flags)


def _journal_state(path):
    """Read all application rows plus the derived FIFO result."""
    with closing(open_journal(path)) as db:
        tables = db.execute(
            "SELECT name FROM pragma_table_list WHERE schema = 'main' AND type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
        rows = {
            table: sorted(db.execute(f'SELECT * FROM "{table}"').fetchall(), key=repr)
            for (table,) in tables
        }
        result = build_ledger([v.as_transaction() for v in JournalRepository(db).valid_bookings()])
    return rows, result


def _download(live, client):
    """Simulate downloading the sole encrypted R2 backup for a restore."""
    (encrypted,) = client.objects.values()
    path = live.with_name("download.enc")
    path.write_bytes(encrypted)
    return path


def test_wal_round_trip_preserves_rows_and_fifo(journal, r2_client, capsys, monkeypatch):
    """AC1/AC2: restore independently of the live file, including committed WAL rows."""
    live, key, spool = journal
    with closing(open_journal(live)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("BEGIN")
        writer.execute("SELECT count(*) FROM buchung").fetchone()
        preview = _import(capsys, live, apply=False)
        assert preview["new"] == 4 and not spool.exists()
        assert _import(capsys, live)["backup"] == "backup_complete"
        assert "backup" not in _import(capsys, live)
        assert live.with_name(live.name + "-wal").stat().st_size > 0
        expected = _journal_state(live)
    (name,) = r2_client.objects
    assert name.startswith(PREFIX)
    (local,) = spool.glob("*.enc")
    data = r2_client.objects[name]
    assert local.read_bytes() == data and stat.S_IMODE(local.stat().st_mode) == 0o600
    assert SQLITE_HEADER not in data and NAME.encode() not in data
    start = len(b"JOURNAL-BACKUP\x01")
    compressed = AESGCM(key.read_bytes()).decrypt(data[start:start + 12], data[start + 12:], data[:start])
    assert gzip.decompress(compressed).startswith(SQLITE_HEADER)

    monkeypatch.delenv("JOURNAL_DB_FILE")
    restored = live.with_name("restored.sqlite")
    assert _command(capsys, "restore", _download(live, r2_client), restored) == {"code": "restored"}
    assert stat.S_IMODE(restored.stat().st_mode) == 0o600
    assert _journal_state(restored) == expected


@pytest.mark.parametrize("failure", ["key", "header", "ciphertext", "truncated"])
def test_unauthenticated_copy_leaves_no_target(failure, journal, r2_client, capsys):
    """AC2: wrong key, tampering and incomplete data share one fixed diagnostic."""
    live, key, _ = journal
    _import(capsys, live)
    download = _download(live, r2_client)
    if failure == "key":
        key.write_bytes(AESGCM.generate_key(bit_length=256))
    else:
        contents = bytearray(download.read_bytes())
        if failure == "truncated":
            del contents[len(b"JOURNAL-BACKUP\x01"):]
        else:
            index = 0 if failure == "header" else -17
            contents[index] ^= 1
        download.write_bytes(contents)
    target = live.with_name("restore.sqlite")
    assert _command(capsys, "restore", download, target, status=1) == {"code": "backup_invalid"}
    assert not target.exists()


@pytest.mark.parametrize("lost_reply", [False, True])
def test_pending_retry_across_invocations(lost_reply, journal, r2_client, capsys, monkeypatch):
    """AC3: persist the booking and pending bytes, then retry with exactly one successful PUT."""
    live, _, spool = journal
    put = r2_client.put_object

    def fail_upload(**kwargs):
        """Fail the PUT, optionally after the store has already committed it."""
        if lost_reply:
            put(**kwargs)
        raise EndpointConnectionError(endpoint_url="https://synthetic.invalid/private")

    monkeypatch.setattr(r2_client, "put_object", fail_upload)
    assert _import(capsys, live)["backup"] == "backup_pending"
    with closing(open_journal(live)) as db:
        assert len(JournalRepository(db).valid_bookings()) == 2
    (pending,) = spool.glob("*.pending")
    assert NAME.encode() not in pending.read_bytes()
    monkeypatch.setattr(r2_client, "put_object", put)
    for _ in range(2):
        assert _command(capsys, "backup", "--pending") == {"code": "backup_complete"}
    assert not pending.exists()
    (sent,) = spool.glob("*.enc")
    assert r2_client.operations == [("put", PREFIX + sent.name)]


@pytest.mark.parametrize("bad_key", ["unset", "absent", "relative", "permissions", "short", "symlink"])
def test_no_upload_without_private_key(bad_key, journal, r2_client, capsys, monkeypatch):
    """AC4: missing or unsafe key material blocks every upload before R2 is contacted."""
    live, key, spool = journal
    expected = "backup_key_invalid"
    if bad_key == "unset":
        monkeypatch.delenv("JOURNAL_BACKUP_KEY_FILE")
        expected = "backup_key_missing"
    elif bad_key == "absent":
        key.unlink()
        expected = "backup_key_missing"
    elif bad_key == "relative":
        monkeypatch.setenv("JOURNAL_BACKUP_KEY_FILE", key.name)
    elif bad_key == "permissions":
        key.chmod(0o644)
    elif bad_key == "short":
        key.write_bytes(b"short")
    else:
        other = key.with_name("other.key")
        key.rename(other)
        key.symlink_to(other)

    def fail_connect(*args, **kwargs):
        """Fail if key validation ever allows R2 client construction."""
        pytest.fail("Backup accessed R2 with an invalid key")

    monkeypatch.setattr(r2.boto3, "client", fail_connect)
    assert _import(capsys, live)["backup"] == expected
    assert _command(capsys, "backup", "--pending", status=1) == {"code": expected}
    assert not spool.exists() and not r2_client.objects


def test_key_is_private_and_never_replaced(journal, capsys):
    """A second key creation could make existing backups unreadable and is refused."""
    _, key, _ = journal
    original = key.read_bytes()
    assert len(original) == 32 and stat.S_IMODE(key.stat().st_mode) == 0o600
    assert _command(capsys, "backup-key", "--create", key, status=1) == {"code": "backup_key_exists"}
    assert key.read_bytes() == original
    key.parent.chmod(0o755)
    assert _command(capsys, "backup-key", "--create", key.with_name("another.key")) == {"code": "backup_key_created"}


@pytest.mark.parametrize("args", [
    ("backup", "unexpected-value"),
    ("backup-key",),
    ("restore", "synthetic-private-input"),
    ("restore-check",),
])
def test_invalid_cli_arguments_are_private(args, capsys):
    """New commands use the same fixed parser error as import and comparison."""
    with pytest.raises(SystemExit) as exc:
        cli.main(list(args))
    assert exc.value.code == 2
    assert json.loads(capsys.readouterr().err) == {"code": "invalid_arguments"}


def test_manual_backup_and_restore_foreign_key_check(journal, r2_client, capsys, monkeypatch):
    """Restore checks the journal's integrity even for an authenticated snapshot."""
    live, _, _ = journal
    with monkeypatch.context() as without_key:
        without_key.delenv("JOURNAL_BACKUP_KEY_FILE")
        assert _import(capsys, live)["backup"] == "backup_key_missing"
    with closing(open_journal(live)) as db, db:
        db.execute("PRAGMA foreign_keys=OFF")
        db.execute("DELETE FROM instrument")
    assert _command(capsys, "backup") == {"code": "backup_complete"}
    target = live.with_name("restore.sqlite")
    assert _command(capsys, "restore", _download(live, r2_client), target, status=1) == {"code": "backup_invalid"}
    assert not target.exists()


@pytest.mark.parametrize("problem", ["conflict", "contents", "permissions"])
def test_one_bad_pending_copy_does_not_block_new_backups(problem, journal, r2_client, capsys):
    """Keep the unresolved copy while a good local snapshot reaches R2."""
    live, _, spool = journal
    assert _import(capsys, live)["backup"] == "backup_complete"
    (sent,) = spool.glob("*.enc")
    pending = sent.rename(sent.with_suffix(sent.suffix + ".pending"))
    if problem == "conflict":
        r2_client.objects[PREFIX + sent.name] = b"unrelated object"
        expected = "backup_object_conflict"
    elif problem == "contents":
        del r2_client.objects[PREFIX + sent.name]
        pending.write_bytes(b"synthetic plaintext")
        expected = "backup_invalid"
    else:
        pending.chmod(0o644)
        expected = "file_unavailable"
    assert _command(capsys, "backup", status=1) == {"code": expected}
    assert pending.exists()
    (new,) = spool.glob("*.enc")
    assert r2_client.objects[PREFIX + new.name] == new.read_bytes()


def test_restore_check_counts_new_versions_and_leaves_existing_files(journal, r2_client, capsys):
    """AC5: count amendments and removals, and never write over a database or stale sidecar."""
    live, _, _ = journal
    _import(capsys, live)
    download = _download(live, r2_client)
    assert _command(capsys, "restore-check", download)["newer_bookings"] == 0
    assert _import(capsys, live, sell=False, quantity=4, removals=True)["backup"] == "backup_complete"
    before = live.read_bytes()
    assert _command(capsys, "restore-check", download) == {"code": "restore_checked", "newer_bookings": 2}
    assert _command(capsys, "restore", download, live, status=1) == {"code": "restore_target_exists"}
    assert live.read_bytes() == before
    target = live.with_name("restore.sqlite")
    sidecar = target.with_name(target.name + "-wal")
    sidecar.touch()
    assert _command(capsys, "restore", download, target, status=1) == {"code": "restore_target_exists"}
    assert not target.exists()


def test_restore_refuses_public_and_concurrently_created_targets(journal, r2_client, capsys, monkeypatch):
    """Keep recovered plaintext private and leave a competing target unchanged."""
    live, _, _ = journal
    _import(capsys, live)
    download = _download(live, r2_client)
    public = live.parent / "public"
    public.mkdir(mode=0o700)
    target = public / "refused.sqlite"
    assert _command(capsys, "restore", download, target, status=1) == {"code": "backup_location"}
    assert not target.exists()
    loop = live.parent / "loop"
    loop.symlink_to(loop)
    assert _command(capsys, "restore", download, loop / "x.sqlite", status=1) == {"code": "backup_location"}

    link = os.link
    target = live.with_name("competing.sqlite")

    def competing_link(source, destination, **kwargs):
        """Create the target after validation and before the atomic publication."""
        target.write_bytes(b"competing file")
        return link(source, destination, **kwargs)

    monkeypatch.setattr(backup.os, "link", competing_link)
    assert _command(capsys, "restore", download, target, status=1) == {"code": "restore_target_exists"}
    assert target.read_bytes() == b"competing file"


def _freeze(monkeypatch, now):
    """Run the following backup commands at a fixed UTC moment."""

    class Clock(datetime):
        """Replace only the current time and keep parsing and arithmetic."""

        @classmethod
        def now(cls, tz=None):
            """Return the chosen instant in the requested zone."""
            return now.astimezone(tz)

    monkeypatch.setattr(backup, "datetime", Clock)


def test_retention_keeps_the_newest_copy_without_new_bookings(journal, r2_client, capsys, monkeypatch):
    """AC6: months without a booking never delete the last copy of the journal."""
    live, _, spool = journal
    start = datetime(2026, 8, 31, 12, 0, tzinfo=UTC)
    _freeze(monkeypatch, start)
    _import(capsys, live)
    _freeze(monkeypatch, start + timedelta(hours=1))
    assert _command(capsys, "backup") == {"code": "backup_complete"}
    newest = max(file.name for file in spool.glob("*.enc"))
    _freeze(monkeypatch, start + timedelta(days=90))
    assert _command(capsys, "backup", "--pending") == {"code": "backup_complete"}
    assert [file.name for file in spool.glob("*.enc")] == [newest]
    assert set(r2_client.objects) == {PREFIX + newest}


def test_retention_utc_boundaries_pagination_and_prefix(journal, r2_client, capsys, monkeypatch):
    """AC6: keep recent and daily copies locally and remotely, ignoring other object names."""
    now = datetime(2026, 8, 31, 12, 0, tzinfo=UTC)
    _freeze(monkeypatch, now)
    _, _, spool = journal
    spool.mkdir(mode=0o700)
    keep, remove = set(), set()
    for age, expected in (
        (timedelta(hours=1), keep), (timedelta(hours=47), keep), (timedelta(hours=48), keep),
        (timedelta(hours=48, seconds=1), remove), (timedelta(days=3), keep),
        (timedelta(days=3, hours=1), remove), (timedelta(days=29, hours=12), keep),
        (timedelta(days=29, hours=12, seconds=1), remove),
    ):
        name = f"journal-{now - age:%Y%m%dT%H%M%S%fZ}-{'a' * 32}.sqlite.gz.enc"
        expected.add(name)
        (spool / name).touch()
        r2_client.objects[PREFIX + name] = b"synthetic object"
    r2_client.page_size = 2
    outside = {"backup/" + min(remove), "elsewhere/" + min(remove), PREFIX + "manual/" + min(remove)}
    for name in outside:
        r2_client.objects[name] = b"other object"
    malformed = f"journal-20280231T123456123456Z-{'a' * 32}.sqlite.gz.enc"
    (spool / malformed).touch()
    r2_client.objects[PREFIX + malformed] = b"bad timestamp"
    assert _command(capsys, "backup", "--pending") == {"code": "backup_complete"}
    assert {file.name for file in spool.glob("*.enc")} == keep | {malformed}
    assert set(r2_client.objects) == {PREFIX + name for name in keep | {malformed}} | outside


def test_restored_previous_schema_can_upgrade(tmp_path, paths, r2_client, capsys, monkeypatch):
    """A copy from before a schema upgrade stays usable with the newer code and keeps its rows."""
    live, key = paths
    target = live.with_name("recovered.sqlite")
    scripts = tmp_path / "schema4"
    scripts.mkdir()
    for script in sorted(database._MIGRATIONS_DIR.glob("*.sql"))[:4]:
        shutil.copy(script, scripts)
    with monkeypatch.context() as previous:
        previous.setattr(database, "_MIGRATIONS_DIR", scripts)
        # A schema-4 writer had no activation check.
        previous.setattr(sheet_import, "active_journal_since", lambda db: None)
        with closing(open_journal(live, create=True)):
            pass
        _command(capsys, "backup-key", "--create", key)
        assert _import(capsys, live)["backup"] == "backup_complete"
        with closing(open_journal(live)) as db:
            rows = db.execute("SELECT * FROM buchung").fetchall()
    download = _download(live, r2_client)
    with closing(open_journal(live)):
        pass
    assert _command(capsys, "restore-check", download) == {"code": "restore_checked", "newer_bookings": 0}
    assert _command(capsys, "restore", download, target) == {"code": "restored"}
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (4,)
        assert db.execute("SELECT * FROM buchung").fetchall() == rows
    with closing(open_journal(target)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (len(list(database._MIGRATIONS_DIR.glob("*.sql"))),)
        assert db.execute("SELECT * FROM buchung").fetchall() == rows
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), db:
            db.execute("DELETE FROM instrument")
        with pytest.raises(sqlite3.IntegrityError, match="buchung_update"), db:
            db.execute("UPDATE buchung SET stueck = '1'")
