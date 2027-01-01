"""Exercise the identity repository with synthetic principals and disposable SQLite files."""

import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest

from portfolio_dashboard.identity import store as identity_store
from portfolio_dashboard.identity.session import VerifiedIdentity
from portfolio_dashboard.identity.store import (
    AccountRepository,
    AccountState,
    IdentityStoreError,
    SqliteAccountRepository,
)

_TREE = VerifiedIdentity("https://issuer.example.test/tree", "synthetic-subject", "test-tree", True)
_OTHER = replace(_TREE, subject="second-synthetic-subject")
_FILENAME = "identity.sqlite3"


def _store(directory, *, expected=_TREE, forbidden_roots=()) -> SqliteAccountRepository:
    """Set up a product repository with synthetic configuration."""
    return SqliteAccountRepository(
        directory, product_key=expected.product_key, issuer=expected.issuer, forbidden_roots=forbidden_roots,
    )


def _verified_profile(profile):
    """Stand in for a provider that returns only its verified identity contract."""
    return replace(_TREE, subject=profile["sub"], email_verified=profile["email_verified"])


def test_concurrent_first_sign_ins_share_one_account(tmp_path, monkeypatch):
    """Start two transactions from independent connections against the uninitialized file."""
    directory = tmp_path / "accounts"
    ready = Barrier(2)
    real_connect = sqlite3.connect

    def connect(*args, **kwargs):
        """Hold both connections open before either transaction starts."""
        connection = real_connect(*args, **kwargs)
        ready.wait(timeout=5)
        return connection

    with monkeypatch.context() as patch, ThreadPoolExecutor(max_workers=2) as pool:
        patch.setattr(sqlite3, "connect", connect)
        first = pool.submit(_store(directory).get_or_create, _TREE)
        second = pool.submit(_store(directory).get_or_create, _TREE)
        account_id = first.result(timeout=10)
        assert account_id == second.result(timeout=10)

    with closing(sqlite3.connect(directory / _FILENAME)) as db:
        assert db.execute("SELECT account_id FROM account_mapping").fetchall() == [(account_id,)]


def test_restart_duplicate_submission_and_profile_changes(tmp_path):
    """Keep the same ID across repository instances and ignore all profile metadata."""
    directory = tmp_path / "accounts"
    profile = {
        "sub": _TREE.subject, "email_verified": True, "email": "first@example.test", "name": "Same Name",
        "token": "synthetic-token", "password": "synthetic-password", "role": "synthetic-owner",
    }
    repository: AccountRepository = _store(directory)
    account_id = repository.get_or_create(_verified_profile(profile))
    assert re.fullmatch(r"[0-9a-f]{32}", account_id)
    assert repository.get_or_create(_verified_profile(profile)) == account_id

    restarted: AccountRepository = _store(directory)
    assert restarted.get_or_create(_verified_profile(profile | {"email": "updated@example.test"})) == account_id
    assert restarted.get_or_create(_verified_profile(profile | {"sub": _OTHER.subject})) != account_id
    with closing(sqlite3.connect(directory / _FILENAME)) as db:
        assert [row[1] for row in db.execute("PRAGMA table_info(account_mapping)")] == [
            "product_key", "issuer", "subject", "account_id",
        ]
        assert db.execute("SELECT * FROM account_mapping WHERE account_id = ?", (account_id,)).fetchone() == (
            _TREE.product_key, _TREE.issuer, _TREE.subject, account_id,
        )


@pytest.mark.parametrize("issuer", [_TREE.issuer, "https://issuer.example.test/book"])
def test_products_with_matching_subjects_have_distinct_ids(tmp_path, issuer):
    """Prove product isolation even when the subject and issuer both match."""
    directory = tmp_path / "accounts"
    book = replace(_TREE, product_key="test-book", issuer=issuer)
    tree_store = _store(directory)
    book_store = _store(directory, expected=book)
    assert tree_store.get_or_create(_TREE) != book_store.get_or_create(book)
    with pytest.raises(ValueError):
        tree_store.get_or_create(book)


