"""Permanent IM credential errors persist channel enabled=false once."""

from __future__ import annotations

from app.channels.auth_fail_disable import (
    disable_channel_after_permanent_auth_error,
    reset_auth_fail_disable_for_tests,
)


def test_disable_channel_persists_enabled_false(monkeypatch):
    reset_auth_fail_disable_for_tests()
    saved: dict = {}

    monkeypatch.setattr(
        "evoflow.persistence.config_repositories.get_all_channel_configs",
        lambda: {"wecom": {"enabled": True, "bot_id": "x"}},
    )

    def _upsert(platform: str, document: dict) -> None:
        saved["platform"] = platform
        saved["doc"] = dict(document)

    monkeypatch.setattr(
        "evoflow.persistence.config_repositories.upsert_channel_config",
        _upsert,
    )
    monkeypatch.setattr(
        "app.channels.service.get_channel_service",
        lambda: None,
    )

    assert disable_channel_after_permanent_auth_error("wecom", detail="invalid bot_id")
    assert saved["platform"] == "wecom"
    assert saved["doc"]["enabled"] is False

    # Second call in same process is a no-op.
    saved.clear()
    assert (
        disable_channel_after_permanent_auth_error("wecom", detail="invalid bot_id")
        is False
    )
    assert saved == {}
