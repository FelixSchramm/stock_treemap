"""Verify completeness, integrity and freshness of a published backend snapshot."""

import gzip
import hashlib
import json
import re
import sqlite3
import zlib
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from botocore.exceptions import ClientError

from .export import SNAPSHOT_SCHEMA
from .r2 import _SNAPSHOT_OBJECT

MAX_AGE = timedelta(hours=30)
_HEX64 = re.compile(r"[0-9a-f]{64}")
_CHUNK_SIZE = 65536


@dataclass(frozen=True)
class VerifyResult:
    """Outcome of checking one snapshot directory or R2 prefix."""

    ok: bool
    source: str
    snapshot_schema: int | None
    generated_at: datetime | None
    age_hours: float | None
    objects_checked: int
    companies_checked: int
    errors: tuple[str, ...]
    depot_at: datetime | None = None
    depot_age_hours: float | None = None
    depot_fallback: bool = False

    def format_summary(self) -> str:
        """Format a concise German verification summary including every failure reason.

        :return: Multi-line summary string for CLI output.
        """
        status = "bestanden" if self.ok else "fehlgeschlagen"
        schema_text = str(self.snapshot_schema) if self.snapshot_schema is not None else "n. v."
        if self.generated_at is not None and self.age_hours is not None:
            stamp_text = f"{self.generated_at.isoformat()} (Alter: {self.age_hours:.1f} h)"
        else:
            stamp_text = "n. v."
        if self.depot_fallback:
            depot_text = "Rückfall auf generated_at (Alt-Manifest ohne source_times)"
        elif self.depot_at is not None and self.depot_age_hours is not None:
            depot_text = f"{self.depot_at.isoformat()} (Alter: {self.depot_age_hours:.1f} h)"
        else:
            depot_text = "unbekannt"
        lines = [
            f"Snapshot-Prüfung {status} ({self.source}).",
            f"Schema: {schema_text}",
            f"Stand: {stamp_text}",
            f"Depot-Stand: {depot_text}",
            f"Objekte geprüft: {self.objects_checked}",
            f"Unternehmen geprüft: {self.companies_checked}",
        ]
        if self.errors:
            lines.append(f"Fehler ({len(self.errors)}):")
            lines.extend(f"- {error}" for error in self.errors)
        return "\n".join(lines)


def _safe_local_file(root: Path, relative_name: str) -> Path | None:
    """Return a regular file inside ``root``, rejecting symlinks and path escapes.

    :param root: Resolved snapshot root directory.
    :param relative_name: Relative POSIX object path.
    :return: Resolved file path or ``None`` if absent.
    """
    candidate = root / relative_name
    if candidate.is_symlink() or not candidate.resolve().is_relative_to(root):
        return None
    if candidate.parent != root and candidate.parent.is_symlink():
        return None
    return candidate if candidate.is_file() else None


def _hash_local_file(root: Path, relative_name: str) -> tuple[str, int] | None:
    """Stream a local snapshot file to compute its SHA-256 hex digest and byte length.

    :param root: Resolved snapshot root directory.
    :param relative_name: Relative POSIX object path.
    :return: ``(sha256_hex, size)`` or ``None`` if absent.
    """
    path = _safe_local_file(root, relative_name)
    if path is None:
        return None
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK_SIZE):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def _parse_generated_at(raw: object) -> datetime | None:
    """Parse a timezone-aware ISO-8601 timestamp into UTC.

    :param raw: Raw JSON value for ``generated_at``.
    :return: Parsed UTC datetime or ``None`` if invalid or naive.
    """
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(UTC)


def _read_company_keys(core_bytes: bytes) -> list[str]:
    """Extract sorted Yahoo-backed company keys from a compressed core snapshot database.

    :param core_bytes: Raw gzip-compressed SQLite bytes of the core file.
    :return: Company keys requiring an analysis file.
    """
    raw = gzip.decompress(core_bytes)
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.deserialize(raw)
        rows = conn.execute(
            "SELECT key FROM companies WHERE yahoo_symbol IS NOT NULL ORDER BY key"
        ).fetchall()
    return [row[0] for row in rows]


