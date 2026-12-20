"""Copy DCF scenario revisions from an exported private SQLite store into the Pi store.

Reads ``PORTFOLIO_PRIVATE_DATA_DIR`` as the destination directory and opens the
source SQLite file read-only. Re-running with the same export is a no-op; any
conflicting revision aborts without modifying the target store.

    uv run --locked python scripts/import_scenarios.py <sqlite-datei>
"""

import argparse
import os
import sqlite3
import sys
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from portfolio_dashboard.private_store import (
    APPLICATION_ID,
    SCHEMA_VERSION,
    PrivateDatabase,
    PrivateStorageError,
)
from portfolio_dashboard.scenarios import ScenarioRepository


class ImportConflictError(ValueError):
    """Raised when source revisions conflict with existing target revisions."""


@dataclass(frozen=True)
class ImportSummary:
    """Counts reported after a completed scenario import."""

    copied: int
    skipped: int
    stocks_copied: int


def _read_source_rows(source: Path) -> list[tuple[str, int, str]]:
    """Open the exported SQLite file read-only and return all scenario rows."""
    if not source.is_file():
        raise FileNotFoundError("Quelldatei nicht gefunden.")
    resolved = source.resolve()
    with closing(sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True)) as conn:
        if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
            raise PrivateStorageError("corrupt")
        app_id = conn.execute("PRAGMA application_id").fetchone()[0]
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if app_id != APPLICATION_ID or not 2 <= version <= SCHEMA_VERSION:
            raise PrivateStorageError("incompatible")
        return conn.execute(
            "SELECT instrument_id, revision, payload FROM scenario_versions "
            "ORDER BY instrument_id, revision"
        ).fetchall()


def import_scenarios(source_file: str | Path, target_dir: str | Path) -> ImportSummary:
    """Import all scenario revisions from ``source_file`` into ``target_dir`` atomically.

    Existing identical revisions are skipped so repeating the import changes nothing.
    Conflicting payloads, gaps in revision numbering or invalid documents abort the
    entire transaction.

    :param source_file: Path to the exported ``private.sqlite3`` file.
    :param target_dir: Destination ``PORTFOLIO_PRIVATE_DATA_DIR`` directory.
    :return: Counts of copied revisions, skipped revisions and affected stocks.
    """
    source_rows = _read_source_rows(Path(source_file))
    by_instrument: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for instrument_id, revision, payload in source_rows:
        if not isinstance(instrument_id, str) or type(revision) is not int or revision < 1 or not isinstance(payload, str):
            raise PrivateStorageError("data")
        by_instrument[instrument_id].append((revision, payload))

    copied = 0
    skipped = 0
    stocks_copied = 0
    database = PrivateDatabase.for_backend(target_dir)
    with database.transaction() as connection:
        for instrument_id, rows in sorted(by_instrument.items()):
            existing_rows = connection.execute(
                "SELECT revision, payload FROM scenario_versions "
                "WHERE instrument_id = ? ORDER BY revision",
                (instrument_id,),
            ).fetchall()
            existing_by_rev = {rev: payload for rev, payload in existing_rows}
            previous = [ScenarioRepository._decode(row, instrument_id) for row in existing_rows]
            stock_had_copy = False
            for revision, payload in rows:
                document = ScenarioRepository._decode((revision, payload), instrument_id)
                if revision in existing_by_rev:
                    if existing_by_rev[revision] == payload:
                        skipped += 1
                        continue
                    raise ImportConflictError(
                        "Konflikt: Vorhandene Revision weicht von der Quelldatei ab."
                    )
                expected = previous[-1].revision + 1 if previous else 1
                if revision != expected:
                    raise ImportConflictError(
                        "Konflikt: Revisionsfolge in Quelldatei und Zielablage passt nicht zusammen."
                    )
                if previous:
                    ScenarioRepository._identity(document, previous[-1].originals.identity)
                    ScenarioRepository._versions(document, tuple(previous))
                    if document.changed_at < previous[-1].changed_at:
                        raise ImportConflictError(
                            "Konflikt: Änderungszeitpunkt liegt vor der vorherigen Revision."
                        )
                connection.execute(
                    "INSERT INTO scenario_versions (instrument_id, revision, payload) VALUES (?, ?, ?)",
                    (instrument_id, revision, payload),
                )
                previous.append(document)
                copied += 1
                stock_had_copy = True
            if stock_had_copy:
                stocks_copied += 1
    return ImportSummary(copied=copied, skipped=skipped, stocks_copied=stocks_copied)


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments, run the import and print a German summary."""
    parser = argparse.ArgumentParser(
        description="DCF-Szenarien aus einer exportierten SQLite-Ablage in die Pi-Ablage kopieren."
    )
    parser.add_argument("sqlite_file", type=Path, help="Pfad zur exportierten private.sqlite3")
    args = parser.parse_args(argv)

    target_dir = os.environ.get("PORTFOLIO_PRIVATE_DATA_DIR", "").strip()
    if not target_dir or target_dir.startswith("<") or target_dir == "CHANGE_ME":
        print("PORTFOLIO_PRIVATE_DATA_DIR fehlt oder enthält einen Platzhalter.", file=sys.stderr)
        return 1

    try:
        summary = import_scenarios(args.sqlite_file, target_dir)
    except (FileNotFoundError, ImportConflictError, PrivateStorageError) as exc:
        print(exc, file=sys.stderr)
        return 1
    except (OSError, sqlite3.Error, ValueError):
        print("Szenario-Import fehlgeschlagen.", file=sys.stderr)
        return 1

    print(
        f"Import abgeschlossen: {summary.copied} Revisionen kopiert "
        f"({summary.stocks_copied} Aktien), {summary.skipped} unverändert übersprungen."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
