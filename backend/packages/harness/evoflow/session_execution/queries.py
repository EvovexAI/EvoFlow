"""Session execution read model - ``evoflow_chat_sessions`` + sticky-run heal."""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import UTC, datetime
from typing import Any

import httpx

from evoflow.persistence import session_repositories as sess_repo
from evoflow.persistence.db import get_db, resolve_evolflow_db_path
from evoflow.persistence.session_run_state import (
    derive_execution_phase,
    is_run_status_active,
)

logger = logging.getLogger(__name__)

EXECUTION_STATE_SCHEMA_VERSION = 5

_RECENTLY_COMPLETED_WINDOW_S = int(os.getenv("EVOFLOW_RECENTLY_COMPLETED_WINDOW_S", "60") or "60")
# Cap LangGraph probe so a hung LG cannot stall every execution/state poll.
_HEAL_PROBE_TIMEOUT = httpx.Timeout(connect=1.5, read=3.0, write=3.0, pool=3.0)
# Hard ceiling for the whole execution/state handler (DB + heal). Under GIL /
# SQLite lock storms FE should get a degraded payload, not a 200s hang that
# makes every other API look dead (2026-11-17 hang dump).
try:
    _EXECUTION_STATE_TIMEOUT_S = float(
        os.getenv("EVOFLOW_EXECUTION_STATE_TIMEOUT_S", "4") or "4"
    )
except ValueError:
    _EXECUTION_STATE_TIMEOUT_S = 4.0
_EXECUTION_STATE_TIMEOUT_S = max(1.0, min(30.0, _EXECUTION_STATE_TIMEOUT_S))


def derive_executing(*, run_status: str) -> bool:
    """True when ``evoflow_chat_sessions.run_status`` is running or pending."""
    return is_run_status_active(run_status)


def _read_chat_session_run_row(session_key: str) -> dict[str, str | None] | None:
    """Single-table read: thread/run status + current-turn wall-clock bounds."""
    sk = str(session_key or "").strip()
    if not sk:
        return None
    row = (
        get_db()
        .execute(
            """
            SELECT thread_id, run_status, current_run_id,
                   current_turn_started_at, current_turn_ended_at
            FROM evoflow_chat_sessions
            WHERE session_key = ? AND is_deleted = 0
            """,
            (sk,),
        )
        .fetchone()
    )
    if not row:
        return None
    return {
        "thread_id": str(row[0] or "").strip() or None,
        "run_status": str(row[1] or "").strip().lower(),
        "current_run_id": str(row[2] or "").strip() or None,
        "current_turn_started_at": str(row[3] or "").strip() or None,
        "current_turn_ended_at": str(row[4] or "").strip() or None,
    }


def _check_recently_completed(
    *,
    run_status: str,
    run_id: str | None,
    turn_ended: str | None,
) -> dict[str, Any]:
    """Detect a run that completed within the recently-completed window.

    Uses ``current_turn_ended_at`` from ``evoflow_chat_sessions`` as the
    primary signal.  Completion status is derived from ``run_status`` so no
    extra DB query is needed.

    Returns dict with ``recently_completed``, ``recently_completed_run_id``,
    ``recently_completed_status``.
    """
    empty: dict[str, Any] = {
        "recently_completed": False,
        "recently_completed_run_id": None,
        "recently_completed_status": None,
    }
    if not turn_ended:
        return empty

    try:
        end_dt = datetime.fromisoformat(turn_ended.replace("Z", "+00:00"))
        if end_dt.tzinfo is None:
            end_dt = end_dt.replace(tzinfo=UTC)
        age_s = (datetime.now(UTC) - end_dt).total_seconds()
    except Exception:
        logger.debug("recently_completed: failed to parse turn_ended=%s", turn_ended, exc_info=True)
        return empty

    if not (0 <= age_s <= _RECENTLY_COMPLETED_WINDOW_S):
        return empty

    st = str(run_status or "").strip().lower()
    if st in ("fail", "error"):
        completion_status = "error"
    elif st in ("cancelled", "stopped"):
        completion_status = "cancelled"
    else:
        completion_status = "success"

    return {
        "recently_completed": True,
        "recently_completed_run_id": run_id,
        "recently_completed_status": completion_status,
    }


async def _heal_sticky_running_against_langgraph(
    *,
    session_key: str,
    thread_id: str,
    run_id: str | None,
) -> bool:
    """If SQLite says running but LangGraph has no live run, force-end the turn.

    History-watch / gear UI poll this endpoint; healing here clears sticky
    ``run_status=running`` after cancel/interrupt without waiting for startup
    reconcile. Returns True when DB was rewritten to terminal.
    """
    tid = str(thread_id or "").strip()
    sk = str(session_key or "").strip()
    if not tid or not sk:
        return False
    try:
        from evoflow.runtime.ports import is_thread_run_active

        async with httpx.AsyncClient(timeout=_HEAL_PROBE_TIMEOUT) as client:
            active = await is_thread_run_active(client, tid, run_id=run_id)
    except Exception:
        logger.debug(
            "execution_state heal probe failed session=%s thread=%s",
            sk,
            tid,
            exc_info=True,
        )
        return False
    if active is not False:
        return False
    from evoflow.session_execution.lifecycle import force_end_session_turn

    # force_end writes SQLite — never on the Gateway event loop (VACUUM / writers
    # can hold ``_lock`` for minutes and freeze every HTTP accept).
    marked = await _run_db(
        force_end_session_turn,
        session_key=sk,
        thread_id=tid,
        source="execution_state_heal",
        reason="langgraph_idle",
        terminal_status="done",
    )
    if marked:
        logger.info(
            "execution_state heal: cleared sticky running session=%s thread=%s run=%s",
            sk,
            tid,
            run_id or "?",
        )
    return bool(marked)


