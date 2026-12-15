"""Gateway 重启后首条消息：先冷会话水合再写投影。

现场（2026-12-15，会话 c29aef89）：Gateway 在 01:04:57 重启，内存投影清空。
01:06:08 用户再发消息时，``mirror_ensure_transcript_user_input`` 直接在空会话上
写入，镜像日志为 ``ensure_transcript_appended header_rid=1 user_rid=2``——与前端
仍持有的持久历史 1…1650 撞号，新轮回复在页面上不显示；同时重启前遗留的 running
轮次头（rowId 1649）因会话已有行而被 ``hydrate_session_from_transcript`` 永久跳过，
卡片「工作中」无限计时。

Run: cd backend && python -m pytest tests/test_v4_cold_hydrate_before_author.py -v
"""

from __future__ import annotations

import inspect
import json
from typing import Any
from unittest.mock import patch

import pytest

from app.gateway.v4 import agui_mirror as _am
from app.gateway.v4.agui_mirror import mirror_cold_hydrate, mirror_ensure_transcript_user_input
from app.gateway.v4.conversation import HUB, V4ConversationHub
from app.gateway.v4.hydration import hydrate_session_from_transcript

THREAD = "cold-hydrate-before-author-test"


def _msg(role: str, content: str, *, rid: str, ts: str) -> dict[str, Any]:
    return {
        "role": role,
        "content_json": json.dumps({"content": content}),
        "message_id": rid,
        "run_id": "run-old",
        "created_at": ts,
        "turn_started_at": "2026-12-15T00:59:00.000000+08:00",
        "turn_duration_ms": 220000,
        "turn_state": "completed",
    }


# 重启前已落库的一轮完整对话（用户问 + 助手答）。
PERSISTED = [
    _msg("user", "肯定啊，修复好啊", rid="m-old-user", ts="2026-12-15T01:00:00.000000+08:00"),
    _msg("assistant", "好，我会一并修复。", rid="m-old-asst", ts="2026-12-15T01:03:20.000000+08:00"),
]


def _db_patches(**overrides: Any) -> tuple[Any, ...]:
    """水合依赖的 DB 读全部打桩；``overrides`` 键为 ``sk / deleted / messages /
    run_status / durable_head / durable_tail / fingerprint``。"""
    patches = [
        patch("evoflow.persistence.session_repositories.find_session_key_by_thread_id", return_value="agent:main:test"),
        patch("evoflow.persistence.session_repositories.is_session_deleted", return_value=False),
        patch("app.gateway.v4.hydration._load_messages", return_value=list(PERSISTED)),
        patch("app.gateway.v4.hydration.read_run_status_row", return_value=None),
        patch("app.gateway.v4.durable_replay.read_durable_head", return_value=None),
        patch("app.gateway.v4.durable_replay.replay_durable_tail", return_value=0),
        patch("app.gateway.v4.hydration.transcript_fingerprint_for_thread", return_value=""),
    ]
    return tuple(patches)


@pytest.fixture()
def cold_thread(monkeypatch: pytest.MonkeyPatch) -> str:
    """干净的 thread + 绑定当前 HUB 的 mirror 单例（同 ensure_transcript 用例的做法）。"""
    monkeypatch.setattr(_am, "_MIRROR_DISABLED", False)
    _am._MIRROR = None  # noqa: SLF001
    HUB._sessions.pop(THREAD, None)  # noqa: SLF001
    yield THREAD
    _am._MIRROR = None  # noqa: SLF001
    HUB._sessions.pop(THREAD, None)  # noqa: SLF001


def _rows(tid: str) -> list[dict[str, Any]]:
    sess = HUB.get_session(tid)
    assert sess is not None
    return sorted(sess.rows.values(), key=lambda r: int(r["rowId"]))


async def test_cold_hydrate_loads_history_and_continues_row_ids() -> None:
    hub = V4ConversationHub()
    patches = _db_patches()
    for p in patches:
        p.start()
    try:
        elapsed_ms, rows = await hub.cold_hydrate(THREAD)
    finally:
        for p in patches:
            p.stop()
    sess = hub.get_session(THREAD)
    assert sess is not None
    assert rows == len(sess.rows) and rows > 0
    assert elapsed_ms >= 0.0
    assert max(int(r["rowId"]) for r in sess.rows.values()) < sess.next_row_id


