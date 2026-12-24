"""Screenshot every route of the web app with the demo snapshot, for the parity check.

``uv run --locked python scripts/web_screenshots.py <directory>`` starts
``python -m portfolio_dashboard.web --demo`` on a free loopback port and calls
``chromium --headless --screenshot`` for each route at 390 and 1280 px, dark and
light. See ``docs/WEB_APP.md``.

Chromium never lays out a window narrower than 500 px and only crops the picture,
so each route is shown in a frame of exactly the wanted size. The frame page comes
from a second loopback server: being the same site as the app, both share one
renderer process, and ``--virtual-time-budget`` waits for the app's requests.

A phone's scrollbar overlays the page, but headless Chromium reserves 15 px for it
(``scrollbar-gutter: stable``), so the phone frame is that much wider and the
picture cuts the empty strip off. At 1280 px a desktop browser reserves it too.
"""

import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Sequence
from functools import partial
from html import escape
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# Every tab and fixed sub-area of ``static/js/router.js`` plus one index detail.
ROUTES = (
    "start",
    "depot",
    "watchlist",
    "maerkte",
    "maerkte/DAX",
    "technik/signale",
    "technik/trend-marken",
    "technik/momentum",
    "technik/volatilitaet",
    "technik/volumen",
    "technik/rendite-risiko",
    "fundamental/geschaeft",
    "fundamental/kapital-bilanz",
    "fundamental/bewertung",
    "fundamental/meldungen",
    "fundamental/innerer-wert",
    "sentiment/analysten",
    "sentiment/ergebnisse-erwartungen",
    "sentiment/eigentuemer-insider",
    "sentiment/optionen",
    "handbuch",
)
# Width of the picture and of the frame.
WIDTHS = ((390, 405), (1280, 1280))
THEMES = ("dark", "light")
# Far taller than a screen, so that most views fit into one picture.
DEFAULT_HEIGHT = 3000


class _QuietHandler(SimpleHTTPRequestHandler):
    """Static file handler for the frame pages that logs nothing."""

    def log_message(self, format: str, *args: object) -> None:
        """Drop the access log line."""


def _free_port() -> int:
    """Return a currently unused loopback port."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _wait_for_server(server: subprocess.Popen, port: int, seconds: float = 60) -> None:
    """Wait until the web app accepts connections.

    :param server: Process of the web app.
    :param port: Port it listens on.
    :param seconds: Longest time to wait.
    """
    deadline = time.monotonic() + seconds
    while server.poll() is None and time.monotonic() < deadline:
        try:
            socket.create_connection(("127.0.0.1", port), timeout=1).close()
            return
        except OSError:
            time.sleep(0.2)
    raise SystemExit("Web-Server ist nicht gestartet.")


def _shoot(chromium: str, url: str, size: tuple[int, int], target: Path, profile: Path) -> None:
    """Take one screenshot and fail when Chromium wrote none.

    :param chromium: Path of the Chromium executable.
    :param url: Frame page to load.
    :param size: Width and height of the picture.
    :param target: PNG file to write.
    :param profile: Throwaway browser profile, so the user's own one stays untouched.
    """
    # Chromium exits with 0 even without a picture, so an old file must not count.
    target.unlink(missing_ok=True)
    result = subprocess.run(
        [
            chromium,
            "--headless",
            "--disable-gpu",
            "--hide-scrollbars",
            f"--user-data-dir={profile}",
            f"--window-size={size[0]},{size[1]}",
            "--virtual-time-budget=10000",
            f"--screenshot={target}",
            url,
        ],
        capture_output=True,
        text=True,
        errors="replace",
        timeout=120,
    )
    if result.returncode != 0 or not target.is_file():
        # All of it: the reason of a crash stands above Chromium's long stack trace.
        raise SystemExit(f"Kein Screenshot für {target.name}:\n{result.stderr}")


def main(argv: Sequence[str] | None = None) -> None:
    """Start the demo server and write one PNG per route, width and theme.

    :param argv: Command line arguments without the program name; ``None`` uses ``sys.argv``.
    """
    parser = argparse.ArgumentParser(description="Screenshots der Web-App mit dem Demo-Snapshot.")
    parser.add_argument("directory", type=Path, help="Zielverzeichnis der PNG-Dateien")
    parser.add_argument(
        "--route", action="append", choices=ROUTES, help="nur diese Route (mehrfach möglich)"
    )
    parser.add_argument(
        "--height", type=int, default=DEFAULT_HEIGHT, help="Höhe des Ausschnitts in Pixeln"
    )
    args = parser.parse_args(argv)

    chromium = shutil.which("chromium")
    if chromium is None:
        raise SystemExit("chromium not found on PATH")
    directory = args.directory.resolve()
    directory.mkdir(parents=True, exist_ok=True)

    port = _free_port()
    env = {**os.environ, "DEPOT_WEB_HOST": "127.0.0.1", "DEPOT_WEB_PORT": str(port)}
    server = subprocess.Popen(
        [sys.executable, "-m", "portfolio_dashboard.web", "--demo"],
        env=env,
        stdout=subprocess.DEVNULL,
    )
    try:
        _wait_for_server(server, port)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary:
            frames = Path(temporary) / "frames"
            frames.mkdir()
            handler = partial(_QuietHandler, directory=str(frames))
            with ThreadingHTTPServer(("127.0.0.1", 0), handler) as frame_server:
                threading.Thread(target=frame_server.serve_forever, daemon=True).start()
                try:
                    for route in args.route or ROUTES:
                        for width, frame_width in WIDTHS:
                            for theme in THEMES:
                                name = f"{route.replace('/', '_')}-{width}-{theme}"
                                # One frame page per picture, so none is ever served from the cache.
                                frame = f"{name}.html"
                                source = f"http://127.0.0.1:{port}/?theme={theme}#/{route}"
                                (frames / frame).write_text(
                                    "<!doctype html><body style='margin:0'>"
                                    f"<iframe src='{escape(source)}' style='display:block;border:0;"
                                    f"width:{frame_width}px;height:{args.height}px'></iframe>",
                                    encoding="utf-8",
                                )
                                _shoot(
                                    chromium,
                                    f"http://127.0.0.1:{frame_server.server_port}/{frame}",
                                    (width, args.height),
                                    directory / f"{name}.png",
                                    Path(temporary) / "profile",
                                )
                                print(f"{name}.png", flush=True)
                finally:
                    frame_server.shutdown()
    finally:
        server.terminate()
        server.wait(timeout=10)


if __name__ == "__main__":
    main()
