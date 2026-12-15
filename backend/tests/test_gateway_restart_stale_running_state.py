"""Gateway 重启后的陈旧 ``running`` 状态不得再把会话钉在「运行中」。

现网（2026-12-15 09:37）：Gateway 与 LangGraph 一起重载后，LangGraph sqlite 里
重启前的 run 记录以 ``status=running`` 原样读回（无 worker、cancel 是空操作）；
对账据此 kept，``ensure_session_run_active`` 还把会话行 heal 回 running ——
界面标题「Running」、输入框变停止键、history-watch 无限轮询。
同一时刻 ``warm_bash`` 子任务行也停在 running（shell 进程已随旧进程消亡）。
"""

from __future__ import annotations

import time
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.gateway import run_status_reconcile as rsr

TID = "thread-restart-1"
OLD_RUN = "01a27754-a1f3-7ba0-af5f-0d3acfd7db54"
OLD_CREATED = "2026-12-15T01:32:44.915921+00:00"


def _managed(monkeypatch: pytest.MonkeyPatch, *, on: bool) -> None:
    """托管模式 = 桌面端拉起 Gateway 时附带 EVOFLOW_LANGGRAPH_PORT。"""
    monkeypatch.setattr(rsr, "_COLAUNCHED_RUNTIME", None)
    monkeypatch.setattr(rsr, "_LOGGED_PRE_START_RUNS", set())
    if on:
        monkeypatch.setenv("EVOFLOW_LANGGRAPH_PORT", "8384")
    else:
        monkeypatch.delenv("EVOFLOW_LANGGRAPH_PORT", raising=False)
        import evoflow.langgraph_deployment as ld

        monkeypatch.setattr(ld, "langgraph_url_points_to_gateway_self", lambda: False)


def _client(runs: list[dict]) -> SimpleNamespace:
    resp = MagicMock()
    resp.status_code = 200
    resp.json = MagicMock(return_value={"runs": runs})
    cancel_resp = MagicMock()
    cancel_resp.status_code = 200
    return SimpleNamespace(
        get=AsyncMock(return_value=resp),
        post=AsyncMock(return_value=cancel_resp),
    )


def _no_local_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rsr, "_thread_has_active_proxy", lambda _tid: False)
    monkeypatch.setattr(rsr, "_collab_phase_is_active", lambda _tid: False)
    rsr.invalidate_runs_probe_cache()


@pytest.mark.asyncio
async def test_pre_start_running_run_is_dead_in_managed_mode(monkeypatch):
    _managed(monkeypatch, on=True)
    _no_local_stream(monkeypatch)
    # 本进程启动晚于该 run 的创建时间
    monkeypatch.setattr(rsr, "_GATEWAY_PROCESS_STARTED_AT", time.time())

    active = await rsr._langgraph_has_active_run(
        _client([{"run_id": OLD_RUN, "status": "running", "created_at": OLD_CREATED}]),
        TID,
        run_id=OLD_RUN,
    )
    assert active is False


@pytest.mark.asyncio
async def test_pre_start_running_run_does_not_mask_a_live_run(monkeypatch):
    _managed(monkeypatch, on=True)
    _no_local_stream(monkeypatch)
    monkeypatch.setattr(rsr, "_GATEWAY_PROCESS_STARTED_AT", time.time())
    live_created = "2999-01-01T00:00:00+00:00"

    active = await rsr._langgraph_has_active_run(
        _client(
            [
                {"run_id": OLD_RUN, "status": "running", "created_at": OLD_CREATED},
                {"run_id": "run-live", "status": "running", "created_at": live_created},
            ]
        ),
        TID,
        run_id="run-live",
    )
    assert active is True


@pytest.mark.asyncio
async def test_pre_start_pending_run_still_counts_as_live(monkeypatch):
    """LangGraph 启动时会重新入队 pending run，它确实会恢复执行，不能误杀。"""
    _managed(monkeypatch, on=True)
    _no_local_stream(monkeypatch)
    monkeypatch.setattr(rsr, "_GATEWAY_PROCESS_STARTED_AT", time.time())

    active = await rsr._langgraph_has_active_run(
        _client([{"run_id": "run-pending", "status": "pending", "created_at": OLD_CREATED}]),
        TID,
    )
    assert active is True


@pytest.mark.asyncio
async def test_run_without_created_at_keeps_old_behaviour(monkeypatch):
    _managed(monkeypatch, on=True)
    _no_local_stream(monkeypatch)
    monkeypatch.setattr(rsr, "_GATEWAY_PROCESS_STARTED_AT", time.time())

    active = await rsr._langgraph_has_active_run(
        _client([{"run_id": "run-unknown", "status": "running"}]), TID
    )
    assert active is True


