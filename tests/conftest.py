"""Shared pytest configuration preventing host Telegram credentials from leaking into tests."""

import shutil

import pytest


@pytest.fixture(autouse=True)
def _clear_telegram_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure tests only send Telegram alerts when they explicitly configure credentials."""
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """Delete the temporary files of a passing run; a full run would leave about 2 GB on the Pi.

    ``tmp_path_retention_policy = "failed"`` is no alternative: it frees a path after each test, the next test with a
    similar name reuses it and then hits Streamlit caches keyed by that path.

    :param session: Finished session; only the controller of ``pytest-xdist`` cleans up, never its workers.
    :param exitstatus: Exit code of the run, 0 if all tests passed.
    """
    factory = getattr(session.config, "_tmp_path_factory", None)
    if exitstatus == 0 and factory is not None and not hasattr(session.config, "workerinput"):
        # Private attribute: getbasetemp() would create a directory if no test used one.
        basetemp = factory._basetemp
        if basetemp is not None:
            shutil.rmtree(basetemp, ignore_errors=True)
