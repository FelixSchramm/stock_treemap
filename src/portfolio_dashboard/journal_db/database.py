"""Open the private SQLite journal and bring it to the newest schema version.

The numbered files in ``migrations/`` define the schema and ``PRAGMA user_version`` counts the applied ones.
Location rules, upgrade and recovery: ``docs/JOURNAL_DB.md`` and ADR 0018.
"""

import os
import sqlite3
import stat
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from portfolio_dashboard.ledger import TransactionKind

from .rules import booking_check_value

_APPLICATION_ID = 0x4A4F5552  # JOUR
_BUSY_TIMEOUT_SECONDS = 5.0
_MIGRATIONS_DIR = Path(__file__).with_name("migrations")
_PACKAGE_DIR = Path(__file__).resolve().parents[1]
_SNAPSHOT_SETTINGS = ("PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR")
_PUBLIC_NAMES = frozenset({"static", "public", "snapshot", "snapshots", "demo_snapshot"})


class JournalDbError(Exception):
    """The journal database cannot be used; the message never names its path."""


def configured_journal_path(environ: Mapping[str, str] | None = None) -> Path | None:
    """Read ``JOURNAL_DB_FILE``, which turns the journal database on.

    :param environ: Environment to read; the process environment by default.
    :return: Configured path, not yet checked, or None while the feature is off.
    """
    value = (os.environ if environ is None else environ).get("JOURNAL_DB_FILE", "").strip()
    return Path(value) if value else None


def _check_location(path: Path) -> None:
    """Refuse code, checkouts, web files and snapshot folders.

    :param path: Resolved absolute path of the database.
    :raises JournalDbError: The path lies in one of these places.
    """
    roots = [_PACKAGE_DIR]
    for name in _SNAPSHOT_SETTINGS:
        if value := os.environ.get(name, "").strip():
            roots.append(Path(value).expanduser().resolve())
    if any(path.is_relative_to(root) for root in roots) or any(
        part.name in _PUBLIC_NAMES
        or part.name.endswith(".snapshot")
        or (part / "manifest.json").exists()
        # A worktree has a .git file; an unpacked application has no Git data at all.
        or (part / ".git").is_file()
        or (part / ".git" / "HEAD").is_file()
        or ((part / "app.py").is_file() and (part / "pyproject.toml").is_file())
        for part in path.parents
    ):
        raise JournalDbError(
            "Die Journaldatenbank muss außerhalb von Repository, Web-Dateien und Snapshot-Ordnern liegen."
        )


def _is_private(info: os.stat_result, forbidden_bits: int) -> bool:
    """Check that the current user owns a file or directory and nobody else may use it.

    :param info: Result of ``lstat``.
    :param forbidden_bits: Mode bits that must not be set.
    :return: Whether owner and mode are acceptable.
    """
    return info.st_uid == os.getuid() and not info.st_mode & forbidden_bits


def _prepare_file(path: Path, create: bool) -> None:
    """Check location and access rights and create a missing private file when asked.

    :param path: Configured database path.
    :param create: Whether a missing file and its directory may be created.
    :raises JournalDbError: The path or an existing file is refused.
    """
    if not path.is_absolute() or path != path.resolve():
        raise JournalDbError("Die Journaldatenbank benötigt einen absoluten Pfad ohne Verweise.")
    _check_location(path)
    if create:
        path.parent.mkdir(mode=0o700, exist_ok=True)
    elif not path.exists():
        raise JournalDbError("Die Journaldatenbank fehlt; sie entsteht nur durch ausdrückliches Anlegen.")
    refused = "Die Journaldatenbank ist nicht privat; nötig sind Verzeichnis 0700 und Datei 0600."
    if not _is_private(path.parent.lstat(), 0o077):
        raise JournalDbError(refused)
    if create:
        with suppress(FileExistsError):
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            info = path.with_name(f"{path.name}{suffix}").lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not _is_private(info, 0o177):
            raise JournalDbError(refused)


def _load_migrations() -> list[str]:
    """Read the migration files in version order.

    :return: SQL scripts; index 0 leads to version 1.
    :raises JournalDbError: The numbers do not run from 1 without gaps or duplicates.
    """
    files = sorted(_MIGRATIONS_DIR.glob("*.sql"))
    numbers = [int(file.name.split("_", 1)[0]) for file in files]
    if not files or numbers != list(range(1, len(files) + 1)):
        raise JournalDbError("Die Migrationen der Journaldatenbank sind nicht lückenlos nummeriert.")
    return [file.read_text(encoding="utf-8") for file in files]


def _schema_version(db: sqlite3.Connection, latest: int) -> int:
    """Return the applied version without writing anything.

    :param db: Open database.
    :param latest: Newest version this code knows.
    :return: 0 for an empty file, otherwise the applied version.
    :raises JournalDbError: The file belongs to something else or is newer than the code.
    """
    # One statement, so a concurrent first migration is seen either completely or not at all.
    version, application, objects = db.execute(
        "SELECT user_version, application_id, (SELECT count(*) FROM sqlite_schema) "
        "FROM pragma_user_version, pragma_application_id"
    ).fetchone()
    if (version, application, objects) == (0, 0, 0):
        return 0
    if application != _APPLICATION_ID:
        raise JournalDbError("Die Datei ist keine Journaldatenbank.")
    if version > latest:
        raise JournalDbError("Die Journaldatenbank ist neuer als dieser Stand der App.")
    return version