@pytest.mark.asyncio
async def test_pre_start_running_run_still_live_for_separate_runtime(monkeypatch):
    """非托管部署：Gateway 重启不等于 LangGraph 重启，旧 run 可能真的还在跑。"""
    _managed(monkeypatch, on=False)
    _no_local_stream(monkeypatch)
    monkeypatch.setattr(rsr, "_GATEWAY_PROCESS_STARTED_AT", time.time())

    active = await rsr._langgraph_has_active_run(
        _client([{"run_id": OLD_RUN, "status": "running", "created_at": OLD_CREATED}]),
        TID,
        run_id=OLD_RUN,
    )
    assert active is True


@pytest.mark.asyncio
async def test_discover_active_run_id_skips_pre_start_running(monkeypatch):
    _managed(monkeypatch, on=True)
    monkeypatch.setattr(rsr, "_GATEWAY_PROCESS_STARTED_AT", time.time())

    rid = await rsr.discover_active_run_id(
        _client([{"run_id": OLD_RUN, "status": "running", "created_at": OLD_CREATED}]),
        TID,
    )
    assert rid is None


@pytest.mark.asyncio
async def test_reconcile_clears_session_pinned_by_pre_start_run(monkeypatch):
    _managed(monkeypatch, on=True)
    _no_local_stream(monkeypatch)
    monkeypatch.setattr(rsr, "_GATEWAY_PROCESS_STARTED_AT", time.time())
    import evoflow.persistence.stream_mirror_repositories as mirrors

    monkeypatch.setattr(mirrors, "get_mirror_meta", lambda _sk: None)
    monkeypatch.setattr(mirrors, "clear_mirror", lambda _sk: None)
    ended: list[dict] = []
    monkeypatch.setattr(
        rsr, "force_end_session_turn", lambda **kw: ended.append(kw), raising=False
    )

    action = await rsr.reconcile_session_run_row(
        _client([{"run_id": OLD_RUN, "status": "running", "created_at": OLD_CREATED}]),
        session_key="agent:main:restart",
        thread_id=TID,
        run_id="01a27755-cancelled",
    )
    assert action == "cleared"
    assert len(ended) == 1
    assert ended[0]["source"] == "reconcile_clear"


def test_startup_drops_orphan_warm_bash_works(tmp_path, monkeypatch):
    db_path = tmp_path / f"runtime_{uuid.uuid4().hex[:8]}.db"
    monkeypatch.setenv("EVOFLOW_DB_PATH", str(db_path))
    from evoflow.persistence.db import get_db, reset_db_for_tests
    from evoflow.persistence.schema import ensure_app_schema
    from evoflow.persistence.session_runtime_repository import (
        KIND_SUBAGENT,
        KIND_WARM_BASH,
        drop_orphan_warm_bash_works,
        upsert_child_work,
    )

    reset_db_for_tests()
    try:
        ensure_app_schema(get_db())
        cutoff = time.time()
        sk = f"sess_{uuid.uuid4().hex[:8]}"
        upsert_child_work(session_key=sk, kind=KIND_WARM_BASH, ref_id="old-thread", status="running")
        get_db().execute(
            "UPDATE evoflow_session_child_works SET started_at = ? WHERE ref_id = 'old-thread'",
            ("2026-12-14T00:00:00+00:00",),
        )
        fresh = upsert_child_work(session_key=sk, kind=KIND_WARM_BASH, ref_id="new-thread", status="running")
        assert fresh is not None and fresh["status"] == "running"
        upsert_child_work(session_key=sk, kind=KIND_SUBAGENT, ref_id="old-sub", status="running")
        get_db().execute(
            "UPDATE evoflow_session_child_works SET started_at = ? WHERE ref_id = 'old-sub'",
            ("2026-12-14T00:00:00+00:00",),
        )

        dropped = drop_orphan_warm_bash_works(started_before=cutoff)
        assert dropped == 1

        rows = {
            r["ref_id"]: r["status"]
            for r in get_db().execute(
                "SELECT ref_id, status FROM evoflow_session_child_works WHERE session_key = ?",
                (sk,),
            ).fetchall()
        }
        assert rows == {"old-thread": "dropped", "new-thread": "running", "old-sub": "running"}
    finally:
        reset_db_for_tests()
        monkeypatch.delenv("EVOFLOW_DB_PATH", raising=False)


@pytest.mark.asyncio
async def test_startup_hook_runs_both_sweeps(monkeypatch):
    _managed(monkeypatch, on=True)
    calls: list[str] = []
    import evoflow.persistence.live_run_repositories as live
    import evoflow.persistence.session_runtime_repository as runtime

    monkeypatch.setattr(live, "sweep_stale_running_snapshots", lambda **_kw: {"swept": 0, "scanned": 0})
    monkeypatch.setattr(runtime, "drop_orphan_warm_bash_works", lambda **_kw: calls.append("warm_bash") or 2)
    monkeypatch.setattr(rsr, "reconcile_stale_session_runs", lambda **_kw: calls.append("reconcile"))

    await rsr.wait_and_reconcile_on_startup()

    assert calls == ["warm_bash", "reconcile"]
