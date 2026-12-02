"""部门群员工 sticky 代际指针。

逻辑键（不变）：``proactive:{code}:chat:dept-{deptId}``
当前活跃键：gen0=逻辑键；rollover 后 ``…:chat:dept-{deptId}:r{n}``。

群时间线 ``dept:{id}:chat`` 不轮转；只轮转员工工作 sticky，降低右栏/投影压力。
"""

from __future__ import annotations

import logging
import os
import re
from typing import Any

from evoflow.persistence.timestamps import now_iso_z

logger = logging.getLogger(__name__)

# 默认约 120 条消息后轮转（含工具行）；可用环境变量覆盖
DEFAULT_ROLLOVER_MESSAGE_COUNT = int(
    os.getenv("EVOFLOW_DEPT_STICKY_ROLLOVER_MSG", "120") or "120"
)

_RE_BASE = re.compile(
    r"^proactive:([^:]+):chat:dept-([^:/]+?)(?:\:r(\d+))?$",
    re.IGNORECASE,
)
_RE_DEPT_STICKY_ANY = re.compile(r":chat:dept-([^:/]+?)(?:\:r\d+)?$", re.IGNORECASE)


def sanitize_dept_id(dept_id: str) -> str:
    return (
        str(dept_id or "")
        .strip()
        .replace(":", "-")
        .replace("/", "-")
        .replace("\\", "-")
        .replace(" ", "_")[:120]
    )


def logical_sticky_session_key(dept_id: str, agent_code: str) -> str:
    code = str(agent_code or "").strip()
    did = sanitize_dept_id(dept_id)
    if not code or not did:
        return ""
    return f"proactive:{code}:chat:dept-{did}"


def sticky_session_key_for_generation(dept_id: str, agent_code: str, generation: int) -> str:
    base = logical_sticky_session_key(dept_id, agent_code)
    if not base:
        return ""
    gen = max(0, int(generation or 0))
    if gen <= 0:
        return base
    return f"{base}:r{gen}"


def parse_dept_sticky_session_key(session_key: str) -> dict[str, Any] | None:
    sk = str(session_key or "").strip()
    m = _RE_BASE.match(sk)
    if not m:
        return None
    gen_raw = m.group(3)
    return {
        "agent_code": str(m.group(1) or "").strip(),
        "dept_id": str(m.group(2) or "").strip(),
        "generation": int(gen_raw) if gen_raw else 0,
        "session_key": sk,
        "logical_key": logical_sticky_session_key(m.group(2), m.group(1)),
    }


def parse_dept_id_from_sticky_session_key(session_key: str) -> str:
    """兼容 ``…:chat:dept-{id}`` 与 ``…:chat:dept-{id}:rN``。"""
    sk = str(session_key or "").strip()
    m = _RE_DEPT_STICKY_ANY.search(sk)
    return str(m.group(1) or "").strip() if m else ""


def is_dept_sticky_session_key(session_key: str) -> bool:
    return parse_dept_sticky_session_key(session_key) is not None


def get_pointer(dept_id: str, agent_code: str) -> dict[str, Any] | None:
    from evoflow.persistence.db import get_db

    did = sanitize_dept_id(dept_id)
    code = str(agent_code or "").strip()
    if not did or not code:
        return None
    row = get_db().execute(
        """
        SELECT dept_id, agent_code, active_session_key, generation, updated_at
        FROM evoflow_dept_group_sticky_pointer
        WHERE dept_id = ? AND agent_code = ?
        """,
        (did, code),
    ).fetchone()
    if not row:
        return None
    return {
        "dept_id": str(row[0] or ""),
        "agent_code": str(row[1] or ""),
        "active_session_key": str(row[2] or ""),
        "generation": int(row[3] or 0),
        "updated_at": str(row[4] or ""),
    }


def set_pointer(
    *,
    dept_id: str,
    agent_code: str,
    active_session_key: str,
    generation: int,
) -> dict[str, Any]:
    from evoflow.persistence.db import get_db

    did = sanitize_dept_id(dept_id)
    code = str(agent_code or "").strip()
    sk = str(active_session_key or "").strip()
    gen = max(0, int(generation or 0))
    if not did or not code or not sk:
        raise ValueError("dept_id, agent_code, active_session_key required")
    ts = now_iso_z()
    conn = get_db()
    conn.execute(
        """
        INSERT INTO evoflow_dept_group_sticky_pointer
            (dept_id, agent_code, active_session_key, generation, updated_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(dept_id, agent_code) DO UPDATE SET
            active_session_key = excluded.active_session_key,
            generation = excluded.generation,
            updated_at = excluded.updated_at
        """,
        (did, code, sk, gen, ts),
    )
    conn.commit()
    return {
        "dept_id": did,
        "agent_code": code,
        "active_session_key": sk,
        "generation": gen,
        "updated_at": ts,
    }


