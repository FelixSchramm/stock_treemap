"""Map verified product identities to opaque account IDs and their approval in a private SQLite file."""

import os
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from .session import VerifiedIdentity

_APPLICATION_ID = 0x49444D50  # IDMP
_SCHEMA_VERSION = 2
_DATABASE_NAME = "identity.sqlite3"
_SCHEMA = """CREATE TABLE account_mapping (
    product_key TEXT NOT NULL CHECK (length(product_key) > 0),
    issuer TEXT NOT NULL CHECK (length(issuer) > 0),
    subject TEXT NOT NULL CHECK (length(subject) > 0),
    account_id TEXT NOT NULL UNIQUE CHECK (length(account_id) = 32 AND account_id NOT GLOB '*[^0-9a-f]*'),
    PRIMARY KEY (product_key, issuer, subject)
) STRICT"""
# A separate table, so the update from version 1 only adds and never rewrites the ID mapping.
_APPROVAL_SCHEMA = """CREATE TABLE account_approval (
    account_id TEXT PRIMARY KEY,
    state TEXT NOT NULL CHECK (state IN ('waiting', 'approved', 'rejected', 'blocked')),
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    created_at TEXT NOT NULL
) STRICT"""


class IdentityStoreError(RuntimeError):
    """The account database is unavailable or has an incompatible format."""


class AccountState(StrEnum):
    """Whether the owner has let an account in."""

    WAITING = "waiting"
    APPROVED = "approved"
    REJECTED = "rejected"
    BLOCKED = "blocked"


@dataclass(frozen=True, slots=True)
class Account:
    """One account as the owner sees it before deciding, without any of its data."""

    account_id: str
    subject: str = field(repr=False)
    name: str = field(repr=False)
    email: str = field(repr=False)
    created_at: str
    state: AccountState


class AccountRepository(Protocol):
    """Application-owned account mapping, independent of provider and storage."""

    def get_or_create(self, principal: VerifiedIdentity, /) -> str:
        """Return the immutable account ID for a verified principal of this product.

        A new account waits for approval. Name and mail address follow the latest sign-in.

        :param principal: Identity obtained from server-side session verification.
        :return: Opaque account ID without any permission information.
        :raises ValueError: The principal is invalid for this repository.
        :raises IdentityStoreError: The mapping could not be read or committed.
        """
        ...

    def state(self, account_id: str, /) -> AccountState:
        """Return the approval state; an account without a decision record is waiting.

        :param account_id: Opaque ID returned by ``get_or_create``.
        :return: Current state.
        :raises IdentityStoreError: The state could not be read.
        """
        ...

    def accounts(self) -> list[Account]:
        """List this product's accounts with an approval record, newest first.

        :return: Accounts of the configured product and issuer only.
        :raises IdentityStoreError: The accounts could not be read.
        """
        ...

    def set_state(self, account_id: str, state: AccountState, /) -> bool:
        """Record the owner's decision for one account of this product.

        :param account_id: Opaque ID as listed by ``accounts``.
        :param state: New state.
        :return: False if this product has no such account.
        :raises IdentityStoreError: The decision could not be committed.
        """
        ...


def _valid_identifier(value: object) -> bool:
    """Accept only nonempty printable identifiers without surrounding whitespace."""
    return isinstance(value, str) and value != "" and value.isprintable() and value == value.strip()


def _private_mode(info: os.stat_result, forbidden_bits: int) -> bool:
    """Check ownership and access bits on platforms with POSIX permissions."""
    return os.name != "posix" or (info.st_uid == os.getuid() and not info.st_mode & forbidden_bits)


def _resolve_path(path: Path) -> Path:
    """Resolve existing path components without requiring the final directory to exist."""
    try:
        return path.resolve()
    except (RuntimeError, ValueError):
        raise IdentityStoreError("Der Pfad der Kontozuordnung ist ungültig.") from None