def _backfill_booking_check_values(db: sqlite3.Connection) -> None:
    """Hash all schema 3 versions and refuse pre-existing active broker reference collisions."""
    collision = db.execute(
        "SELECT 1 FROM buchung_gueltig WHERE broker_ref IS NOT NULL AND broker_ref <> '' "
        "GROUP BY konto_id, broker_ref HAVING COUNT(*) > 1 LIMIT 1"
    ).fetchone()
    if collision is not None:
        raise JournalDbError("Mehrfach vergebene Broker-Referenzen verhindern die Aktualisierung.")

    update_trigger = db.execute(
        "SELECT sql FROM sqlite_schema WHERE type = 'trigger' AND name = 'buchung_update'"
    ).fetchone()[0]
    rows = db.execute(
        "SELECT konto_id, txn_id, fassung, datum, isin, art, stueck, betrag_eur FROM buchung"
    ).fetchall()
    # D1-compatible SQL cannot compute the digest. The migration lock keeps the
    # backfill and reinstatement of the append-only guard in the same commit.
    db.execute("DROP TRIGGER buchung_update")
    db.executemany(
        "UPDATE buchung SET pruefwert = ? WHERE konto_id = ? AND txn_id = ? AND fassung = ?",
        (
            (booking_check_value(date.fromisoformat(day), isin, TransactionKind(kind), Decimal(quantity),
                                 Decimal(amount) if amount is not None else None), account, txn_id, version)
            for account, txn_id, version, day, isin, kind, quantity, amount in rows
        ),
    )
    db.execute(update_trigger)


def _migrate(db: sqlite3.Connection, migrations: list[str]) -> None:
    """Apply the pending migrations, each in one transaction with its version number.

    A failure leaves the transaction open; closing the connection rolls it back.

    :param db: Connection in SQLite autocommit mode.
    :param migrations: Scripts from :func:`_load_migrations`.
    """
    latest = len(migrations)
    while _schema_version(db, latest) < latest:
        db.execute("BEGIN IMMEDIATE")
        # Another process may have migrated while this one waited for the write lock.
        version = _schema_version(db, latest)
        if version < latest:
            db.executescript(migrations[version])
            if version == 3:
                _backfill_booking_check_values(db)
            db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
            db.execute(f"PRAGMA user_version = {version + 1}")
        db.execute("COMMIT")


def active_journal_since(db: sqlite3.Connection) -> str | None:
    """Read the UTC activation marker from the caller's transaction."""
    row = db.execute("SELECT aktiv_seit FROM journal_aktiv WHERE singleton = 1").fetchone()
    return row[0] if row is not None else None


@contextmanager
def sheet_write_slot(path: Path | None) -> Iterator[None]:
    """Serialize a Sheet write with activation of the configured SQLite journal."""
    if path is None:
        yield
        return
    try:
        with closing(open_current_journal(path, read_only=False)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if active_journal_since(db) is not None:
                raise JournalDbError("Schreibzugriff auf das Sheet ist bei aktivem Datenbankjournal gesperrt.")
            yield
    except sqlite3.Error:
        raise JournalDbError("Die Aktiv-Markierung konnte nicht geprüft werden.") from None


def open_journal(path: str | Path, *, create: bool = False) -> sqlite3.Connection:
    """Open the journal database at its newest schema version.

    :param path: Absolute private location outside the repository, web files and snapshot folders.
    :param create: Create a missing file and its directory (the directory's parent must exist).
    :return: Connection with foreign keys on; the caller closes it.
    :raises JournalDbError: The location, file or version is refused, or a migration failed.
    """
    return _open_journal(path, create=create, read_only=False, upgrade=True)


def open_current_journal(path: Path, *, read_only: bool) -> sqlite3.Connection:
    """Open an initialized journal for import without creating or migrating it."""
    return _open_journal(path, create=False, read_only=read_only, upgrade=False)


def _open_journal(path: str | Path, *, create: bool, read_only: bool, upgrade: bool) -> sqlite3.Connection:
    """Share journal location, access and connection checks across opening modes."""
    try:
        path = Path(path)
        _prepare_file(path, create)
        # mode=rw: SQLite itself never creates a file with its default permissions.
        mode = "ro" if read_only else "rw"
        db = sqlite3.connect(
            f"{path.as_uri()}?mode={mode}", uri=True, timeout=_BUSY_TIMEOUT_SECONDS, autocommit=True
        )
        try:
            db.execute("PRAGMA foreign_keys = ON")
            migrations = _load_migrations()
            if upgrade:
                _migrate(db, migrations)
            elif _schema_version(db, len(migrations)) != len(migrations):
                raise JournalDbError("Die Journaldatenbank benötigt vor dem Import das aktuelle Schema.")
            # Callers get the usual implicit transactions, so ``with db:`` commits and rolls back.
            db.autocommit = sqlite3.LEGACY_TRANSACTION_CONTROL
        except BaseException:
            db.close()
            raise
    except (OSError, RuntimeError, ValueError, InvalidOperation, sqlite3.Error):
        raise JournalDbError("Die Journaldatenbank konnte nicht geöffnet oder aktualisiert werden.") from None
    return db
