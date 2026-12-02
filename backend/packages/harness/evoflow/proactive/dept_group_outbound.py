"""部门群出站：把文本/图片/文件投到 ``dept:{id}:chat`` 时间线。

``channels.send_message`` 在部门群 sticky / 显式 dept_id 时走这里，
把部门群当成与飞书/微信同级的「通道」。
"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import re
import time
from typing import Any
from urllib.parse import unquote, urlparse

logger = logging.getLogger(__name__)

_RE_DEPT_CHAT = re.compile(r"^dept:([^:]+):chat$", re.IGNORECASE)
# 兼容 gen0 ``…:chat:dept-{id}`` 与 rollover ``…:chat:dept-{id}:rN``
_RE_DEPT_STICKY = re.compile(r":chat:dept-([^:/]+?)(?:\:r\d+)?$", re.IGNORECASE)
_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}


def parse_dept_id_from_session_key(session_key: str) -> str:
    sk = str(session_key or "").strip()
    if not sk:
        return ""
    m = _RE_DEPT_CHAT.match(sk)
    if m:
        return str(m.group(1) or "").strip()
    m = _RE_DEPT_STICKY.search(sk)
    if m:
        return str(m.group(1) or "").strip()
    return ""


def _load_session_ctx(session_key: str) -> dict[str, Any]:
    import json as _json

    from evoflow.persistence.db import get_db

    row = get_db().execute(
        "SELECT context_json FROM evoflow_chat_sessions WHERE session_key = ? AND is_deleted = 0",
        (str(session_key or "").strip(),),
    ).fetchone()
    if not row or not str(row[0] or "").strip():
        return {}
    try:
        parsed = _json.loads(str(row[0]))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def resolve_dept_outbound_target(
    *,
    session_key: str = "",
    args: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Decide whether this send should land on a department group timeline.

    Returns ``{dept_id, group_sk, dept_name, agent_code, agent_name}`` or None.
    """
    raw = args if isinstance(args, dict) else {}
    sk = str(session_key or "").strip() or str(
        raw.get("session_key") or raw.get("sessionKey") or raw.get("session") or ""
    ).strip()
    explicit = str(
        raw.get("dept_id")
        or raw.get("deptId")
        or raw.get("department_id")
        or raw.get("departmentId")
        or ""
    ).strip()
    target = str(raw.get("target") or raw.get("channel") or raw.get("destination") or "").strip().lower()
    force_dept = target in {
        "dept",
        "dept_group",
        "department",
        "department_group",
        "group",
        "群",
        "部门群",
    }
    force_im = target in {"im", "feishu", "weixin", "wechat", "wecom", "dingtalk", "channel"}

    ctx = _load_session_ctx(sk) if sk else {}
    dept_id = (
        explicit
        or str(ctx.get("dept_group_id") or "").strip()
        or parse_dept_id_from_session_key(sk)
        or parse_dept_id_from_session_key(str(ctx.get("dept_group_timeline_session") or ""))
    )
    if not dept_id:
        return None
    if force_im and not explicit and not force_dept:
        # Explicit IM target wins unless caller also passed dept_id.
        return None
    # Default: dept sticky / dept_group_im sessions go to the group; plain IM keep channel path.
    in_dept = bool(
        force_dept
        or explicit
        or ctx.get("dept_group_im") in (True, 1, "1", "true", "True")
        or str(ctx.get("dept_group_id") or "").strip()
        or parse_dept_id_from_session_key(sk)
    )
    if not in_dept:
        return None

    group_sk = str(ctx.get("dept_group_timeline_session") or "").strip()
    if not group_sk:
        group_sk = f"dept:{dept_id}:chat"
    dept_name = str(
        raw.get("dept_name")
        or raw.get("deptName")
        or ctx.get("dept_group_name")
        or ""
    ).strip()
    agent_code = str(
        raw.get("agent_code")
        or raw.get("agentCode")
        or ctx.get("proactive_agent_code")
        or ctx.get("agent_code")
        or ""
    ).strip()
    agent_name = str(
        raw.get("agent_name")
        or raw.get("agentName")
        or raw.get("role_name")
        or raw.get("roleName")
        or ctx.get("agent_name")
        or ""
    ).strip()
    # Flat session context often mirrors agent_id into agent_name — prefer 岗位中文名.
    agent_name = resolve_speaker_display_name(agent_code, agent_name)
    return {
        "dept_id": dept_id,
        "group_sk": group_sk,
        "dept_name": dept_name,
        "agent_code": agent_code,
        "agent_name": agent_name or agent_code,
    }


def _looks_like_agent_code(name: str, code: str = "") -> bool:
    n = str(name or "").strip()
    c = str(code or "").strip()
    if not n:
        return True
    if c and n.casefold() == c.casefold():
        return True
    # snake/kebab codes rarely contain CJK
    if any("\u4e00" <= ch <= "\u9fff" for ch in n):
        return False
    if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{1,63}", n):
        return True
    return False


