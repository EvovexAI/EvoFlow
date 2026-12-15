"""Unbound employees must not attempt Feishu work-report or approval pushes."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from evoflow.proactive.feishu_notify import (
    _outbound_feishu_target,
    push_wrap_digest_card,
)


def _role(*, channels: list[str], open_id: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        agent_code="code-agent",
        role_name="研发",
        department="",
        config=SimpleNamespace(approval_channels=channels, feishu_open_id=open_id),
    )


def _report() -> dict:
    return {"think_summary": "修了登录页失败重试", "counts": {"failed": 1}}


@pytest.fixture(autouse=True)
def _no_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "evoflow.proactive.push_binding_repo.RolePushBindingRepository.get_policy",
        lambda _code: None,
    )


def test_historical_default_channels_without_binding_are_not_a_target() -> None:
    role = _role(channels=["desktop", "feishu"])
    assert _outbound_feishu_target(role) is None


def test_explicit_desktop_only_ignores_stale_open_id() -> None:
    role = _role(channels=["desktop"], open_id="ou_stale")
    assert _outbound_feishu_target(role) is None


def test_bound_open_id_resolves_when_feishu_channel_listed() -> None:
    role = _role(channels=["desktop", "feishu"], open_id="ou_bound")
    assert _outbound_feishu_target(role) == ("ou_bound", "open_id")


def test_unbound_wrap_digest_does_not_record_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[dict] = []
    monkeypatch.setattr(
        "evoflow.proactive.feishu_notify._log_notify",
        lambda **kwargs: logged.append(kwargs),
    )
    channel = MagicMock()
    monkeypatch.setattr("evoflow.proactive.feishu_notify._feishu_channel", lambda account_id="": channel)

    mid = asyncio.run(push_wrap_digest_card(_role(channels=["desktop", "feishu"]), _report()))

    assert mid is None
    assert logged == []
    channel.send_proactive_wrap_card.assert_not_called()


def test_bound_wrap_digest_records_when_channel_down(monkeypatch: pytest.MonkeyPatch) -> None:
    logged: list[dict] = []
    monkeypatch.setattr(
        "evoflow.proactive.feishu_notify._log_notify",
        lambda **kwargs: logged.append(kwargs),
    )
    monkeypatch.setattr("evoflow.proactive.feishu_notify._feishu_channel", lambda account_id="": None)

    mid = asyncio.run(
        push_wrap_digest_card(_role(channels=["desktop", "feishu"], open_id="ou_bound"), _report())
    )

    assert mid is None
    assert logged and logged[0]["error"] == "feishu_not_running"
    assert logged[0]["kind"] == "wrap_digest"


class _Svc:
    """ChannelService stub: multi-bot installs register ``feishu:<code>`` only."""

    def __init__(self, running: dict[str, bool]) -> None:
        self._channels = {}
        for key, is_up in running.items():
            ch = MagicMock()
            ch.is_running = is_up
            self._channels[key] = ch

    def get_account_channel(self, name: str, account_id: str = "") -> object | None:
        key = f"{name}:{account_id}" if account_id else name
        ch = self._channels.get(key)
        return ch if ch is not None and getattr(ch, "is_running", False) else None


def _patch_service(monkeypatch: pytest.MonkeyPatch, svc: _Svc) -> None:
    monkeypatch.setattr("evoflow.runtime.ports.get_channel_service", lambda: svc)


def test_feishu_channel_resolves_per_account_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seven bots online, no bare ``feishu`` slot — must not read as not-running."""
    from evoflow.proactive.feishu_notify import _feishu_channel

    _patch_service(monkeypatch, _Svc({"feishu:sales-bot": True, "feishu:xiaomi": True}))

    assert _feishu_channel("sales-bot") is not None
    assert _feishu_channel("xiaomi") is not None


def test_feishu_channel_named_bot_not_running_is_none(monkeypatch: pytest.MonkeyPatch) -> None:
    """A named bot that is down must not silently borrow another bot's client."""
    from evoflow.proactive.feishu_notify import _feishu_channel

    _patch_service(monkeypatch, _Svc({"feishu:sales-bot": False, "feishu:xiaomi": True}))

    assert _feishu_channel("sales-bot") is None


def test_feishu_channel_unnamed_never_guesses_among_many(monkeypatch: pytest.MonkeyPatch) -> None:
    from evoflow.proactive.feishu_notify import _feishu_channel

    _patch_service(monkeypatch, _Svc({"feishu:sales-bot": True, "feishu:xiaomi": True}))

    assert _feishu_channel() is None


def test_feishu_channel_unnamed_ok_when_single_or_bare(monkeypatch: pytest.MonkeyPatch) -> None:
    from evoflow.proactive.feishu_notify import _feishu_channel

    _patch_service(monkeypatch, _Svc({"feishu": True}))
    assert _feishu_channel() is not None

    _patch_service(monkeypatch, _Svc({"feishu:sales-bot": True}))
    assert _feishu_channel() is None, "single account still needs the caller to name it"
