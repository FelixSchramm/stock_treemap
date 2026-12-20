"""Environment settings for the owner-operated backend process."""

import os
from collections import ChainMap
from collections.abc import Mapping
from dataclasses import dataclass, field
from math import isfinite
from pathlib import Path

from portfolio_dashboard.config import AppConfig, ConfigurationError, Mode, load_config


@dataclass(frozen=True)
class BackendSettings:
    db_path: Path = field(repr=False)
    app_config: AppConfig
    fetch_pause: float = 1


def load_settings(values: Mapping[str, str] | None = None) -> BackendSettings:
    """Read the database path and reuse the app's local source validation."""
    values = os.environ if values is None else values
    path = values.get("DEPOT_DB_PATH", "").strip()
    if not path or path.startswith("<") or path == "CHANGE_ME":
        raise ConfigurationError("Backend-Konfiguration fehlt: DEPOT_DB_PATH.")
    try:
        pause = float(values.get("DEPOT_FETCH_PAUSE", "1"))
        if not isfinite(pause) or pause < 0:
            raise ValueError
    except ValueError:
        raise ConfigurationError("DEPOT_FETCH_PAUSE muss eine endliche, nicht negative Sekundenzahl sein.") from None
    app_config = load_config(ChainMap({"PORTFOLIO_MODE": Mode.LOCAL}, values))
    return BackendSettings(Path(path).expanduser().resolve(), app_config, pause)