@pytest.mark.parametrize("principal", [
    None,
    {"subject": _TREE.subject, "email_verified": True, "role": "synthetic-owner"},
    replace(_TREE, email_verified=False),
    replace(_TREE, email_verified=1),
    replace(_TREE, product_key="test-book"),
    replace(_TREE, issuer="https://issuer.example.test/other-project"),
    replace(_TREE, subject=None),
    replace(_TREE, subject=""),
    replace(_TREE, subject=" padded"),
    replace(_TREE, subject="subject\0"),
    replace(_TREE, subject="\ud800"),
])
def test_invalid_principal_is_rejected_before_storage(tmp_path, principal):
    """Even creating the storage directory must follow principal validation."""
    directory = tmp_path / "accounts"
    with pytest.raises(ValueError, match="Identität"):
        _store(directory).get_or_create(principal)
    assert not directory.exists()


def test_invalid_store_configuration(tmp_path):
    """Fail early if host configuration omits a binding or uses a relative root."""
    with pytest.raises(ValueError, match="Produkt oder Aussteller"):
        _store(tmp_path, expected=replace(_TREE, issuer=""))
    with pytest.raises(IdentityStoreError, match="absolute Ausschlusspfade"):
        _store(tmp_path, forbidden_roots=(Path("relative"),))


def test_v0_upgrade_preserves_committed_row_and_enforces_constraints(tmp_path):
    """Set up a real empty v0 database, then reopen it with its original row intact."""
    directory = tmp_path / "accounts"
    directory.mkdir(mode=0o700)
    database = directory / _FILENAME
    database.touch(mode=0o600)
    with closing(sqlite3.connect(database)) as db:
        db.execute("VACUUM")
        assert db.execute("PRAGMA user_version").fetchone() == (0,)

    account_id = _store(directory).get_or_create(_TREE)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (2,)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
        insert = "INSERT INTO account_mapping VALUES (?, ?, ?, ?)"
        for row in (
            (_TREE.product_key, _TREE.issuer, _TREE.subject, "1" * 32),
            (_TREE.product_key, _TREE.issuer, _OTHER.subject, account_id),
            (_TREE.product_key, _TREE.issuer, None, "1" * 32),
            (_TREE.product_key, _TREE.issuer, "", "1" * 32),
            (_TREE.product_key, _TREE.issuer, _OTHER.subject, "malformed"),
        ):
            with pytest.raises(sqlite3.IntegrityError), db:
                db.execute(insert, row)
        assert db.execute("SELECT account_id FROM account_mapping").fetchall() == [(account_id,)]
    assert _store(directory).get_or_create(_TREE) == account_id


@pytest.mark.parametrize("initialized", [False, True])
def test_failed_commit_rolls_back_schema_and_rows(tmp_path, monkeypatch, initialized):
    """Deny SQLite's COMMIT and verify previous rows survive and retry succeeds."""
    directory = tmp_path / "accounts"
    repository = _store(directory)
    account_id = repository.get_or_create(_TREE) if initialized else None
    real_connect = sqlite3.connect

    def authorize(action, operation, *_):
        """Allow the pending writes and fail only at commit."""
        if action == sqlite3.SQLITE_TRANSACTION and operation == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    def connect(*args, **kwargs):
        """Install the failure on just the repository's connection."""
        connection = real_connect(*args, **kwargs)
        connection.set_authorizer(authorize)
        return connection

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect)
        with pytest.raises(IdentityStoreError, match="nicht verfügbar"):
            repository.get_or_create(_OTHER)

    with closing(sqlite3.connect(directory / _FILENAME)) as db:
        if initialized:
            assert db.execute("SELECT account_id FROM account_mapping").fetchall() == [(account_id,)]
        else:
            assert db.execute("PRAGMA user_version").fetchone() == (0,)
            assert db.execute("PRAGMA application_id").fetchone() == (0,)
            assert db.execute("SELECT name FROM sqlite_schema").fetchall() == []
    assert _store(directory).get_or_create(_OTHER) != account_id


def _version_one(directory):
    """Write the database as the previous program version left it, with one mapping."""
    directory.mkdir(mode=0o700)
    database = directory / _FILENAME
    database.touch(mode=0o600)
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(identity_store._SCHEMA)
        db.execute(f"PRAGMA application_id = {identity_store._APPLICATION_ID}")
        db.execute("PRAGMA user_version = 1")
        db.execute("INSERT INTO account_mapping VALUES (?, ?, ?, ?)", (
            _TREE.product_key, _TREE.issuer, _TREE.subject, "1" * 32,
        ))
    return database