def resolve_speaker_display_name(agent_code: str, fallback: str = "") -> str:
    """Prefer proactive role_name / agent_name over raw agent_code."""
    code = str(agent_code or "").strip()
    name = str(fallback or "").strip()
    if name and not _looks_like_agent_code(name, code):
        return name
    if code:
        try:
            from evoflow.proactive.employee_prompting.identity import load_role_for_code

            role = load_role_for_code(code)
            role_name = str(getattr(role, "role_name", "") or "").strip() if role else ""
            if role_name:
                return role_name
        except Exception:
            pass
        try:
            from evoflow.config.agents_config import load_agent_config

            cfg = load_agent_config(code)
            ui = str(getattr(cfg, "agent_name", "") or "").strip() if cfg else ""
            if ui and not _looks_like_agent_code(ui, code):
                return ui
        except Exception:
            pass
    return name or code


def _attachment_kind(path: str) -> str:
    p = str(path or "").strip().lower()
    if not p:
        return "file"
    if p.startswith("data:image/"):
        return "image"
    ext = os.path.splitext(urlparse(p).path or p)[1].lower()
    if ext in _IMAGE_EXT:
        return "image"
    mime, _ = mimetypes.guess_type(p)
    if mime and mime.startswith("image/"):
        return "image"
    return "file"


def _attachment_name(path: str) -> str:
    raw = str(path or "").strip()
    if not raw:
        return "file"
    if "://" in raw:
        path_part = unquote(urlparse(raw).path or "")
        base = os.path.basename(path_part.replace("\\", "/"))
        return base or "file"
    return os.path.basename(raw.replace("\\", "/")) or "file"


def normalize_outbound_attachments(paths: list[str] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in paths or []:
        p = str(raw or "").strip()
        if not p or p in seen:
            continue
        seen.add(p)
        out.append(
            {
                "path": p,
                "name": _attachment_name(p),
                "kind": _attachment_kind(p),
            }
        )
    return out


def _message_id(dept_id: str, text: str, attachments: list[dict[str, Any]]) -> str:
    blob = "|".join(
        [
            dept_id,
            text[:120],
            *(str(a.get("path") or "") for a in attachments[:8]),
            str(int(time.time() * 1000) // 2000),  # 2s bucket → soft idempotency
        ]
    )
    digest = hashlib.sha1(blob.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"dept-send-{digest}"


def append_dept_group_outbound(
    *,
    dept_id: str,
    group_sk: str,
    text: str = "",
    title: str = "",
    paths: list[str] | None = None,
    agent_code: str = "",
    agent_name: str = "",
    dept_name: str = "",
) -> dict[str, Any]:
    """Persist one agent bubble (text + attachments) onto the dept group timeline."""
    did = str(dept_id or "").strip()
    gsk = str(group_sk or "").strip() or (f"dept:{did}:chat" if did else "")
    if not did or not gsk:
        return {"ok": False, "error": "dept_id_missing"}

    attachments = normalize_outbound_attachments(paths)
    body = str(text or "").strip()
    ttl = str(title or "").strip()
    if ttl and body and ttl not in body:
        body = f"{ttl}\n{body}"
    elif ttl and not body:
        body = ttl
    if not body and not attachments:
        return {"ok": False, "error": "empty_message"}

    if not body and attachments:
        names = "、".join(str(a.get("name") or "文件") for a in attachments[:4])
        body = f"发送了 {names}" if names else "发送了附件"

    code = str(agent_code or "").strip()
    name = resolve_speaker_display_name(code, str(agent_name or "").strip()) or code or "员工"
    mid = _message_id(did, body, attachments)
    meta: dict[str, Any] = {
        "dept_id": did,
        "dept_name": str(dept_name or "").strip() or None,
        "msg_kind": "agent" if code else "system",
        "speaker_code": code or None,
        "speaker_name": name,
        "stream_state": "final",
        "channel_send": True,
        "attachments": attachments,
    }
    content_json = {"content": body, "dept_group": meta}
    try:
        from evoflow.persistence import chat_session_service as chat_svc

        chat_svc.upsert_message_and_touch_session(
            gsk,
            role="assistant",
            message_id=mid,
            content=body,
            content_json=content_json,
            turn_state="final",
        )
    except Exception as exc:
        logger.warning("dept outbound append failed group=%s", gsk, exc_info=True)
        return {"ok": False, "error": f"append_failed:{exc}"}

    return {
        "ok": True,
        "channel": "dept_group",
        "chat_id": did,
        "dept_id": did,
        "session_key": gsk,
        "message_id": mid,
        "attachments": [a.get("path") for a in attachments],
        "attachment_meta": attachments,
        "text": body,
        "agent_code": code or None,
        "agent_name": name,
    }