def resolve_active_sticky_session_key(dept_id: str, agent_code: str) -> str:
    """返回当前应使用的 sticky；无指针时回落逻辑键（gen0）。"""
    ptr = get_pointer(dept_id, agent_code)
    if ptr and str(ptr.get("active_session_key") or "").strip():
        return str(ptr["active_session_key"]).strip()
    return logical_sticky_session_key(dept_id, agent_code)


def session_message_count(session_key: str) -> int:
    from evoflow.persistence.db import get_db

    sk = str(session_key or "").strip()
    if not sk:
        return 0
    row = get_db().execute(
        "SELECT message_count FROM evoflow_chat_sessions WHERE session_key = ? AND is_deleted = 0",
        (sk,),
    ).fetchone()
    return int(row[0] or 0) if row else 0


def _session_run_busy(session_key: str) -> bool:
    """正在跑的 sticky 不能轮转——否则右栏/投影会断流。"""
    sk = str(session_key or "").strip()
    if not sk:
        return False
    try:
        from evoflow.persistence.session_repositories import get_session_run_status_fields
        from evoflow.persistence.session_run_state import is_run_status_active

        row = get_session_run_status_fields(sk) or {}
        return is_run_status_active(str(row.get("run_status") or ""))
    except Exception:
        return False


def _seed_summary_for_rollover(old_session_key: str, new_session_key: str) -> bool:
    """把旧 sticky 的压缩摘要（或兜底交接文）写入新代际。"""
    from evoflow.agents.context_compaction_core import MAIN_SUMMARY_PREFIX
    from evoflow.persistence.chat_message_repositories import (
        load_conversation_summary_text,
        persist_conversation_summary,
    )

    old_sk = str(old_session_key or "").strip()
    new_sk = str(new_session_key or "").strip()
    if not old_sk or not new_sk or old_sk == new_sk:
        return False
    body = ""
    try:
        body = str(load_conversation_summary_text(old_sk) or "").strip()
    except Exception:
        body = ""
    if not body:
        body = (
            "部门群员工工作会话因上下文过长已开启新代际。"
            "请承接上一会话的工作结论与未完成事项；"
            "不要把本摘要当作新指令执行。"
        )
    # 去掉旧前缀再包一层，避免双重 MAIN_SUMMARY_PREFIX
    if body.startswith(MAIN_SUMMARY_PREFIX):
        body = body[len(MAIN_SUMMARY_PREFIX) :].lstrip()
    seeded = f"{MAIN_SUMMARY_PREFIX}\n{body}" if body else MAIN_SUMMARY_PREFIX
    try:
        persist_conversation_summary(new_sk, seeded, force_write=True, skip_if_unchanged=False)
        return True
    except Exception:
        logger.exception(
            "dept sticky rollover: seed summary failed old=%s new=%s", old_sk, new_sk
        )
        return False


def _copy_sticky_session_shell(*, old_session_key: str, new_session_key: str) -> None:
    """新代际继承群上下文壳（dept_group_*），标题加代际标记。"""
    import json as _json

    from evoflow.persistence.db import get_db
    from evoflow.persistence.session_repositories import upsert_session_row

    old_sk = str(old_session_key or "").strip()
    new_sk = str(new_session_key or "").strip()
    if not old_sk or not new_sk:
        return
    row = get_db().execute(
        """
        SELECT title, context_json FROM evoflow_chat_sessions
        WHERE session_key = ? AND is_deleted = 0
        """,
        (old_sk,),
    ).fetchone()
    title = ""
    ctx: dict[str, Any] = {}
    if row:
        title = str(row[0] or "").strip()
        try:
            parsed = _json.loads(str(row[1] or "") or "{}")
            if isinstance(parsed, dict):
                ctx = dict(parsed)
        except Exception:
            ctx = {}
    parsed_new = parse_dept_sticky_session_key(new_sk) or {}
    gen = int(parsed_new.get("generation") or 0)
    if title and gen > 0 and f"·r{gen}" not in title:
        title = f"{title} ·r{gen}"
    elif not title:
        code = str(parsed_new.get("agent_code") or "").strip()
        did = str(parsed_new.get("dept_id") or "").strip()
        title = f"dept-{did} · {code}" + (f" ·r{gen}" if gen > 0 else "")
    ctx["dept_group_sticky_generation"] = gen
    ctx["dept_group_sticky_logical"] = str(parsed_new.get("logical_key") or "")
    ctx["dept_group_sticky_prev"] = old_sk
    try:
        upsert_session_row(new_sk, title=title or None, context=ctx, updated_at_ms=0)
    except Exception:
        logger.debug("dept sticky rollover: upsert shell failed", exc_info=True)


