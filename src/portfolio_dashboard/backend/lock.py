"""Process lock shared by backend commands that use the same master database."""

import os
from contextlib import contextmanager
from fcntl import LOCK_EX, LOCK_NB, flock
from pathlib import Path
from time import monotonic, sleep


@contextmanager
def backend_lock(db_path: Path, *, wait_seconds: float = 0):
    """Hold the DB's sibling lock file, raising TimeoutError when the wait expires."""
    lock_path = db_path.with_name(db_path.name + ".lock")
    fd = os.open(lock_path, os.O_CREAT | os.O_WRONLY, 0o600)
    try:
        deadline = monotonic() + wait_seconds
        while True:
            try:
                flock(fd, LOCK_EX | LOCK_NB)
            except BlockingIOError:
                remaining = deadline - monotonic()
                if remaining > 0:
                    sleep(min(1, remaining))
                    if monotonic() < deadline:
                        continue
                raise TimeoutError(
                    "Backend-Sperre belegt. Wartezeit abgelaufen "
                    f"({wait_seconds:g} Sekunden)."
                ) from None
            break
        yield
    finally:
        os.close(fd)
