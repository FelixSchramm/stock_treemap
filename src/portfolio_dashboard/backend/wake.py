"""Wake a systemd unit on the Pi as soon as a request is filed.

``depot-poll.path`` and ``depot-adhoc.path`` start their service while a marker file exists, and
the service deletes it before it looks for requests. A marker written during a run therefore
starts another one, and none is left to start a run without a request. The timers of both services
stay as a reserve, so a lost marker only costs time.
"""

import os
from pathlib import Path


def wake(name: str) -> None:
    """Leave the marker of one service; without ``DEPOT_WAKE_DIR``, which the units set, do nothing.

    :param name: File name the path unit watches, ``poll`` or ``adhoc``.
    """
    directory = os.environ.get("DEPOT_WAKE_DIR", "").strip()
    if not directory:
        return
    try:
        Path(directory).mkdir(mode=0o700, parents=True, exist_ok=True)
        (Path(directory) / name).touch(mode=0o600)
    except OSError:
        pass  # The request itself is filed; the timer finds it.
