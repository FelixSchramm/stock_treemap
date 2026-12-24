"""Local-only envelopes and atomic files of ad-hoc requests (#153).

``<DEPOT_INPUTS_DIR>/adhoc/`` holds ``requests/``, ``status/`` and ``results/`` with one
``<uuid4>.json`` each. The ordinary poller reads only ``requests/`` and ``assumptions/``
beside this folder, and nothing here reaches R2, the Sheet or a database. A request
records the SHA-256 of its session capability, never the capability itself, and counts
as absent 24 hours after it was filed. Wire format: ``docs/ADHOC_ANALYSIS.md``.
"""

import json
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from portfolio_dashboard.backend.export import _write_atomic
from portfolio_dashboard.snapshot_source import _read_local_object

ADHOC_KINDS = ("facts",)
ADHOC_LIFETIME = timedelta(hours=24)
REPORT_STATES = ("running", "done", "failed", "rejected")
_FINAL_STATES = ("done", "failed", "rejected")
_TICKER = re.compile(r"[A-Z0-9][A-Z0-9.-]{0,9}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_UUID4 = r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}"
# A file of this store, or the temporary file an interrupted write left behind.
_OWN_FILE = re.compile(rf"({_UUID4})\.json|\.({_UUID4})\.json\.[^.]+\.tmp")


def normalize_ticker(value: str) -> str:
    """Trim and upper-case a ticker symbol.

    :param value: Ticker as typed.
    :return: One to ten characters ``A-Z 0-9 . -`` starting with a letter or digit.
    :raises ValueError: If the symbol does not have this form.
    """
    # Checked first, because upper-casing turns some non-ASCII letters into ASCII ones.
    ticker = value.strip().upper() if value.isascii() else ""
    if not _TICKER.fullmatch(ticker):
        raise ValueError("Ungültiges Börsenkürzel.")
    return ticker


@dataclass(frozen=True, slots=True)
class AdhocJob:
    """One filed request; ``session`` is the SHA-256 of its session capability."""

    id: str
    kind: str
    ticker: str
    requested_at: datetime
    session: str = field(repr=False)


class AdhocStore:
    """Files of the ad-hoc requests, shared by the web app and its local consumer."""

    def __init__(self, inputs_dir: Path, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)) -> None:
        """Keep the folder ``adhoc`` of the backend inbox and the reference clock."""
        self._root = inputs_dir.expanduser().resolve() / "adhoc"
        self._clock = clock

    def now(self) -> datetime:
        """Return the current reference timestamp normalized to UTC."""
        return self._clock().astimezone(UTC)

    def _write(self, folder: str, request_id: str, body: Mapping[str, object]) -> None:
        """Write one file atomically into a folder only the owner can open."""
        data = json.dumps(body, allow_nan=False).encode("utf-8")
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        directory = self._root / folder
        directory.mkdir(mode=0o700, exist_ok=True)
        _write_atomic(directory / f"{request_id}.json", data)

    def _read(self, folder: str, request_id: str) -> dict[str, object] | None:
        """Read the JSON object of one request, or ``None`` if absent or unusable."""
        if not re.fullmatch(_UUID4, request_id):
            return None
        raw = _read_local_object(self._root / folder, f"{request_id}.json")
        if raw is None:
            return None
        try:
            body = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            return None
        return body if isinstance(body, dict) and body.get("id") == request_id else None

    def _filed(self, request_id: str) -> AdhocJob | None:
        """Read one well-formed request record, whatever its age."""
        body = self._read("requests", request_id)
        if body is None or body.keys() != {"id", "kind", "ticker", "requested_at", "session"}:
            return None
        kind, ticker, session = body["kind"], body["ticker"], body["session"]
        try:
            requested_at = datetime.fromisoformat(body["requested_at"])
            if (
                requested_at.tzinfo is None or kind not in ADHOC_KINDS
                or normalize_ticker(ticker) != ticker or not _SHA256.fullmatch(session)
            ):
                return None
        except (AttributeError, TypeError, ValueError):
            return None
        return AdhocJob(request_id, kind, ticker, requested_at, session)

    def job(self, request_id: str) -> AdhocJob | None:
        """Return one request that has not expired.

        :param request_id: Canonical UUID4 of the request.
        :return: The job, or ``None`` if unknown, malformed or 24 hours old.
        """
        job = self._filed(request_id)
        return job if job is not None and self.now() - job.requested_at < ADHOC_LIFETIME else None

    def add(self, kind: str, ticker: str, session: str) -> AdhocJob:
        """File a new request.

        :param kind: One of ``ADHOC_KINDS``.
        :param ticker: Normalized ticker, see ``normalize_ticker``.
        :param session: SHA-256 hex digest of the session capability.
        :return: The filed job.
        """
        job = AdhocJob(str(uuid4()), kind, ticker, self.now(), session)
        self._write("requests", job.id, {
            "id": job.id, "kind": kind, "ticker": ticker,
            "requested_at": job.requested_at.isoformat(), "session": session,
        })
        return job

    def pending(self) -> list[AdhocJob]:
        """Return the unexpired requests without a final status, oldest first."""
        jobs = []
        for path in (self._root / "requests").glob("*.json"):
            job = self.job(path.stem)
            if job is not None and (self._read("status", job.id) or {}).get("status") not in _FINAL_STATES:
                jobs.append(job)
        return sorted(jobs, key=lambda job: (job.requested_at, job.id))

    def status(self, request_id: str) -> dict[str, object] | None:
        """Return what the consumer reported for an unexpired request, or ``None``."""
        return None if self.job(request_id) is None else self._read("status", request_id)

    def result(self, request_id: str) -> dict[str, object] | None:
        """Return the result of an unexpired request once it is reported as ``done``."""
        if (self.status(request_id) or {}).get("status") != "done":
            return None
        result = (self._read("results", request_id) or {}).get("result")
        return result if isinstance(result, dict) else None

    def report(
        self, request_id: str, status: str, *, reason: str | None = None, code: str | None = None,
    ) -> bool:
        """Consumer side: publish the state of a request.

        :param request_id: Canonical UUID4 of the request.
        :param status: One of ``REPORT_STATES``.
        :param reason: German text the owner may read.
        :param code: Stable failure code.
        :return: False if the request is unknown or expired; then nothing is written.
        """
        if status not in REPORT_STATES:
            raise ValueError("Unbekannter Auftragsstatus.")
        if self.job(request_id) is None:
            return False
        extra = {name: value for name, value in (("reason", reason), ("code", code)) if value}
        self._write("status", request_id, {"id": request_id, "status": status, **extra})
        return True

    def finish(self, request_id: str, result: Mapping[str, object]) -> bool:
        """Consumer side: store the result, then report ``done``.

        :param request_id: Canonical UUID4 of the request.
        :param result: JSON-ready result without NaN.
        :return: False if the request is unknown or expired; then nothing is written.
        """
        if self.job(request_id) is None:
            return False
        self._write("results", request_id, {"id": request_id, "result": dict(result)})
        return self.report(request_id, "done")

    def cleanup(self) -> None:
        """Delete expired files of this store; other files and links stay.

        A file expires with its request record; without a usable record, 24 hours
        after it was last written.
        """
        cutoff = self.now() - ADHOC_LIFETIME
        # Requests last: their age decides about the other two folders.
        for folder in ("status", "results", "requests"):
            for path in (self._root / folder).glob("*"):
                match = _OWN_FILE.fullmatch(path.name)
                if match is None:
                    continue
                try:
                    info = path.lstat()
                    if not stat.S_ISREG(info.st_mode):
                        continue
                    job = self._filed(match[1] or match[2])
                    born = job.requested_at if job else datetime.fromtimestamp(info.st_mtime, UTC)
                    if born <= cutoff:
                        path.unlink()
                except FileNotFoundError:
                    continue
