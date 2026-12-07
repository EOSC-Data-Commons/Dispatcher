import logging

from app.logging_config import setup_logging


def test_aiosqlite_never_logs_bound_credentials_at_debug(monkeypatch):
    """Application DEBUG must not expose aiosqlite's bound SQL parameters."""
    monkeypatch.setattr(logging.getLogger(), "addHandler", lambda handler: None)

    setup_logging(log_level="DEBUG")

    assert logging.getLogger().level == logging.DEBUG
    assert logging.getLogger("aiosqlite").level == logging.INFO
    assert not logging.getLogger("aiosqlite").isEnabledFor(logging.DEBUG)