async def test_cold_hydrate_is_noop_once_rows_exist() -> None:
    hub = V4ConversationHub()
    hub._get_or_create_session(THREAD).rows[7] = {"rowId": 7, "kind": "assistantText"}
    with patch("app.gateway.v4.hydration._load_messages") as load:
        elapsed_ms, rows = await hub.cold_hydrate(THREAD)
    assert (elapsed_ms, rows) == (0.0, 1)
    load.assert_not_called()


async def test_first_message_after_restart_appends_after_history(cold_thread: str) -> None:
    """回归现场：冷会话上首条消息的轮次头不得从 rowId=1 起写。"""
    patches = _db_patches()
    for p in patches:
        p.start()
    try:
        hydrated = await mirror_cold_hydrate(cold_thread)
        assert hydrated > 0, "重启后内存投影为空，写入前必须先水合出持久历史"
        persisted_max = max(int(r["rowId"]) for r in _rows(cold_thread))
        assert mirror_ensure_transcript_user_input(cold_thread, "咋样了", message_id="m-new")
    finally:
        for p in patches:
            p.stop()

    rows = _rows(cold_thread)
    ids = [int(r["rowId"]) for r in rows]
    assert len(ids) == len(set(ids)), "新旧行不得撞号"
    new_user = [r for r in rows if str(r.get("entityId") or "") == "m-new"]
    assert new_user, "新用户气泡必须落在投影里"
    running_headers = [int(r["rowId"]) for r in rows if r.get("kind") == "turnHeader" and r.get("state") == "running"]
    assert running_headers, "新轮头应为 running"
    assert min(running_headers) == persisted_max + 1, "新轮必须紧接在持久历史之后（现场 bug：header_rid=1）"
    assert int(new_user[0]["rowId"]) == persisted_max + 2


async def test_hot_session_skips_hydrate(cold_thread: str) -> None:
    """常规热会话（已有投影行）发消息不得触发水合。"""
    HUB._get_or_create_session(cold_thread).rows[3] = {"rowId": 3, "kind": "assistantText"}  # noqa: SLF001
    with patch.object(V4ConversationHub, "cold_hydrate", autospec=True) as cold:
        assert await mirror_cold_hydrate(cold_thread) == 0
    cold.assert_not_called()


async def test_without_hydrate_cold_session_starts_from_row_one(cold_thread: str) -> None:
    """对照：不先水合直接写入，就是现场的 ``header_rid=1``（与持久历史撞号）。"""
    assert mirror_ensure_transcript_user_input(cold_thread, "咋样了", message_id="m-new")
    header = next(r for r in _rows(cold_thread) if r.get("kind") == "turnHeader")
    assert int(header["rowId"]) == 1


async def test_hydrate_failure_never_blocks_send(cold_thread: str) -> None:
    """水合失败只影响历史显示，不能把发消息打断。"""
    with patch.object(V4ConversationHub, "cold_hydrate", autospec=True, side_effect=RuntimeError("db down")):
        assert await mirror_cold_hydrate(cold_thread) == 0
    assert HUB.get_session(cold_thread) is None or not HUB.get_session(cold_thread).rows


def test_router_hydrates_before_ensuring_user_input() -> None:
    """路由里必须先 ``await mirror_cold_hydrate`` 再 ``mirror_ensure_transcript_user_input``。"""
    from app.gateway.routers import chat_sessions

    src = inspect.getsource(chat_sessions.append_session_message)
    hydrate_at = src.index("await mirror_cold_hydrate(")
    ensure_at = src.index("mirror_ensure_transcript_user_input(")
    assert hydrate_at < ensure_at


def test_hydrate_still_refuses_sessions_with_rows() -> None:
    """前提保持：水合本身对已有行的会话仍直接返回 0（所以必须在写入前做）。"""
    hub = V4ConversationHub()
    hub._get_or_create_session(THREAD).rows[1] = {"rowId": 1, "kind": "userInput"}
    with patch("app.gateway.v4.hydration._load_messages") as load:
        assert hydrate_session_from_transcript(hub, THREAD) == 0
    load.assert_not_called()