def _check_depot_source_time(
    manifest: dict[str, Any],
    checked_at: datetime,
    generated_at: datetime | None,
    age_hours: float | None,
    errors: list[str],
) -> tuple[datetime | None, float | None, bool]:
    """Validate actual Depot data age from ``source_times.depot`` or fall back for legacy manifests.

    Missing optional areas (``watchlist``, ``markets``, ``fundamentals``, ``analysis``)
    do not fail verification. Modern manifests that include ``source_times`` must name a
    valid UTC timestamp for ``depot`` within ``MAX_AGE``.

    :param manifest: Decoded manifest mapping.
    :param checked_at: Aware UTC reference timestamp.
    :param generated_at: Parsed manifest generation timestamp, if valid.
    :param age_hours: Age of ``generated_at`` in hours, if valid.
    :param errors: Mutable error list receiving German failure messages.
    :return: ``(depot_at, depot_age_hours, depot_fallback)``.
    """
    if "source_times" not in manifest:
        return generated_at, age_hours, True

    raw_source_times = manifest.get("source_times")
    if not isinstance(raw_source_times, dict):
        errors.append("Ungültige Quellenzeiten (source_times ist kein JSON-Objekt).")
        return None, None, False

    raw_depot = raw_source_times.get("depot")
    if raw_depot is None:
        errors.append("Depot-Datenalter unbekannt: source_times.depot fehlt.")
        return None, None, False
    if not isinstance(raw_depot, dict):
        errors.append("Depot-Datenalter unbekannt: source_times.depot ist kein JSON-Objekt.")
        return None, None, False

    oldest_at = _parse_generated_at(raw_depot.get("oldest_at"))
    newest_at = _parse_generated_at(raw_depot.get("newest_at"))
    raw_as_of = raw_depot.get("as_of")
    as_of_note = (
        f" (Datum {raw_as_of}, keine gültige UTC-Uhrzeit)"
        if isinstance(raw_as_of, str) and raw_as_of.strip()
        else ""
    )
    if oldest_at is None or newest_at is None or oldest_at > newest_at:
        errors.append(
            f"Depot-Datenalter unbekannt: kein gültiger UTC-Zeitstempel in source_times.depot{as_of_note}."
        )
        return None, None, False

    depot_age = checked_at - oldest_at
    depot_age_hours = depot_age.total_seconds() / 3600
    if newest_at > checked_at or depot_age < timedelta(0):
        future_stamp = newest_at.isoformat() if newest_at > checked_at else oldest_at.isoformat()
        errors.append(f"Depot-Datenzeitpunkt liegt in der Zukunft: source_times.depot={future_stamp}.")
    elif depot_age >= MAX_AGE:
        errors.append(
            f"Depot-Daten sind zu alt: source_times.depot={oldest_at.isoformat()} "
            f"(Alter: {depot_age_hours:.1f} h, maximal 30 h)."
        )
    return oldest_at, depot_age_hours, False