def test_version_one_keeps_its_ids_and_waits_for_approval(tmp_path):
    """#601: the update only adds; an account from before it is not let in silently."""
    directory = tmp_path / "accounts"
    _version_one(directory)
    repository = _store(directory)
    assert repository.state("1" * 32) is AccountState.WAITING
    assert repository.accounts() == []  # No name or address until the account signs in again.
    assert repository.get_or_create(_TREE) == "1" * 32
    [account] = repository.accounts()
    assert (account.account_id, account.state) == ("1" * 32, AccountState.WAITING)


def test_a_failed_update_leaves_version_one_untouched(tmp_path, monkeypatch):
    """#601: table and version number commit together or not at all."""
    directory = tmp_path / "accounts"
    database = _version_one(directory)
    real_connect = sqlite3.connect

    def connect(*args, **kwargs):
        """Refuse the commit of the update."""
        connection = real_connect(*args, **kwargs)
        connection.set_authorizer(lambda action, operation, *_: (
            sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_TRANSACTION and operation == "COMMIT"
            else sqlite3.SQLITE_OK
        ))
        return connection

    with monkeypatch.context() as patch:
        patch.setattr(sqlite3, "connect", connect)
        with pytest.raises(IdentityStoreError, match="nicht verfügbar"):
            _store(directory).state("1" * 32)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert db.execute("SELECT name FROM sqlite_schema WHERE type = 'table'").fetchall() == [("account_mapping",)]


def test_new_accounts_wait_until_a_decision_that_later_sign_ins_keep(tmp_path):
    """#601 AC1/AC3: state, first date and latest profile; only the decision changes the state."""
    directory = tmp_path / "accounts"
    clock = [datetime(2027, 1, 1, 12, 30, tzinfo=UTC)]
    repository = SqliteAccountRepository(
        directory, product_key=_TREE.product_key, issuer=_TREE.issuer, forbidden_roots=(), clock=lambda: clock[0],
    )
    first = repository.get_or_create(replace(_TREE, name="Synthetic Name", email="first@example.test"))
    clock[0] += timedelta(days=1)
    second = repository.get_or_create(_OTHER)
    assert repository.state(first) is repository.state(second) is AccountState.WAITING

    for state in (AccountState.APPROVED, AccountState.REJECTED, AccountState.BLOCKED):
        assert repository.set_state(first, state) is True
        assert repository.state(first) is state
    repository.get_or_create(replace(_TREE, name="New Name", email="second@example.test"))
    newest, oldest = repository.accounts()
    assert (newest.account_id, newest.created_at) == (second, "2027-01-02T12:30:00+00:00")
    assert (oldest.account_id, oldest.subject, oldest.name, oldest.email, oldest.created_at, oldest.state) == (
        first, _TREE.subject, "New Name", "second@example.test", "2027-01-01T12:30:00+00:00", AccountState.BLOCKED,
    )
    assert "second@example.test" not in repr(oldest) and "New Name" not in repr(oldest)

    assert repository.set_state("f" * 32, AccountState.APPROVED) is False
    with pytest.raises(ValueError):
        repository.set_state(first, "owner")
    assert repository.state(first) is AccountState.BLOCKED


def test_a_shared_file_keeps_each_products_accounts_apart(tmp_path):
    """#601 AC4: one product neither lists nor decides the accounts of another."""
    directory = tmp_path / "accounts"
    book = replace(_TREE, product_key="test-book")
    tree_store, book_store = _store(directory), _store(directory, expected=book)
    tree_id, book_id = tree_store.get_or_create(_TREE), book_store.get_or_create(book)
    assert [account.account_id for account in tree_store.accounts()] == [tree_id]
    assert tree_store.set_state(book_id, AccountState.APPROVED) is False
    assert book_store.state(book_id) is AccountState.WAITING