def _prepare_database(directory: Path, forbidden_roots: tuple[Path, ...]) -> Path:
    """Open a dedicated private location without following aliases or overwriting files."""
    if not directory.is_absolute() or directory != _resolve_path(directory):
        raise IdentityStoreError("Die Kontozuordnung benötigt ein absolutes Verzeichnis ohne Verweise.")
    if any(directory.is_relative_to(root) or root.is_relative_to(directory) for root in forbidden_roots):
        raise IdentityStoreError("Das Verzeichnis überschneidet sich mit einer anderen Ablage.")
    for part in (directory, *directory.parents):
        if (
            part.name in {"static", "public", "snapshot", "snapshots", "demo_snapshot"}
            or part.name.endswith(".snapshot")
            or (part / "manifest.json").exists()
        ):
            raise IdentityStoreError("Die Kontozuordnung benötigt ein separates privates Verzeichnis.")

    directory.mkdir(mode=0o700, exist_ok=True)
    if not _private_mode(directory.lstat(), 0o077):
        raise IdentityStoreError("Die Berechtigungen der Kontozuordnung sind zu weit gefasst.")

    database = directory / _DATABASE_NAME
    try:
        fd = os.open(database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass  # Another request may have created the file before acquiring the writer lock.
    else:
        os.close(fd)

    for suffix in ("", "-journal", "-wal", "-shm"):
        path = database.with_name(f"{database.name}{suffix}")
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path == database:
                raise
            continue  # SQLite may have removed a sidecar after another transaction.
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not _private_mode(info, 0o177):
            raise IdentityStoreError("Die Dateien der Kontozuordnung sind nicht privat.")
    return database


def _ensure_schema(db: sqlite3.Connection) -> None:
    """Initialize an empty version-zero file, update version 1 or accept only the current schema."""
    version = db.execute("PRAGMA user_version").fetchone()[0]
    application = db.execute("PRAGMA application_id").fetchone()[0]
    schema = [row[0] for row in db.execute("SELECT sql FROM sqlite_schema WHERE sql IS NOT NULL")]
    if (version, application, schema) == (0, 0, []):
        db.execute(_SCHEMA)
        db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
    elif (version, application, schema) != (1, _APPLICATION_ID, [_SCHEMA]):
        if (version, application, schema) != (_SCHEMA_VERSION, _APPLICATION_ID, [_SCHEMA, _APPROVAL_SCHEMA]):
            raise IdentityStoreError("Das Schema der Kontozuordnung wird nicht unterstützt.")
        return
    db.execute(_APPROVAL_SCHEMA)
    db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")


class SqliteAccountRepository:
    """Keep standalone account data in a short SQLite transaction per sign-in."""

    def __init__(
        self,
        directory: Path,
        *,
        product_key: str,
        issuer: str,
        forbidden_roots: tuple[Path, ...],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Configure the store without opening or creating any files.

        :param directory: Absolute directory dedicated to the identity database.
        :param product_key: Product selected by the server configuration.
        :param issuer: Canonical issuer for this product's configured provider project.
        :param forbidden_roots: Absolute roots of the host's public and other data stores.
        :param clock: Aware current time, recorded when an account first appears.
        """
        if not _valid_identifier(product_key) or not _valid_identifier(issuer):
            raise ValueError("Produkt oder Aussteller der Kontozuordnung ist ungültig.")
        if any(not root.is_absolute() for root in forbidden_roots):
            raise IdentityStoreError("Die Kontozuordnung benötigt absolute Ausschlusspfade.")
        self._directory = directory
        self._product_key = product_key
        self._issuer = issuer
        self._forbidden_roots = forbidden_roots
        self._clock = clock

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Open the checked private database for one committed or rolled back transaction."""
        try:
            forbidden_roots = tuple(_resolve_path(root) for root in self._forbidden_roots)
            database = _prepare_database(self._directory, forbidden_roots)
            with closing(sqlite3.connect(database)) as db, db:
                # Serialize first use (including schema creation) across independent connections.
                db.execute("BEGIN IMMEDIATE")
                _ensure_schema(db)
                yield db
        except (OSError, sqlite3.Error):
            raise IdentityStoreError("Die Kontozuordnung ist derzeit nicht verfügbar.") from None

    def get_or_create(self, principal: VerifiedIdentity, /) -> str:
        """Validate the verified principal before reading or writing any account data."""
        if (
            not isinstance(principal, VerifiedIdentity)
            or principal.email_verified is not True
            or principal.product_key != self._product_key
            or principal.issuer != self._issuer
            or not _valid_identifier(principal.subject)
        ):
            raise ValueError("Die Identität ist für diese Kontozuordnung ungültig.")

        key = (self._product_key, self._issuer, principal.subject)
        with self._transaction() as db:
            row = db.execute(
                "SELECT account_id FROM account_mapping WHERE product_key = ? AND issuer = ? AND subject = ?",
                key,
            ).fetchone()
            account_id = row[0] if row is not None else uuid4().hex
            if row is None:
                db.execute(
                    "INSERT INTO account_mapping (product_key, issuer, subject, account_id) VALUES (?, ?, ?, ?)",
                    (*key, account_id),
                )
            db.execute(
                "INSERT INTO account_approval (account_id, state, name, email, created_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT (account_id) DO UPDATE SET name = excluded.name, email = excluded.email",
                (account_id, AccountState.WAITING, principal.name, principal.email,
                 self._clock().astimezone(UTC).isoformat(timespec="seconds")),
            )
            return account_id

    def state(self, account_id: str, /) -> AccountState:
        """Read one decision; a version-1 mapping has none until its next sign-in."""
        with self._transaction() as db:
            row = db.execute("SELECT state FROM account_approval WHERE account_id = ?", (account_id,)).fetchone()
        return AccountState(row[0]) if row is not None else AccountState.WAITING

    def accounts(self) -> list[Account]:
        """List only accounts of the configured product and issuer."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT account_id, subject, name, email, created_at, state "
                "FROM account_mapping JOIN account_approval USING (account_id) "
                "WHERE product_key = ? AND issuer = ? ORDER BY created_at DESC, account_id",
                (self._product_key, self._issuer),
            ).fetchall()
        return [Account(*row[:5], AccountState(row[5])) for row in rows]

    def set_state(self, account_id: str, state: AccountState, /) -> bool:
        """Change a decision without reaching into another product that shares the file."""
        with self._transaction() as db:
            return db.execute(
                "UPDATE account_approval SET state = ? WHERE account_id IN (SELECT account_id FROM account_mapping "
                "WHERE account_id = ? AND product_key = ? AND issuer = ?)",
                (AccountState(state), account_id, self._product_key, self._issuer),
            ).rowcount == 1