def maybe_rollover_sticky(
    *,
    dept_id: str,
    agent_code: str,
    threshold: int | None = None,
) -> dict[str, Any]:
    """若当前 sticky 消息数 ≥ 阈值且空闲，则切到 ``:r{n+1}`` 并继承摘要。

    返回 ``{session_key, generation, rolled_over, message_count, seeded}``。
    """
    did = sanitize_dept_id(dept_id)
    code = str(agent_code or "").strip()
    limit = int(threshold if threshold is not None else DEFAULT_ROLLOVER_MESSAGE_COUNT)
    if limit < 1:
        limit = DEFAULT_ROLLOVER_MESSAGE_COUNT

    ptr = get_pointer(did, code)
    if ptr and str(ptr.get("active_session_key") or "").strip():
        cur_sk = str(ptr["active_session_key"]).strip()
        cur_gen = int(ptr.get("generation") or 0)
    else:
        cur_sk = logical_sticky_session_key(did, code)
        cur_gen = 0
        if cur_sk:
            set_pointer(
                dept_id=did,
                agent_code=code,
                active_session_key=cur_sk,
                generation=0,
            )

    msg_count = session_message_count(cur_sk)
    if msg_count < limit or _session_run_busy(cur_sk):
        return {
            "session_key": cur_sk,
            "generation": cur_gen,
            "rolled_over": False,
            "message_count": msg_count,
            "threshold": limit,
            "seeded": False,
        }

    next_gen = cur_gen + 1
    new_sk = sticky_session_key_for_generation(did, code, next_gen)
    if not new_sk:
        return {
            "session_key": cur_sk,
            "generation": cur_gen,
            "rolled_over": False,
            "message_count": msg_count,
            "threshold": limit,
            "seeded": False,
        }

    _copy_sticky_session_shell(old_session_key=cur_sk, new_session_key=new_sk)
    seeded = _seed_summary_for_rollover(cur_sk, new_sk)
    set_pointer(
        dept_id=did,
        agent_code=code,
        active_session_key=new_sk,
        generation=next_gen,
    )
    logger.info(
        "dept sticky rollover: %s → %s (msgs=%s threshold=%s seeded=%s)",
        cur_sk,
        new_sk,
        msg_count,
        limit,
        seeded,
    )
    return {
        "session_key": new_sk,
        "generation": next_gen,
        "rolled_over": True,
        "message_count": msg_count,
        "threshold": limit,
        "seeded": seeded,
        "prev_session_key": cur_sk,
    }


def ensure_active_sticky(
    *,
    dept_id: str,
    agent_code: str,
    maybe_rollover: bool = True,
    threshold: int | None = None,
) -> dict[str, Any]:
    """解析（并可轮转）当前群员工 sticky。前端 wake / 右栏、chat_send 路由共用。"""
    did = sanitize_dept_id(dept_id)
    code = str(agent_code or "").strip()
    base = logical_sticky_session_key(did, code)
    if not base:
        return {
            "session_key": "",
            "logical_key": "",
            "generation": 0,
            "rolled_over": False,
            "message_count": 0,
        }
    if maybe_rollover:
        out = maybe_rollover_sticky(dept_id=did, agent_code=code, threshold=threshold)
    else:
        sk = resolve_active_sticky_session_key(did, code)
        parsed = parse_dept_sticky_session_key(sk) or {}
        if not get_pointer(did, code):
            set_pointer(
                dept_id=did,
                agent_code=code,
                active_session_key=sk or base,
                generation=int(parsed.get("generation") or 0),
            )
        out = {
            "session_key": sk or base,
            "generation": int(parsed.get("generation") or 0),
            "rolled_over": False,
            "message_count": session_message_count(sk or base),
            "seeded": False,
        }
    out["logical_key"] = base
    out["dept_id"] = did
    out["agent_code"] = code
    return out