@pytest.mark.parametrize("statement", [
    "PRAGMA user_version = 3", "PRAGMA user_version = 1", "PRAGMA user_version = 0", "PRAGMA application_id = 42",
    "ALTER TABLE account_mapping ADD COLUMN role TEXT", "DROP TABLE account_approval",
])
def test_unsupported_schema_is_left_intact(tmp_path, statement):
    """Refuse unknown formats without changing even their existing data bytes."""
    directory = tmp_path / "accounts"
    _store(directory).get_or_create(_TREE)
    database = directory / _FILENAME
    with closing(sqlite3.connect(database)) as db, db:
        db.execute(statement)
    before = database.read_bytes()
    with pytest.raises(IdentityStoreError, match="Schema"):
        _store(directory).get_or_create(_OTHER)
    assert database.read_bytes() == before


@pytest.mark.parametrize("root", ["static", "demo_snapshot", "release.snapshot", "published"])
def test_public_or_snapshot_path_is_never_created(tmp_path, root):
    """Reject both recognizable paths and snapshot roots identified by their manifest."""
    parent = tmp_path / root
    parent.mkdir()
    if root == "published":
        (parent / "manifest.json").write_text("{}")
    directory = parent / "accounts"
    with pytest.raises(IdentityStoreError):
        _store(directory).get_or_create(_TREE)
    assert not directory.exists()


def test_configured_roots_are_refused_before_any_file_is_created(tmp_path):
    """Keep mappings out of host-defined locations even before they are initialized."""
    directory = tmp_path / "runtime" / "accounts"
    for root in (directory.parent, directory, directory / "nested"):
        with pytest.raises(IdentityStoreError, match="anderen Ablage"):
            _store(directory, forbidden_roots=(root,)).get_or_create(_TREE)
    assert not directory.parent.exists()


def test_relative_and_symlinked_directories_are_rejected(tmp_path):
    """Refuse implicit paths and aliases before SQLite opens a file."""
    target = tmp_path / "static"
    target.mkdir()
    alias = tmp_path / "accounts"
    alias.symlink_to(target, target_is_directory=True)
    for directory in (Path("relative"), alias):
        with pytest.raises(IdentityStoreError, match="Verzeichnis ohne Verweise"):
            _store(directory).get_or_create(_TREE)
    assert not (target / _FILENAME).exists()


@pytest.mark.parametrize("bad_name", ["loop", "invalid\0path"])
@pytest.mark.parametrize("as_exclusion", [False, True])
def test_unresolvable_paths_fail_before_creating_storage(tmp_path, bad_name, as_exclusion):
    """Report an invalid directory or exclusion through the storage error contract."""
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    bad_path = tmp_path / bad_name
    directory = tmp_path / "accounts" if as_exclusion else bad_path
    with pytest.raises(IdentityStoreError, match="Pfad"):
        _store(directory, forbidden_roots=(bad_path,) if as_exclusion else ()).get_or_create(_TREE)
    assert list(tmp_path.iterdir()) == [loop]


def test_public_permissions_are_refused(tmp_path):
    """Check both the created file modes and rejection of overbroad permissions."""
    directory = tmp_path / "accounts"
    _store(directory).get_or_create(_TREE)
    database = directory / _FILENAME
    assert directory.stat().st_mode & 0o777 == 0o700
    assert database.stat().st_mode & 0o777 == 0o600
    directory.chmod(0o755)
    with pytest.raises(IdentityStoreError, match="Berechtigungen"):
        _store(directory).get_or_create(_OTHER)
    directory.chmod(0o700)
    database.chmod(0o644)
    with pytest.raises(IdentityStoreError, match="nicht privat"):
        _store(directory).get_or_create(_OTHER)


@pytest.mark.parametrize("filename", [_FILENAME, _FILENAME + "-journal"])
def test_database_and_sqlite_sidecars_cannot_be_symlinks(tmp_path, filename):
    """Never pass an aliased database or journal to SQLite."""
    directory = tmp_path / "accounts"
    directory.mkdir(mode=0o700)
    target = tmp_path / "unrelated"
    target.write_text("synthetic")
    (directory / filename).symlink_to(target)
    with pytest.raises(IdentityStoreError, match="nicht privat"):
        _store(directory).get_or_create(_TREE)
    assert target.read_text() == "synthetic"
