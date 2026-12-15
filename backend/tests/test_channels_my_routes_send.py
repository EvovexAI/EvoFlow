"""channels.my_routes + channels.send_message explicit-route allowlist."""

from __future__ import annotations

import pytest

from evoflow.admin.errors import ValidationError
from evoflow.admin import platform_handlers as H


def test_channels_my_routes_requires_agent_code(monkeypatch):
    monkeypatch.setattr(
        "evoflow.authz.agent_actor.get_current_agent_actor",
        lambda: "",
    )
    with pytest.raises(ValidationError, match="agent_code"):
        H.channels_my_routes({})


def test_channels_my_routes_from_session_key(monkeypatch):
    monkeypatch.setattr(
        "evoflow.authz.agent_actor.get_current_agent_actor",
        lambda: "",
    )

    def _routes(code, *, limit=100, session_key=""):
        assert code == "content-ops"
        return {
            "ok": True,
            "agent_code": code,
            "channels": [{"channel": "feishu", "usable": True, "targets": []}],
            "usable_channel_count": 1,
        }

    monkeypatch.setattr("evoflow.runtime.ports.list_my_push_routes", _routes)
    out = H.channels_my_routes(
        {"session_key": "proactive:content-ops:chat:feishu:oc_x"}
    )
    assert out["ok"] is True
    assert out["agent_code"] == "content-ops"
    assert out["usable_channel_count"] == 1


def test_send_message_explicit_route_uses_chosen(monkeypatch):
    """An allowlisted explicit route goes through the ONE unified sender."""
    captured: dict = {}

    def _allowed(*, agent_code, channel, target_id, session_key=""):
        assert channel == "feishu"
        assert target_id == "ou_bound"
        return {
            "ok": True,
            "channel": "feishu",
            "target_id": "ou_bound",
            "account_id": "content-ops",
        }

    def _unified(
        *,
        channel,
        target_id,
        text="",
        paths=None,
        title="",
        account_id="",
        return_none_if_unavailable=False,
    ):
        captured.update(
            {
                "channel": channel,
                "target_id": target_id,
                "text": text,
                "account_id": account_id,
            }
        )
        return {
            "ok": True,
            "channel": channel,
            "chat_id": target_id,
            "account_id": account_id,
            "route": "chosen",
        }

    monkeypatch.setattr("evoflow.runtime.ports.route_allowed_for_agent", _allowed)
    # Single implementation: no second sender (push_to_chosen_target) may run.
    monkeypatch.setattr(H, "_push_via_unified_entry", _unified)
    monkeypatch.setattr(
        "evoflow.runtime.ports.push_to_chosen_target",
        lambda **_k: (_ for _ in ()).throw(AssertionError("must use unified push_text")),
    )
    monkeypatch.setattr(
        "evoflow.runtime.ports.push_to_inbound_origin",
        lambda **_k: (_ for _ in ()).throw(AssertionError("must not use origin")),
    )

    out = H.channels_send_message(
        {
            "session_key": "proactive:content-ops:chat:panel:x",
            "agent_code": "content-ops",
            "channel": "feishu",
            "target_id": "ou_bound",
            "text": "日报好了",
        }
    )
    assert out["ok"] is True
    assert out["route"] == "chosen"
    assert captured["channel"] == "feishu"
    assert captured["target_id"] == "ou_bound"
    assert captured["account_id"] == "content-ops"


def test_send_message_unvalidated_route_falls_back_to_origin(monkeypatch):
    """Stray channel/chat_id must not hijack; fall back to inbound origin when session exists."""
    monkeypatch.setattr(
        "evoflow.runtime.ports.route_allowed_for_agent",
        lambda **_k: {
            "ok": False,
            "error": "route_not_allowed",
            "hint": "目标不在本岗可用路由里",
        },
    )

    def _origin(*, session_key, text="", paths=None, title=""):
        return {
            "ok": True,
            "channel": "feishu",
            "chat_id": "oc_from_session",
            "account_id": "aigc-prompt-reverser",
        }

    monkeypatch.setattr("evoflow.runtime.ports.push_to_inbound_origin", _origin)

    out = H.channels_send_message(
        {
            "session_key": "proactive:aigc-prompt-reverser:chat:feishu:oc_from_session",
            "text": "图在这里",
            "channel": "wecom",
            "chat_id": "oc_wrong",
            "account_id": "wrong-bot",
        }
    )
    assert out["ok"] is True
    assert out["channel"] == "feishu"
    assert out["chat_id"] == "oc_from_session"


def test_send_message_unvalidated_route_without_session_errors(monkeypatch):
    monkeypatch.setattr(
        "evoflow.runtime.ports.route_allowed_for_agent",
        lambda **_k: {"ok": False, "error": "route_not_allowed", "hint": "先 my_routes"},
    )
    with pytest.raises(ValidationError, match="my_routes|route"):
        H.channels_send_message(
            {
                "channel": "feishu",
                "target_id": "oc_nobody",
                "text": "hi",
                "agent_code": "content-ops",
            }
        )
