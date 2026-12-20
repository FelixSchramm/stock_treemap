"""Shared pytest configuration preventing host Telegram credentials from leaking into tests."""

import pytest


@pytest.fixture(autouse=True)
def _clear_telegram_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ensure tests only send Telegram alerts when they explicitly configure credentials."""
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("TELEGRAM_CHAT_ID", raising=False)
