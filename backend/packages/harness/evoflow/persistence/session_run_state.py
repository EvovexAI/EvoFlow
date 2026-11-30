"""Run status and token totals on ``evoflow_chat_sessions`` (sidebar source of truth).

Gateway and agents should prefer ``evoflow.session_execution.lifecycle`` for
``start_session_turn`` / ``end_session_turn`` instead of calling these helpers directly.

DB ``run_status`` uses terminal outcomes (``done``, ``cancelled``, ``fail``, …),
not ``idle``. ``idle`` is legacy read-only and normalized to ``done``.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from evoflow.persistence.db import get_db, run_db_read, run_db_transaction
from evoflow.persistence.session_repositories import find_session_key_by_thread_id
from evoflow.timeutil import utc_now_iso_z

logger = logging.getLogger(__name__)

RUN_STATUS_RUNNING = "running"
RUN_STATUS_PENDING = "pending"
RUN_STATUS_DONE = "done"
RUN_STATUS_SUCCESS = "success"
RUN_STATUS_FAIL = "fail"
RUN_STATUS_ERROR = "error"
RUN_STATUS_CANCELLED = "cancelled"
RUN_STATUS_STOPPED = "stopped"

# Legacy — never written to DB; normalized on read.
RUN_STATUS_IDLE = "idle"

_ACTIVE_RUN_STATUSES = frozenset({RUN_STATUS_RUNNING, RUN_STATUS_PENDING})
_TERMINAL_RUN_STATUSES = frozenset(
    {
        RUN_STATUS_DONE,
        RUN_STATUS_SUCCESS,
        RUN_STATUS_FAIL,
        RUN_STATUS_ERROR,
        RUN_STATUS_CANCELLED,
        RUN_STATUS_STOPPED,
        "completed",
        RUN_STATUS_IDLE,
    }
)


def normalize_run_status(status: str | None) -> str:
    """Map legacy/empty DB values to a terminal outcome for API reads."""
    st = str(status or "").strip().lower()
    if not st or st == RUN_STATUS_IDLE:
        return RUN_STATUS_DONE
    if st in _ACTIVE_RUN_STATUSES:
        return st
    if st == "completed":
        return RUN_STATUS_DONE
    return st


def resolve_terminal_run_status(*, reason: str = "", source: str = "") -> str:
    """Pick a DB terminal status from lifecycle reason/source."""
    r = str(reason or "").strip().lower()
    s = str(source or "").strip().lower()
    blob = f"{r} {s}"
    if r in {"user_stop", "client_disconnect", "client_restart", "client_attach", "cancelled", "stopped", "stop"}:
        return RUN_STATUS_CANCELLED
    if "client_disconnect" in blob or "client_restart" in blob or "client_attach" in blob:
        return RUN_STATUS_CANCELLED
    if "user_stop" in blob:
        return RUN_STATUS_CANCELLED
    if r in {"error", "fail", "failed"} or s in {"error", "fail", "failed"}:
        return RUN_STATUS_FAIL
    if r in {"success"} or s in {"success"}:
        return RUN_STATUS_SUCCESS
    return RUN_STATUS_DONE


def derive_execution_phase(run_status: str | None) -> str:
    """Runtime phase for API: active statuses pass through; else normalized terminal."""
    st = str(run_status or "").strip().lower()
    if st in _ACTIVE_RUN_STATUSES:
        return st
    return normalize_run_status(st)


def _coerce_terminal_status(terminal_status: str | None, *, reason: str = "", source: str = "") -> str:
    st = str(terminal_status or "").strip().lower()
    if not st or st == RUN_STATUS_IDLE or st in _ACTIVE_RUN_STATUSES:
        st = resolve_terminal_run_status(reason=reason, source=source)
    if st == RUN_STATUS_IDLE or st in _ACTIVE_RUN_STATUSES:
        st = RUN_STATUS_DONE
    return st


def _resolve_session_key(*, session_key: str | None = None, thread_id: str | None = None) -> str | None:
    sk = str(session_key or "").strip()
    if sk:
        return sk
    tid = str(thread_id or "").strip()
    if not tid:
        return None
    return find_session_key_by_thread_id(tid)


def mark_session_run_started(
    *,
    session_key: str | None = None,
    thread_id: str | None = None,
    run_id: str | None = None,
    status: str = RUN_STATUS_RUNNING,
    conn: Any = None,
) -> bool:
    sk = _resolve_session_key(session_key=session_key, thread_id=thread_id)
    if not sk:
        return False
    st = str(status or RUN_STATUS_RUNNING).strip().lower()
    if st not in _ACTIVE_RUN_STATUSES:
        st = RUN_STATUS_RUNNING
    rid = str(run_id or "").strip() or None
    now = utc_now_iso_z()
    existing_rid = peek_current_run_id(session_key=sk, thread_id=thread_id)
    same_run_rebind = bool(rid and existing_rid and rid == existing_rid)

    def _write(db: Any) -> None:
        # Do not touch updated_at: run lifecycle is not chat activity. Startup
        # reconcile clears many running rows with the same clock and would
        # otherwise make every session show the same sidebar update time.
        # Same-run rebind must keep current_turn_started_at (written once per turn).
        if same_run_rebind:
            db.execute(
                """
                UPDATE evoflow_chat_sessions
                SET run_status = ?, current_run_id = ?,
                    current_turn_ended_at = NULL
                WHERE session_key = ? AND is_deleted = 0
                """,
                (st, rid, sk),
            )
        else:
            db.execute(
                """
                UPDATE evoflow_chat_sessions
                SET run_status = ?, current_run_id = ?,
                    current_turn_started_at = ?, current_turn_ended_at = NULL
                WHERE session_key = ? AND is_deleted = 0
                """,
                (st, rid, now, sk),
            )

    if conn is not None:
        _write(conn)
    else:
        run_db_transaction(_write)
    if same_run_rebind:
        return True
    if conn is not None:
        return True
    try:
        from evoflow.persistence.stream_mirror_repositories import clear_mirror

        clear_mirror(sk)
    except Exception:
        logger.debug("clear stream mirror on run start failed session_key=%s", sk, exc_info=True)
    return True


def patch_session_current_run_id(
    *,
    session_key: str | None = None,
    thread_id: str | None = None,
    run_id: str,
) -> bool:
    """Adopt LangGraph run id on an active session without clearing stream mirror."""
    sk = _resolve_session_key(session_key=session_key, thread_id=thread_id)
    rid = str(run_id or "").strip()
    if not sk or not rid:
        return False
    existing = peek_current_run_id(session_key=sk, thread_id=thread_id)
    if existing == rid:
        return True

    tid = str(thread_id or "").strip() or None
    if not tid:
        try:
            from evoflow.persistence.session_repositories import get_session_run_status_fields

            row = get_session_run_status_fields(sk) or {}
            tid = str(row.get("thread_id") or row.get("threadId") or "").strip() or None
        except Exception:
            tid = None

    def _write(db: Any) -> None:
        db.execute(
            """
            UPDATE evoflow_chat_sessions
            SET run_status = ?, current_run_id = ?
            WHERE session_key = ? AND is_deleted = 0
            """,
            (RUN_STATUS_RUNNING, rid, sk),
        )

    run_db_transaction(_write)
    if tid:
        try:
            from evoflow.persistence.stream_mirror_repositories import touch_mirror_meta

            touch_mirror_meta(sk, thread_id=tid, run_id=rid)
        except Exception:
            logger.debug("touch mirror meta on run id patch failed session=%s", sk, exc_info=True)
    return True


def peek_current_run_id(
    *,
    session_key: str | None = None,
    thread_id: str | None = None,
) -> str | None:
    """Read ``current_run_id`` before ``mark_session_run_ended`` clears it.

    Soft-fail on ``db_process_lock_timeout``: this is often called from
    ``TranscriptMiddleware.before_model`` on LangGraph's asyncio bg-loop.
    Raising there kills the whole run and LangGraph serde redacts it to
    ``An internal error occurred`` (looks like a model failure). Skip peek
    instead — caller can continue without a stable run_id stamp.
    """
    sk = _resolve_session_key(session_key=session_key, thread_id=thread_id)
    if not sk:
        return None
    try:
        row = (
            get_db()
            .execute(
                "SELECT current_run_id FROM evoflow_chat_sessions WHERE session_key = ? AND is_deleted = 0",
                (sk,),
            )
            .fetchone()
        )
    except Exception as exc:
        msg = str(exc).lower()
        if "db_process_lock_timeout" in msg or "database is locked" in msg:
            logger.warning(
                "peek_current_run_id skipped (db busy) session=%s: %s",
                sk[:48],
                str(exc)[:180],
            )
            return None
        raise
    if not row:
        return None
    rid = str(row[0] or "").strip()
    return rid or None


def mark_session_run_ended(
    *,
    session_key: str | None = None,
    thread_id: str | None = None,
    terminal_status: str | None = None,
    reason: str = "",
    source: str = "",
    conn: Any = None,
) -> bool:
    sk = _resolve_session_key(session_key=session_key, thread_id=thread_id)
    if not sk:
        # 【self-evolution-bot · 2026-11-27 · 第138轮 · 模型:deepseek-v4-1-flash-261017】
        # 修：原来只有一句 WARNING「cannot resolve session_key」，把两种性质完全不同的事混成一栏：
        #   ① 孤儿线程——thread_remint 换了 thread_id 后旧 id 在 sessions 表里**一行都没有**，
        #      没有行可写，返回 False 是**正确行为**，不是缺陷；
        #   ② 有行但解析失败——真问题（该写的没写）。
        # 现网取证（2026-11-27 统计脚本报的 6 次）：三个 thread_id（5d93c631×3 /
        # 5c4e090e×2 / 4bd04c9d×1）在 evoflow_chat_sessions（含 is_deleted=1）、
        # evoflow_chat_messages、evoflow_chat_live_runs 三张表**全 0 行**，
        # 全库 run_status='running' 仅 1 行 → 这 6 次没有一次是真未收口。
        # 若不拆开，统计会把「无目标可写」当成产品故障报给用户。
        tid = str(thread_id or "").strip()
        orphan = False
        if tid:
            try:
                row = (
                    get_db()
                    .execute(
                        "SELECT 1 FROM evoflow_chat_sessions WHERE thread_id = ? LIMIT 1",
                        (tid,),
                    )
                    .fetchone()
                )
                orphan = row is None
            except Exception:
                orphan = False
        if orphan:
            logger.info(
                "mark_session_run_ended: orphan thread (no session row for thread_id=%s) "
                "session_key=%s source=%s — nothing to write, not a defect",
                tid,
                session_key,
                source,
            )
        else:
            logger.warning(
                "mark_session_run_ended: cannot resolve session_key session_key=%s thread_id=%s — DB run_status NOT updated",
                session_key,
                thread_id,
            )
        return False
    st = _coerce_terminal_status(terminal_status, reason=reason, source=source)
    now = utc_now_iso_z()

    def _write(db: Any) -> None:
        # Keep last-activity updated_at intact (see mark_session_run_started).
        prev_row = db.execute(
            "SELECT current_run_id, current_turn_started_at FROM evoflow_chat_sessions WHERE session_key = ? AND is_deleted = 0",
            (sk,),
        ).fetchone()
        prev_run_id = str(prev_row[0] or "").strip() if prev_row else ""
        started_raw = str(prev_row[1] or "").strip() if prev_row else ""
        db.execute(
            """
            UPDATE evoflow_chat_sessions
            SET run_status = ?, current_run_id = NULL,
                current_turn_ended_at = ?
            WHERE session_key = ? AND is_deleted = 0
            """,
            (st, now, sk),
        )
        # 兜底盖章:写入路径漏盖的回合尾(竞态/中断),按回合终态区分
        # completed / interrupted(ZCode「已停止」),失败不阻断回合收尾。
        if prev_run_id and started_raw:
            try:
                from evoflow.persistence.timestamps import coerce_to_epoch_ms

                duration_ms = max(
                    0, coerce_to_epoch_ms(now) - coerce_to_epoch_ms(started_raw)
                )
                state = (
                    "interrupted"
                    if st in (RUN_STATUS_CANCELLED, RUN_STATUS_ERROR, "fail", "aborted", "stopped")
                    else "completed"
                )
                db.execute(
                    """
                    UPDATE evoflow_chat_messages
                    SET turn_started_at = COALESCE(turn_started_at, ?),
                        turn_duration_ms = COALESCE(turn_duration_ms, ?),
                        turn_state = COALESCE(turn_state, ?)
                    WHERE session_key = ? AND run_id = ? AND role = 'assistant'
                      AND turn_state IS NULL
                    """,
                    (started_raw, duration_ms, state, sk, prev_run_id),
                )
            except Exception:
                logger.debug(
                    "mark_session_run_ended: turn stamp failed session=%s", sk, exc_info=True
                )

    if conn is not None:
        _write(conn)
    else:
        run_db_transaction(_write)
    # Panel / chat path: session terminal also closes open collab chat calls.
    try:
        from evoflow.collab.chat_callback import on_target_run_finished

        on_target_run_finished(
            session_key=sk,
            run_status=st,
            summary=f"session_run_ended:{reason or source or st}",
            error="",
        )
    except Exception:
        logger.debug(
            "mark_session_run_ended: collab chat callback skipped session=%s",
            sk,
            exc_info=True,
        )
    # Initiator side: flush soft-wakes deferred while this chat was busy.
    try:
        from evoflow.collab.chat_callback import try_resume_awaiting_for_initiator_session

        try_resume_awaiting_for_initiator_session(sk)
    except Exception:
        logger.debug(
            "mark_session_run_ended: deferred collab resume skipped session=%s",
            sk,
            exc_info=True,
        )
    try:
        from evoflow.collab.employee_child_work import (
            safe_complete_origin_employee_child_works,
            soft_session_end_may_complete_icons,
        )
        from evoflow.proactive.chat_session import parse_proactive_session_key

        agent_code = str(parse_proactive_session_key(sk).get("agent_code") or "").strip()
        if agent_code and st in {
            "completed",
            "failed",
            "error",
            "cancelled",
            "canceled",
            "done",
            "idle",
        }:
            why = f"{reason or ''}|{source or ''}|{st}"
            if soft_session_end_may_complete_icons(
                employee_session_key=sk,
                agent_code=agent_code,
                run_status=st,
                reason=why,
            ):
                safe_complete_origin_employee_child_works(
                    agent_code=agent_code,
                    employee_session_key=sk,
                    status="completed" if st in {"completed", "done", "idle"} else st,
                )
    except Exception:
        logger.debug(
            "mark_session_run_ended: origin employee icon complete skipped session=%s",
            sk,
            exc_info=True,
        )
    return True


def add_session_token_usage(
    session_key: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    total_tokens: int | None = None,
    cache_read_tokens: int = 0,
    cache_creation_tokens: int = 0,
    cache_miss_tokens: int = 0,
    conn: Any = None,
) -> None:
    sk = str(session_key or "").strip()
    if not sk:
        return
    inp = max(0, int(input_tokens or 0))
    out = max(0, int(output_tokens or 0))
    tot = max(0, int(total_tokens if total_tokens is not None else 0))
    if tot <= 0 and (inp or out):
        tot = inp + out
    cread = max(0, int(cache_read_tokens or 0))
    ccreate = max(0, int(cache_creation_tokens or 0))
    cmiss = max(0, int(cache_miss_tokens or 0))
    if inp <= 0 and out <= 0 and tot <= 0 and cread <= 0 and ccreate <= 0 and cmiss <= 0:
        return

    def _write(db: Any) -> None:
        db.execute(
            """
            UPDATE evoflow_chat_sessions
            SET
                input_tokens = COALESCE(input_tokens, 0) + ?,
                output_tokens = COALESCE(output_tokens, 0) + ?,
                total_tokens = COALESCE(total_tokens, 0) + ?,
                cache_read_tokens = COALESCE(cache_read_tokens, 0) + ?,
                cache_creation_tokens = COALESCE(cache_creation_tokens, 0) + ?,
                cache_miss_tokens = COALESCE(cache_miss_tokens, 0) + ?,
                updated_at = ?
            WHERE session_key = ? AND is_deleted = 0
            """,
            (inp, out, tot, cread, ccreate, cmiss, utc_now_iso_z(), sk),
        )

    if conn is not None:
        _write(conn)
        return
    run_db_transaction(_write)


def list_all_active_sessions(*, limit: int = 500) -> list[dict[str, Any]]:
    """All sessions marked running/pending in SQLite (for startup reconciliation / home live strip).

    Uses the read pool — must not touch ``get_db()`` write lock. Task-center
    catalog enrich runs this from ``asyncio.to_thread``; a write-locked scan
    freezes the event loop and IM streams time out as opaque「处理请求时出错」.
    """
    lim = max(1, min(int(limit or 500), 2000))

    def _query(conn: Any) -> list[Any]:
        return conn.execute(
            """
        SELECT session_key, thread_id, current_run_id, run_status,
               title, agent_id, updated_at, collab_task_id, context_json
        FROM evoflow_chat_sessions
        WHERE is_deleted = 0
          AND run_status IN ('running', 'pending')
        ORDER BY updated_at DESC
        LIMIT ?
        """,
            (lim,),
        ).fetchall()

    rows = run_db_read(_query)
    out: list[dict[str, Any]] = []
    for row in rows:
        sk = str(row[0] or "").strip()
        if not sk:
            continue
        tid = str(row[1] or "").strip() or None
        rid = str(row[2] or "").strip() or None
        st = str(row[3] or RUN_STATUS_RUNNING).strip().lower() or RUN_STATUS_RUNNING
        title = str(row[4] or "").strip() or None
        agent_id = str(row[5] or "").strip() or None
        updated_at = str(row[6] or "").strip() or None
        collab_task_id = str(row[7] or "").strip() or None
        # Workflow executor sessions carry main_task_id in context (R-4 dedicated
        # sessions); the workflow main task row has thread_id=None and a different
        # collab_task_id, so this is the only join key that finds them.
        main_task_id: str | None = None
        try:
            ctx = json.loads(row[8]) if row[8] else None
            if isinstance(ctx, dict):
                mtid = str(ctx.get("main_task_id") or "").strip()
                main_task_id = mtid or None
        except Exception:
            main_task_id = None
        out.append(
            {
                "session_key": sk,
                "thread_id": tid,
                "run_id": rid,
                "status": st,
                "title": title,
                "agent_id": agent_id,
                "updated_at": updated_at,
                "collab_task_id": collab_task_id,
                "main_task_id": main_task_id,
            }
        )
    return out


def list_active_sessions_for_keys(session_keys: list[str]) -> list[dict[str, Any]]:
    """Rows for ``GET /langgraph/active-sessions`` from SQLite (no LangGraph scan)."""
    keys = [str(k).strip() for k in session_keys if str(k).strip()]
    if not keys:
        return []
    placeholders = ",".join("?" * len(keys))

    def _query(conn: Any) -> list[Any]:
        return conn.execute(
            f"""
        SELECT session_key, thread_id, current_run_id, run_status
        FROM evoflow_chat_sessions
        WHERE is_deleted = 0
          AND session_key IN ({placeholders})
          AND run_status IN ('running', 'pending')
        """,
            keys,
        ).fetchall()

    rows = run_db_read(_query)
    out: list[dict[str, Any]] = []
    for row in rows:
        sk = str(row[0] or "").strip()
        tid = str(row[1] or "").strip() or None
        rid = str(row[2] or "").strip() or None
        st = str(row[3] or RUN_STATUS_RUNNING).strip().lower() or RUN_STATUS_RUNNING
        out.append(
            {
                "session_key": sk,
                "thread_id": tid,
                "run_id": rid,
                "status": st,
                "source": "evoflow_chat_sessions",
            }
        )
    return out


def is_run_status_active(status: str | None) -> bool:
    return str(status or "").strip().lower() in _ACTIVE_RUN_STATUSES


# 用户显式停止后的终态 — reconcile 不得 idle→running heal（LangGraph 取消有延迟时）
_USER_STOP_TERMINAL_STATUSES = frozenset(
    {
        RUN_STATUS_CANCELLED,
        RUN_STATUS_STOPPED,
        "canceled",
        "aborted",
    }
)


def is_user_stop_terminal_status(status: str | None) -> bool:
    """True when DB reflects an explicit user/client stop — do not heal back to running."""
    return str(status or "").strip().lower() in _USER_STOP_TERMINAL_STATUSES
