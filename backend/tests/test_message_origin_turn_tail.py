"""Message-origin turn-tail: stamp helpers + <message_origin> block render."""

from __future__ import annotations

from evoflow.agents.message_origin_stamp import (
    EVF_MESSAGE_ATTACHMENTS_KEY,
    EVF_MESSAGE_SOURCE_KEY,
    normalize_message_attachments,
    resolve_proactive_message_origin,
    stamp_message_origin,
)
from evoflow.agents.middlewares.message_origin_live_footer_middleware import (
    _build_message_origin_block,
    _resolve_origin_type,
)


def test_normalize_attachments_keeps_name_path_mime():
    out = normalize_message_attachments(
        [
            {"path": "/tmp/a.png", "filename": "a.png", "mime": "image/png"},
            {"path": "", "name": ""},
            {"path": "D:/x/b.pdf", "name": "b.pdf"},
        ]
    )
    assert len(out) == 2
    assert out[0]["name"] == "a.png"
    assert out[0]["path"] == "/tmp/a.png"
    assert out[0]["mime"] == "image/png"
    assert out[1]["path"] == "D:/x/b.pdf"


def test_stamp_message_origin_writes_dedicated_keys():
    ctx: dict = {"session_key": "agent:main:x"}
    stamp_message_origin(
        ctx,
        source="panel",
        attachments=[{"path": "/a.png", "name": "a.png"}],
        overwrite=True,
    )
    assert ctx[EVF_MESSAGE_SOURCE_KEY] == "panel"
    assert ctx[EVF_MESSAGE_ATTACHMENTS_KEY][0]["path"] == "/a.png"


def test_resolve_origin_prefers_evf_message_source():
    assert (
        _resolve_origin_type({EVF_MESSAGE_SOURCE_KEY: "im", "source": "proactive"})
        == "im"
    )
    assert _resolve_origin_type({"channel": "feishu"}) == "im"
    assert _resolve_origin_type({"source": "automation"}) == "automation"
    assert (
        _resolve_origin_type(
            {"source": "proactive", "proactive_process": True, "triggered_by": "proactive_engine"}
        )
        == "duty"
    )
    assert _resolve_origin_type({"session_key": "agent:main:new-1"}) == "panel"


def test_build_block_includes_attachments_and_chat_id():
    block = _build_message_origin_block(
        {
            EVF_MESSAGE_SOURCE_KEY: "im",
            "channel": "feishu",
            "channel_chat_id": "oc_abc",
            "channel_user_id": "ou_1",
            EVF_MESSAGE_ATTACHMENTS_KEY: [
                {"name": "shot.png", "path": "/uploads/shot.png", "mime": "image/png"}
            ],
        }
    )
    assert "<message_origin>" in block
    assert "来源类型: im" in block
    assert "chat_id: oc_abc" in block
    assert "shot.png" in block
    assert "/uploads/shot.png" in block


def test_build_block_panel_with_session_key():
    block = _build_message_origin_block(
        {
            EVF_MESSAGE_SOURCE_KEY: "panel",
            "session_key": "proactive:self-evolution-bot:chat:x",
        }
    )
    assert "来源类型: panel" in block
    assert "session_key: proactive:self-evolution-bot:chat:x" in block
    assert "行为:" in block
    assert "桌面面板" in block


def test_build_block_duty_and_employee_behavior():
    duty = _build_message_origin_block({EVF_MESSAGE_SOURCE_KEY: "duty"})
    assert "来源类型: duty" in duty
    assert "wrap_up" in duty or "交班" in duty
    emp = _build_message_origin_block({EVF_MESSAGE_SOURCE_KEY: "employee"})
    assert "来源类型: employee" in emp
    assert "chat_send" in emp or "协作" in emp


def test_im_block_skips_behavior_duplicate():
    """IM reply policy lives in system <im_channel>; turn-tail must not duplicate."""
    block = _build_message_origin_block(
        {EVF_MESSAGE_SOURCE_KEY: "im", "channel": "feishu"}
    )
    assert "来源类型: im" in block
    assert "行为:" not in block


def test_resolve_proactive_message_origin_chat_send():
    assert resolve_proactive_message_origin("dispatch.chat_send") == "employee"
    assert resolve_proactive_message_origin("scheduler.tick") == "duty"
    assert resolve_proactive_message_origin("dispatch.xiaomi") == "duty"
    assert resolve_proactive_message_origin("") == "duty"
