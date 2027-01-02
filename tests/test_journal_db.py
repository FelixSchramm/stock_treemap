"""Journal database: private location, versioned migrations and the SQL that D1 accepts.

Every database is a synthetic file below ``tmp_path``; the configured one is never opened.
"""

import os
import re
import shutil
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import pytest

from portfolio_dashboard.journal_db import (
    JournalDbError,
    configured_journal_path,
    database,
    open_journal,
)

_SHIPPED = database._MIGRATIONS_DIR
_LATEST = len(list(_SHIPPED.glob("*.sql")))

# Comments and string literals, so that their words are not taken for SQL.
_NOISE = re.compile(r"--[^\n]*|/\*.*?(?:\*/|\Z)|'(?:[^']|'')*'", re.DOTALL)
_DENIED_FIRST_WORD = re.compile(r"(ATTACH|DETACH|VACUUM|BEGIN|COMMIT|END|ROLLBACK|SAVEPOINT|RELEASE)\b", re.I)
_DENIED_ANYWHERE = re.compile(r"\b(journal_mode|load_extension)\b", re.I)


@pytest.fixture(autouse=True)
def _no_host_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the host's journal and snapshot settings out of the tests."""
    for name in ("JOURNAL_DB_FILE", "PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def journal(tmp_path: Path) -> Path:
    """Path of a journal that does not exist yet."""
    return tmp_path / "journal" / "journal.db"


@pytest.fixture
def migrations(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Disposable copy of the shipped migrations that a test may extend."""
    directory = Path(shutil.copytree(_SHIPPED, tmp_path / "migrations"))
    monkeypatch.setattr(database, "_MIGRATIONS_DIR", directory)
    return directory


def _add(migrations: Path, number: int, sql: str) -> None:
    """Write one more disposable migration."""
    (migrations / f"{number:04d}_test.sql").write_text(sql, encoding="utf-8")


def _query(path: Path, sql: str) -> list[tuple]:
    """Read a file with plain SQLite, without the code under test."""
    with closing(sqlite3.connect(path)) as db:
        return db.execute(sql).fetchall()


def _refused(path: str | Path, *, create: bool = False) -> str:
    """Return the message of a refused open and check that it names no location."""
    with pytest.raises(JournalDbError) as error:
        open_journal(path, create=create)
    message = str(error.value)
    assert str(path) not in message and Path(path).name not in message and "/" not in message
    assert error.value.__cause__ is None
    return message


def _create(path: Path) -> None:
    """Create a journal and close it again."""
    open_journal(path, create=True).close()


def test_new_journal_is_private_and_reopening_changes_nothing(journal: Path) -> None:
    with closing(open_journal(journal, create=True)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (_LATEST,)
        assert db.execute("PRAGMA foreign_keys").fetchone() == (1,)
        assert db.execute("PRAGMA busy_timeout").fetchone() == (5000,)
        assert db.autocommit == sqlite3.LEGACY_TRANSACTION_CONTROL

    assert stat.S_IMODE(journal.stat().st_mode) == 0o600
    assert stat.S_IMODE(journal.parent.stat().st_mode) == 0o700
    content = journal.read_bytes()
    for create in (False, True):
        open_journal(journal, create=create).close()
        assert journal.read_bytes() == content


def test_missing_file_is_not_created_without_create(journal: Path) -> None:
    assert "fehlt" in _refused(journal)
    assert not journal.parent.exists()


@pytest.mark.parametrize("path", ["journal.db", "~/journal.db", ""])
def test_relative_path_is_refused(path: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    with pytest.raises(JournalDbError, match="absoluten Pfad"):
        open_journal(path, create=True)
    assert not list(tmp_path.iterdir())


def test_symlinks_and_parent_steps_are_refused(journal: Path) -> None:
    _create(journal)
    link = journal.with_name("link.db")
    link.symlink_to(journal)
    folder = journal.parent.with_name("alias")
    folder.symlink_to(journal.parent)

    for path in (link, folder / journal.name, journal.parent / ".." / "journal" / journal.name):
        assert "ohne Verweise" in _refused(path)


@pytest.mark.parametrize(
    "folder",
    [Path(__file__).resolve().parents[1], database._PACKAGE_DIR / "web" / "static"],
    ids=["repository", "web-static"],
)
def test_path_in_the_repository_or_web_folder_is_refused(folder: Path) -> None:
    # Without ``create``, so that a broken check cannot leave a file in the checkout.
    assert "außerhalb" in _refused(folder / "synthetic-journal.db")


@pytest.mark.parametrize(
    ("folder", "marker"),
    [
        ("static", None),
        ("public", None),
        ("snapshot", None),
        ("site.snapshot", None),
        ("published", "manifest.json"),
        ("checkout", ".git/HEAD"),
        ("worktree", ".git"),
        ("unpacked", "app.py pyproject.toml"),
    ],
)
def test_public_snapshot_and_application_folders_are_refused(tmp_path: Path, folder: str, marker: str | None) -> None:
    root = tmp_path / folder
    root.mkdir()
    for name in (marker or "").split():
        (root / name).parent.mkdir(exist_ok=True)
        (root / name).touch()

    assert "außerhalb" in _refused(root / "deep" / "journal.db", create=True)
    assert not (root / "deep").exists()


def test_installed_package_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # An installed package has no Git data or app.py above it that would refuse the path.
    monkeypatch.setattr(database, "_PACKAGE_DIR", tmp_path / "package")
    (tmp_path / "package").mkdir(mode=0o700)
    assert "außerhalb" in _refused(tmp_path / "package" / "journal.db", create=True)
    assert not list((tmp_path / "package").iterdir())


@pytest.mark.parametrize("setting", ["PORTFOLIO_SNAPSHOT_DIR", "DEPOT_SNAPSHOT_DIR"])
def test_configured_snapshot_folder_is_refused(
    tmp_path: Path, journal: Path, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    monkeypatch.setenv(setting, str(journal.parent))
    assert "außerhalb" in _refused(journal, create=True)
    assert not journal.parent.exists()


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o660, 0o700])
def test_file_open_to_others_is_refused(journal: Path, mode: int) -> None:
    _create(journal)
    journal.chmod(mode)
    assert "nicht privat" in _refused(journal)


def test_journal_of_another_user_is_refused(journal: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _create(journal)
    monkeypatch.setattr(database.os, "getuid", lambda: journal.stat().st_uid + 1)
    assert "nicht privat" in _refused(journal)


def test_open_directory_is_refused_and_gets_no_file(journal: Path) -> None:
    journal.parent.mkdir()
    journal.parent.chmod(0o750)
    assert "nicht privat" in _refused(journal, create=True)
    assert not journal.exists()


def test_hard_link_and_open_sidecar_are_refused(journal: Path) -> None:
    _create(journal)
    other = journal.with_name("other.db")
    os.link(journal, other)
    assert "nicht privat" in _refused(journal)
    other.unlink()

    sidecar = journal.with_name("journal.db-journal")
    sidecar.touch()
    sidecar.chmod(0o644)
    assert "nicht privat" in _refused(journal)


@pytest.mark.parametrize("sql", ["CREATE TABLE other(x)", "PRAGMA user_version = 1", "PRAGMA application_id = 7"])
def test_foreign_database_is_refused_unchanged(journal: Path, sql: str) -> None:
    _create(journal)
    journal.unlink()
    journal.touch(mode=0o600)
    with closing(sqlite3.connect(journal)) as db:
        db.execute(sql)
        db.commit()
    content = journal.read_bytes()

    assert "keine Journaldatenbank" in _refused(journal)
    assert journal.read_bytes() == content


def test_file_that_is_no_database_is_refused_unchanged(journal: Path) -> None:
    journal.parent.mkdir(mode=0o700)
    journal.touch(mode=0o600)
    journal.write_text("synthetic text, not a database " * 10, encoding="utf-8")
    content = journal.read_bytes()

    assert "nicht geöffnet" in _refused(journal, create=True)
    assert journal.read_bytes() == content


def test_newer_version_is_refused_unchanged(journal: Path) -> None:
    _create(journal)
    with closing(sqlite3.connect(journal)) as db:
        db.execute(f"PRAGMA user_version = {_LATEST + 1}")
    content = journal.read_bytes()

    assert "neuer" in _refused(journal)
    assert journal.read_bytes() == content


def test_upgrade_keeps_rows_and_enforces_constraints(journal: Path, migrations: Path) -> None:
    _add(
        migrations,
        _LATEST + 1,
        "CREATE TABLE parent(id INTEGER PRIMARY KEY);\n"
        "CREATE TABLE child(id INTEGER PRIMARY KEY, parent_id INTEGER NOT NULL REFERENCES parent(id));\n",
    )
    with closing(open_journal(journal, create=True)) as db, db:
        db.execute("INSERT INTO parent VALUES (1)")
        db.execute("INSERT INTO child VALUES (10, 1)")
    _add(migrations, _LATEST + 2, "ALTER TABLE child ADD COLUMN note TEXT NOT NULL DEFAULT 'synthetic';")

    with closing(open_journal(journal)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (_LATEST + 2,)
        assert db.execute("SELECT * FROM child").fetchall() == [(10, 1, "synthetic")]
        with pytest.raises(sqlite3.IntegrityError), db:
            db.execute("INSERT INTO parent VALUES (2)")
            db.execute("INSERT INTO child VALUES (11, 99, '')")
        assert db.execute("SELECT id FROM parent").fetchall() == [(1,)]
    assert _query(journal, "PRAGMA foreign_key_check") == []


@pytest.mark.parametrize(
    "broken",
    [
        "CREATE TABLE extra(x);\nDELETE FROM booking;\nTHIS IS NOT SQL;",
        "CREATE TABLE extra(x);\nDELETE FROM booking;\nINSERT INTO booking VALUES (NULL);",
    ],
    ids=["syntax", "constraint"],
)
def test_failing_migration_keeps_the_previous_version(journal: Path, migrations: Path, broken: str) -> None:
    _add(migrations, _LATEST + 1, "CREATE TABLE booking(x TEXT NOT NULL);\nINSERT INTO booking VALUES ('kept');")
    _create(journal)
    schema = _query(journal, "SELECT name FROM sqlite_schema ORDER BY name")
    _add(migrations, _LATEST + 2, broken)

    assert "nicht geöffnet oder aktualisiert" in _refused(journal)
    assert _query(journal, "PRAGMA user_version") == [(_LATEST + 1,)]
    assert _query(journal, "SELECT x FROM booking") == [("kept",)]
    assert _query(journal, "SELECT name FROM sqlite_schema ORDER BY name") == schema


def test_migration_done_by_another_process_is_not_repeated(
    journal: Path, migrations: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _add(migrations, _LATEST + 1, "CREATE TABLE once(x);")
    read_version = database._schema_version

    def overtaken(db: sqlite3.Connection, latest: int) -> int:
        version = read_version(db, latest)
        monkeypatch.setattr(database, "_schema_version", read_version)
        open_journal(journal).close()  # Migrates between this check and the write lock.
        return version

    monkeypatch.setattr(database, "_schema_version", overtaken)
    with closing(open_journal(journal, create=True)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (_LATEST + 1,)


@pytest.mark.parametrize("name", ["0001_again.sql", f"{_LATEST + 2:04d}_gap.sql", "next.sql"])
def test_migration_numbers_without_gaps(journal: Path, migrations: Path, name: str) -> None:
    (migrations / name).write_text("", encoding="utf-8")
    _refused(journal, create=True)
    assert _query(journal, "PRAGMA user_version") == [(0,)]


@pytest.mark.parametrize(("value", "expected"), [(None, None), ("  ", None), (" /srv/j.db ", Path("/srv/j.db"))])
def test_journal_is_off_without_the_setting(value: str | None, expected: Path | None) -> None:
    environ = {} if value is None else {"JOURNAL_DB_FILE": value}
    assert configured_journal_path(environ) == expected


def _statements(sql: str) -> Iterator[str]:
    """Split a script where SQLite does, so the body of a trigger stays with its statement."""
    buffer = ""
    for part in sql.split(";"):
        buffer += part + ";"
        if sqlite3.complete_statement(buffer):
            yield buffer
            buffer = ""
    yield buffer


def _denied(sql: str) -> list[str]:
    """Return the words of a script that D1 does not accept in a migration."""
    found = []
    for statement in _statements(sql):
        code = _NOISE.sub(" ", statement).strip()
        if match := _DENIED_FIRST_WORD.match(code) or _DENIED_ANYWHERE.search(code):
            found.append(match.group(1).upper())
    return found


def _compile_schema(db: sqlite3.Connection) -> None:
    """Prepare every view and write: only then does SQLite look up the functions of views and triggers."""
    for kind, name in db.execute("SELECT type, name FROM sqlite_schema WHERE type IN ('table', 'view')").fetchall():
        if kind == "view":
            db.execute(f'EXPLAIN SELECT * FROM "{name}"')
            continue
        columns = ", ".join(f'"{row[1]}" = "{row[1]}"' for row in db.execute(f'PRAGMA table_info("{name}")'))
        for sql in (f'INSERT INTO "{name}" DEFAULT VALUES', f'UPDATE "{name}" SET {columns}', f'DELETE FROM "{name}"'):
            db.execute(f"EXPLAIN {sql}")


def test_migrations_use_only_sql_that_d1_accepts(journal: Path) -> None:
    files = sorted(_SHIPPED.glob("*.sql"))
    assert files
    assert {file.name: _denied(file.read_text(encoding="utf-8")) for file in files} == {f.name: [] for f in files}
    # SQL cannot define functions, and the package must not register any for it.
    for module in _SHIPPED.parent.glob("*.py"):
        source = module.read_text(encoding="utf-8")
        assert not re.search(r"create_(window_)?(function|aggregate|collation)|load_extension", source)
    with closing(open_journal(journal, create=True)) as db:
        _compile_schema(db)


@pytest.mark.parametrize(
    "sql",
    [
        "CREATE VIEW v AS SELECT udf(x) FROM t",
        "CREATE TRIGGER g BEFORE INSERT ON t BEGIN SELECT udf(new.x); END",
        "CREATE TRIGGER g BEFORE UPDATE OF x ON t BEGIN SELECT udf(new.x); END",
        "CREATE TRIGGER g BEFORE DELETE ON t WHEN udf(old.x) BEGIN SELECT 1; END",
    ],
)
def test_user_defined_function_in_a_view_or_trigger_is_found(sql: str) -> None:
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE TABLE t(x)")
        db.execute(sql)
        with pytest.raises(sqlite3.OperationalError, match="no such function: udf"):
            _compile_schema(db)


@pytest.mark.parametrize(
    ("sql", "word"),
    [
        ("ATTACH DATABASE 'x' AS y;", "ATTACH"),
        ("SELECT 1;\n-- note\nvacuum main INTO 'x';", "VACUUM"),
        ("BEGIN;", "BEGIN"),
        ("begin immediate transaction;", "BEGIN"),
        ("/* note */ COMMIT", "COMMIT"),
        ("END TRANSACTION;", "END"),
        ("SAVEPOINT a;", "SAVEPOINT"),
        ("PRAGMA main.journal_mode = WAL;", "JOURNAL_MODE"),
        ("SELECT load_extension('x');", "LOAD_EXTENSION"),
    ],
)
def test_deny_list_finds_statements(sql: str, word: str) -> None:
    assert _denied(sql) == [word]


def test_deny_list_allows_triggers_comments_and_text() -> None:
    sql = (
        "-- ATTACH; COMMIT;\nCREATE TABLE t(x TEXT DEFAULT 'COMMIT; journal_mode');\n"
        "CREATE TRIGGER t_kept BEFORE DELETE ON t BEGIN\n"
        "  SELECT RAISE(ABORT, 'kept');\nEND; -- BEGIN"
    )
    assert _denied(sql) == []