async def _run_db[T](fn: Any, /, *args: Any, **kwargs: Any) -> T:
    """Offload sync SQLite work; prefer Gateway DB pool when mounted."""
    try:
        from app.gateway.db_async import run_db as gateway_run_db
    except ImportError:
        return await asyncio.to_thread(fn, *args, **kwargs)
    return await gateway_run_db(fn, *args, **kwargs)


def _load_execution_state_db(session_key: str) -> dict[str, Any]:
    """All SQLite reads for execution/state (must run off the event loop)."""
    key = str(session_key or "").strip()
    if not key:
        raise ValueError("session_key required")
    if sess_repo.is_session_deleted(key):
        raise ValueError("session not found")
    db_row = _read_chat_session_run_row(key)
    # 【self-evolution-bot · 2026-11-27 · 第137轮 · 模型:deepseek-v4-1-flash-261017】
    # 为什么加这层兜底：前端轮询 execution/state 时偶尔会把 LangGraph 的 thread_id
    # （UUID 形态）当成 session_key 传进来 —— 实测 2026-11-27 全天 55 次
    # `execution/state :: session not found`、12 个不同 id，其中 2 个能在会话表里
    # 按 thread_id 精确命中（c3505a1f… / 8d0c6c33…）。这些假 404 会让前端一直轮询
    # 一个"查无此人"的编号，界面表现与"发消息没反应"完全一样。
    # 注意：只做 thread_id → session_key 的**读侧解析**，不改任何写入语义。
    if not db_row:
        try:
            from evoflow.persistence.session_repositories import (
                find_session_key_by_thread_id,
            )

            resolved = find_session_key_by_thread_id(key)
        except Exception:
            resolved = None
        if resolved and resolved != key:
            logger.info(
                "execution_state: auto-resolved thread_id→session_key thread=%s session=%s",
                key[:48],
                resolved[:48],
            )
            key = resolved
            db_row = _read_chat_session_run_row(key)
    if not db_row:
        raise ValueError("session not found")
    try:
        db_path = str(resolve_evolflow_db_path().resolve())
    except Exception:
        db_path = ""
    child_works: list[dict[str, Any]] = []
    try:
        from evoflow.persistence.session_runtime_repository import child_works_for_execution_state

        child_works = child_works_for_execution_state(key)
    except Exception:
        logger.debug("execution_state: child_works lookup failed session=%s", key, exc_info=True)
    return {"key": key, "db_row": db_row, "db_path": db_path, "child_works": child_works}


def _degraded_execution_state(
    session_key: str,
    *,
    reason: str,
    db_row: dict[str, str | None] | None = None,
) -> dict[str, Any]:
    """Soft fail for FE polls — never leave the request hanging for minutes.

    When ``db_row`` is available (cheap fallback after a full-path timeout),
    preserve run_status / executing so a SQLite lock storm does not look like
    an idle session — false idle drops FE heartbeats and lets the zombie
    sweeper cancel healthy workers (issue #120).
    """
    key = str(session_key or "").strip()
    thread_id = None
    run_id = None
    run_status_raw = ""
    turn_started = None
    turn_ended = None
    if db_row:
        thread_id = db_row.get("thread_id")
        run_id = db_row.get("current_run_id")
        run_status_raw = str(db_row.get("run_status") or "").strip().lower()
        turn_started = db_row.get("current_turn_started_at")
        turn_ended = db_row.get("current_turn_ended_at")
    executing = derive_executing(run_status=run_status_raw) if run_status_raw else False
    phase = derive_execution_phase(run_status_raw) if run_status_raw else "idle"
    return {
        "ok": False,
        "degraded": True,
        "reason": reason,
        "schemaVersion": EXECUTION_STATE_SCHEMA_VERSION,
        "dbPath": "",
        "sessionKey": key,
        "threadId": thread_id,
        "runId": run_id,
        "runStatus": run_status_raw,
        "runStatusRaw": run_status_raw,
        "currentTurnStartedAt": turn_started,
        "currentTurnEndedAt": turn_ended,
        "phase": phase,
        "executing": executing,
        "stopAllowed": executing,
        "attachRecommended": bool(thread_id and executing),
        "streamResumeRecommended": False,
        "goalActive": False,
        "awaitingToolApproval": False,
        "langgraphActive": executing,
        "gatewayStreamActive": False,
        "snapshotAvailable": False,
        "latestPartialText": "",
        "latestToolSummary": "",
        "lastEventAtMs": 0,
        "recently_completed": False,
        "recently_completed_run_id": None,
        "recently_completed_status": None,
        "childWorks": [],
        "openChildWorkCount": 0,
    }


