"""channels.send_message → department group timeline."""

from __future__ import annotations

import pytest

from evoflow.admin.errors import ValidationError
from evoflow.admin import platform_handlers as H
from evoflow.proactive import dept_group_outbound as out


def test_parse_dept_id_from_session_keys():
    assert out.parse_dept_id_from_session_key("dept:aigc:chat") == "aigc"
    assert (
        out.parse_dept_id_from_session_key("proactive:director:chat:dept-aigc") == "aigc"
    )
    assert (
        out.parse_dept_id_from_session_key("proactive:director:chat:dept-aigc:r3")
        == "aigc"
    )
    assert out.parse_dept_id_from_session_key("agent:main:xxx") == ""


def test_resolve_explicit_dept_id(monkeypatch):
    monkeypatch.setattr(out, "_load_session_ctx", lambda _sk: {})
    hit = out.resolve_dept_outbound_target(
        session_key="",
        args={"dept_id": "aigc", "agent_code": "director", "agent_name": "导演"},
    )
    assert hit is not None
    assert hit["dept_id"] == "aigc"
    assert hit["group_sk"] == "dept:aigc:chat"
    assert hit["agent_code"] == "director"


def test_resolve_from_dept_sticky_ctx(monkeypatch):
    monkeypatch.setattr(
        out,
        "_load_session_ctx",
        lambda _sk: {
            "dept_group_im": True,
            "dept_group_id": "aigc",
            "dept_group_name": "AIGC",
            "dept_group_timeline_session": "dept:aigc:chat",
            "proactive_agent_code": "storyboard",
            "agent_name": "分镜师",
        },
    )
    hit = out.resolve_dept_outbound_target(
        session_key="proactive:storyboard:chat:dept-aigc",
        args={},
    )
    assert hit is not None
    assert hit["dept_id"] == "aigc"
    assert hit["agent_name"] == "分镜师"


def test_force_im_skips_dept_without_explicit_dept(monkeypatch):
    monkeypatch.setattr(
        out,
        "_load_session_ctx",
        lambda _sk: {"dept_group_id": "aigc", "dept_group_im": True},
    )
    hit = out.resolve_dept_outbound_target(
        session_key="proactive:x:chat:dept-aigc",
        args={"target": "feishu"},
    )
    assert hit is None


def test_channels_send_message_dept_route(monkeypatch):
    captured: dict = {}
    audits: list[dict] = []

    monkeypatch.setattr(
        "evoflow.proactive.dept_group_outbound.resolve_dept_outbound_target",
        lambda **_kw: {
            "dept_id": "aigc",
            "group_sk": "dept:aigc:chat",
            "dept_name": "AIGC",
            "agent_code": "director",
            "agent_name": "导演",
        },
    )

    def _append(**kwargs):
        captured.update(kwargs)
        return {
            "ok": True,
            "channel": "dept_group",
            "chat_id": "aigc",
            "dept_id": "aigc",
            "session_key": "dept:aigc:chat",
            "message_id": "dept-send-x",
            "attachments": kwargs.get("paths") or [],
            "text": kwargs.get("text") or "",
            "agent_code": "director",
        }

    monkeypatch.setattr(
        "evoflow.proactive.dept_group_outbound.append_dept_group_outbound",
        _append,
    )
    monkeypatch.setattr(
        H,
        "_record_channels_send_audit",
        lambda **kw: audits.append(kw),
    )

    out_msg = H.channels_send_message(
        {
            "session_key": "proactive:director:chat:dept-aigc",
            "text": "成片",
            "image_url": r"D:\outs\frame.png",
        }
    )
    assert out_msg["ok"] is True
    assert out_msg["channel"] == "dept_group"
    assert out_msg.get("recorded") is True
    assert captured["paths"] == [r"D:\outs\frame.png"]
    assert captured["text"] == "成片"
    assert audits and audits[0]["channel"] == "dept_group"
    assert audits[0]["status"] == "ok"


def test_channels_send_message_still_requires_route():
    with pytest.raises(ValidationError, match="session_key|dept_id"):
        H.channels_send_message({"text": "hi"})


def test_normalize_attachments_kinds():
    atts = out.normalize_outbound_attachments(
        [r"D:\a\shot.png", "https://cdn.example/x.pdf", "note.txt"]
    )
    assert atts[0]["kind"] == "image"
    assert atts[0]["name"] == "shot.png"
    assert atts[1]["kind"] == "file"
    assert atts[2]["kind"] == "file"


def test_resolve_speaker_display_name_prefers_role(monkeypatch):
    class _Role:
        role_name = "AIGC导演"

    monkeypatch.setattr(
        "evoflow.proactive.employee_prompting.identity.load_role_for_code",
        lambda _code: _Role(),
    )
    assert out.resolve_speaker_display_name("aigc-director", "aigc-director") == "AIGC导演"
    assert out.resolve_speaker_display_name("aigc-director", "分镜师") == "分镜师"