def _verify_snapshot(
    source: str,
    manifest_label: str,
    read_manifest: Callable[[], bytes | None],
    read_object: Callable[[str], bytes | None],
    hash_object: Callable[[str], tuple[str, int] | None],
    *,
    now: datetime | None = None,
) -> VerifyResult:
    """Validate manifest schema, freshness, object integrity and company coverage.

    :param source: Human-readable snapshot location label.
    :param manifest_label: Display path or object key of the manifest.
    :param read_manifest: Loader returning raw manifest bytes or ``None`` if missing.
    :param read_object: Loader returning raw object bytes for the core DB or ``None`` if missing.
    :param hash_object: Streaming hasher returning ``(sha256_hex, size)`` or ``None`` if missing.
    :param now: Reference UTC timestamp for freshness checks (defaults to current UTC time).
    :return: Verification outcome with German error messages on any defect.
    """
    checked_at = datetime.now(UTC) if now is None else now
    if checked_at.tzinfo is None or checked_at.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    checked_at = checked_at.astimezone(UTC)

    raw_manifest = read_manifest()
    if raw_manifest is None:
        return VerifyResult(
            False, source, None, None, None, 0, 0, (f"Manifest fehlt: {manifest_label}.",),
        )
    try:
        manifest = json.loads(raw_manifest.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return VerifyResult(
            False, source, None, None, None, 0, 0,
            (f"Manifest ist kein gültiges UTF-8-JSON: {manifest_label}.",),
        )
    if not isinstance(manifest, dict):
        return VerifyResult(
            False, source, None, None, None, 0, 0,
            (f"Manifest ist kein JSON-Objekt: {manifest_label}.",),
        )

    errors: list[str] = []

    raw_schema = manifest.get("snapshot_schema")
    schema_value = raw_schema if type(raw_schema) is int else None
    if type(raw_schema) is not int:
        errors.append(f"Ungültiges snapshot_schema: gefunden {raw_schema!r}, erwartet {SNAPSHOT_SCHEMA}.")
    elif raw_schema != SNAPSHOT_SCHEMA:
        errors.append(f"Unpassendes snapshot_schema: gefunden {raw_schema}, erwartet {SNAPSHOT_SCHEMA}.")

    raw_generated = manifest.get("generated_at")
    generated_at = _parse_generated_at(raw_generated)
    age_hours: float | None = None
    if generated_at is None:
        errors.append(f"Ungültiger Zeitstempel generated_at: {raw_generated!r}.")
    else:
        age = checked_at - generated_at
        age_hours = age.total_seconds() / 3600
        if age < timedelta(0):
            errors.append(f"Snapshot-Zeitstempel generated_at ({raw_generated}) liegt in der Zukunft.")
        elif age >= MAX_AGE:
            errors.append(
                f"Snapshot ist zu alt: generated_at={raw_generated} (Alter: {age_hours:.1f} h, maximal 30 h)."
            )

    depot_at, depot_age_hours, depot_fallback = _check_depot_source_time(
        manifest, checked_at, generated_at, age_hours, errors,
    )

    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        errors.append("Manifest enthält keine gültige Dateiliste (files).")
        return VerifyResult(
            False, source, schema_value, generated_at, age_hours, 0, 0, tuple(errors),
            depot_at=depot_at, depot_age_hours=depot_age_hours, depot_fallback=depot_fallback,
        )

    if "core" not in files:
        errors.append("Kerndatei fehlt im Manifest (core).")

    objects_checked = 0
    core_bytes: bytes | None = None
    core_object_name = "core"

    for logical_name, entry in sorted(files.items()):
        if not isinstance(entry, dict):
            errors.append(f"Ungültiger Manifest-Eintrag für {logical_name}.")
            continue
        object_name = entry.get("object")
        expected_sha = entry.get("sha256")
        expected_size = entry.get("size")
        if not isinstance(object_name, str) or not _SNAPSHOT_OBJECT.fullmatch(object_name):
            errors.append(f"Ungültiger Objektname für {logical_name}: {object_name!r}.")
            continue
        if logical_name == "core" and not object_name.startswith("core-"):
            errors.append(f"Kerndatei verweist auf unerwartetes Objekt: {object_name}.")
            continue
        if logical_name.startswith("analysis/") and not object_name.startswith(f"{logical_name}-"):
            errors.append(f"Analysedatei {logical_name} verweist auf unerwartetes Objekt: {object_name}.")
            continue
        if not isinstance(expected_sha, str) or not _HEX64.fullmatch(expected_sha):
            errors.append(f"Ungültiger SHA-256-Eintrag für {object_name}: {expected_sha!r}.")
            continue

        if logical_name == "core":
            core_object_name = object_name
            data = read_object(object_name)
            if data is None:
                errors.append(f"Datei fehlt: {object_name}.")
                continue
            core_bytes = data
            actual_sha = hashlib.sha256(data).hexdigest()
            actual_size = len(data)
        else:
            measured = hash_object(object_name)
            if measured is None:
                errors.append(f"Datei fehlt: {object_name}.")
                continue
            actual_sha, actual_size = measured

        objects_checked += 1
        if expected_size is not None:
            if type(expected_size) is not int or expected_size < 1:
                errors.append(f"Ungültige Dateigröße im Manifest für {object_name}: {expected_size!r}.")
            elif actual_size != expected_size:
                errors.append(
                    f"Falsche Dateigröße für {object_name}: erwartet {expected_size} Bytes, "
                    f"tatsächlich {actual_size} Bytes."
                )
        if actual_sha != expected_sha:
            errors.append(
                f"Falscher SHA-256-Hash für {object_name}: erwartet {expected_sha}, tatsächlich {actual_sha}."
            )

    companies_checked = 0
    if core_bytes is not None:
        try:
            company_keys = _read_company_keys(core_bytes)
        except (EOFError, OSError, sqlite3.Error, ValueError, zlib.error):
            errors.append(f"Kerndatei {core_object_name} kann nicht gelesen werden.")
        else:
            for key in company_keys:
                companies_checked += 1
                logical = f"analysis/{key}"
                if logical not in files:
                    errors.append(f"Analysedatei fehlt für Unternehmen {key} ({logical}).")

    return VerifyResult(
        not errors,
        source,
        schema_value,
        generated_at,
        age_hours,
        objects_checked,
        companies_checked,
        tuple(errors),
        depot_at=depot_at,
        depot_age_hours=depot_age_hours,
        depot_fallback=depot_fallback,
    )


def verify_directory(directory: str | Path, *, now: datetime | None = None) -> VerifyResult:
    """Verify a local snapshot directory containing ``manifest.json``.

    :param directory: Path to the snapshot directory.
    :param now: Reference UTC timestamp for freshness checks.
    :return: Verification outcome with German error messages on any defect.
    """
    root = Path(directory).resolve()

    def read_manifest() -> bytes | None:
        path = _safe_local_file(root, "manifest.json")
        return path.read_bytes() if path is not None else None

    def read_object(name: str) -> bytes | None:
        path = _safe_local_file(root, name)
        return path.read_bytes() if path is not None else None

    return _verify_snapshot(
        str(root),
        "manifest.json",
        read_manifest,
        read_object,
        lambda name: _hash_local_file(root, name),
        now=now,
    )


def verify_r2(client: Any, bucket: str, *, now: datetime | None = None) -> VerifyResult:
    """Verify the published snapshot under ``data/`` in an R2 bucket.

    :param client: Boto3 S3 client configured for the private R2 bucket.
    :param bucket: Bucket name.
    :param now: Reference UTC timestamp for freshness checks.
    :return: Verification outcome with German error messages on any defect.
    """
    prefix = "data/"

    def get_response(key: str) -> dict | None:
        try:
            return client.get_object(Bucket=bucket, Key=key)
        except ClientError as error:
            if error.response["Error"]["Code"] in {"404", "NoSuchKey", "NotFound"}:
                return None
            raise

    def read_object_key(key: str) -> bytes | None:
        response = get_response(key)
        if response is None:
            return None
        with closing(response["Body"]) as body:
            return body.read()

    def hash_object(name: str) -> tuple[str, int] | None:
        response = get_response(prefix + name)
        if response is None:
            return None
        digest = hashlib.sha256()
        size = 0
        with closing(response["Body"]) as body:
            for chunk in iter(lambda: body.read(_CHUNK_SIZE), b""):
                digest.update(chunk)
                size += len(chunk)
        return digest.hexdigest(), size

    return _verify_snapshot(
        f"r2://{bucket}/data",
        f"{prefix}manifest.json",
        lambda: read_object_key(f"{prefix}manifest.json"),
        lambda name: read_object_key(prefix + name),
        hash_object,
        now=now,
    )