async def _build_session_execution_state_inner(session_key: str) -> dict[str, Any]:
    """Return session run fields; heal sticky SQLite running vs LangGraph truth.

    Hot path for FE history-watch / gear poll. Must not call ``get_db()`` on the
    asyncio thread: during VACUUM or long writers the process ``_lock`` is held
    across SQLite busy-waits and a sync ``get_db()`` freezes the whole Gateway
    (2026-11-15 hang: execution/state waited 298s → new chat first_token_dead).
    """
    loaded = await _run_db(_load_execution_state_db, session_key)
    key = loaded["key"]
    db_row = loaded["db_row"]
    db_path = loaded["db_path"]
    child_works = loaded["child_works"]

    thread_id = db_row["thread_id"]
    run_status_raw = db_row["run_status"] or ""
    run_id = db_row["current_run_id"]
    turn_started = db_row["current_turn_started_at"]
    turn_ended = db_row["current_turn_ended_at"]
    executing = derive_executing(run_status=run_status_raw)

    if executing and thread_id:
        healed = await _heal_sticky_running_against_langgraph(
            session_key=key,
            thread_id=str(thread_id),
            run_id=run_id,
        )
        if healed:
            reloaded = await _run_db(_load_execution_state_db, key)
            db_row = reloaded["db_row"]
            child_works = reloaded["child_works"]
            db_path = reloaded["db_path"] or db_path
            thread_id = db_row["thread_id"]
            run_status_raw = db_row["run_status"] or ""
            run_id = db_row["current_run_id"]
            turn_started = db_row["current_turn_started_at"]
            turn_ended = db_row["current_turn_ended_at"]
            executing = derive_executing(run_status=run_status_raw)

    phase = derive_execution_phase(run_status_raw)

    # Detect recently-completed runs so the frontend can refresh messages
    # instead of attempting a stream-resume on a dead run.
    if executing:
        rc: dict[str, Any] = {
            "recently_completed": False,
            "recently_completed_run_id": None,
            "recently_completed_status": None,
        }
    else:
        rc = _check_recently_completed(
            run_status=run_status_raw,
            run_id=run_id,
            turn_ended=turn_ended,
        )

    return {
        "ok": True,
        "schemaVersion": EXECUTION_STATE_SCHEMA_VERSION,
        "dbPath": db_path,
        "sessionKey": key,
        "threadId": thread_id,
        "runId": run_id,
        "runStatus": run_status_raw,
        "runStatusRaw": run_status_raw,
        "currentTurnStartedAt": turn_started,
        "currentTurnEndedAt": turn_ended,
        "phase": phase,
        "executing": executing,
        "stopAllowed": executing,
        "attachRecommended": bool(thread_id and executing),
        "streamResumeRecommended": False,
        "goalActive": False,
        "awaitingToolApproval": False,
        "langgraphActive": executing,
        "gatewayStreamActive": False,
        "snapshotAvailable": False,
        "latestPartialText": "",
        "latestToolSummary": "",
        "lastEventAtMs": 0,
        "recently_completed": rc["recently_completed"],
        "recently_completed_run_id": rc["recently_completed_run_id"],
        "recently_completed_status": rc["recently_completed_status"],
        "childWorks": child_works,
        "openChildWorkCount": sum(
            1 for w in child_works if str(w.get("status") or "") in {"pending", "running"}
        ),
    }


async def build_session_execution_state(session_key: str) -> dict[str, Any]:
    """Public entry: hard-timeout wrapper around the SQLite + heal path.

    Timeout is configurable via ``EVOFLOW_EXECUTION_STATE_TIMEOUT_S`` (1–30s,
    default 4). On timeout, try one cheap run-row read before claiming idle so
    lock contention does not cascade into zombie cancels (issue #120).
    """
    try:
        return await asyncio.wait_for(
            _build_session_execution_state_inner(session_key),
            timeout=_EXECUTION_STATE_TIMEOUT_S,
        )
    except TimeoutError:
        logger.warning(
            "execution_state timed out after %.1fs session=%s",
            _EXECUTION_STATE_TIMEOUT_S,
            str(session_key or "")[:80],
        )
        fallback_row: dict[str, str | None] | None = None
        try:
            # Single-table SELECT only — no child_works / heal / tool derive.
            fallback_row = await asyncio.wait_for(
                _run_db(_read_chat_session_run_row, str(session_key or "").strip()),
                timeout=min(1.0, max(0.25, _EXECUTION_STATE_TIMEOUT_S * 0.25)),
            )
        except Exception:
            logger.debug(
                "execution_state timeout fallback read failed session=%s",
                str(session_key or "")[:80],
                exc_info=True,
            )
        return _degraded_execution_state(
            session_key, reason="timeout", db_row=fallback_row
        )
    except asyncio.CancelledError:
        raise
