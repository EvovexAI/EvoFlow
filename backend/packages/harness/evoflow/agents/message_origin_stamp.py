"""Stamp message-origin fields onto run_context for turn-tail injection.

Entry points (IM / panel / automation / duty / employee) call
``stamp_message_origin``; ``MessageOriginLiveFooterMiddleware`` reads the
fields and appends a turn-tail ``<message_origin>`` HumanMessage.

Uses dedicated keys so we do not overload legacy ``source=proactive``.

Also owns short **behavior** lines per origin (facts stay in middleware;
policy here so IM system ``<im_channel>`` is not duplicated for ``im``).
"""

from __future__ import annotations

import logging
from typing import Any

EVF_MESSAGE_SOURCE_KEY = "evf_message_source"
EVF_MESSAGE_ATTACHMENTS_KEY = "evf_message_attachments"

_VALID_SOURCES = frozenset({"im", "panel", "automation", "employee", "duty"})

# Leaf of ``trigger_source`` (e.g. ``dispatch.chat_send`` → ``chat_send``)
# that means peer/collab chat, not patrol wrap_up.
_EMPLOYEE_TRIGGER_LEAVES = frozenset({"chat_send"})

# Per-origin behavior for the turn-tail (zh; matches现有「来源类型」文案).
# ``im`` is empty on purpose — system ``<im_channel>`` already owns reply policy.
_ORIGIN_BEHAVIOR_ZH: dict[str, tuple[str, ...]] = {
    "im": (),
    "panel": (
        "你在桌面面板对话：可用 Markdown、表格、::code-comment；产物可开侧栏/右栏展示。",
        "默认交付在当前会话与侧栏，不要用 channels.send_message 当主交付。",
        "附件路径已是本机可达文件，直接读取处理，勿再问「文件在哪」。",
    ),
    "automation": (
        "本轮由定时/自动化触发，没有真人盯着：少寒暄，直接产出可归档结论。",
        "失败要可观测（事项/日志）；不要等人点确认才收口（除非任务显式要求）。",
        "交付写进任务产物或约定通道，勿假设对方会立刻回一句。",
    ),
    "employee": (
        "这是同事/平台经 chat_send 派来的协作话，不是终端用户闲聊。",
        "按工作交接处理：执行或简短回执；语气偏同事协作，勿整套自我介绍。",
        "回执落在当前员工会话；需要对方会话续聊再用 employees.chat_send。",
    ),
    "duty": (
        "这是值班/巡检轮次：目标是事项推进与交班（wrap_up），不是陪聊。",
        "按职责产出 initiative/报告；超时要交班；少开侧栏炫技。",
        "勿展开成长闲聊；勿等人在面板点确认才收口。",
    ),
}

logger = logging.getLogger(__name__)


def resolve_proactive_message_origin(trigger_source: str | None) -> str:
    """Map proactive ``trigger_source`` → ``employee`` | ``duty``.

    ``dispatch.chat_send`` (employees.chat_send → wake) is peer chat.
    Scheduler / heartbeat / other dispatch sources stay ``duty``.
    """
    ts = str(trigger_source or "").strip().lower()
    if ts.startswith("dispatch."):
        leaf = ts.split(".", 1)[-1].strip()
        if leaf in _EMPLOYEE_TRIGGER_LEAVES:
            return "employee"
    return "duty"


def origin_behavior_lines(origin_type: str, *, lang: str = "zh") -> list[str]:
    """Short behavior lines for ``<message_origin>`` (empty for ``im``)."""
    src = str(origin_type or "").strip().lower()
    # EN later if turn-tail gains locale; keep zh as the shipped copy today.
    _ = lang
    return list(_ORIGIN_BEHAVIOR_ZH.get(src) or ())


def normalize_message_attachments(
    entries: Any,
    *,
    limit: int = 8,
) -> list[dict[str, str]]:
    """Normalize attachment dicts to ``{name, path, mime?}`` (max ``limit``)."""
    if not isinstance(entries, list) or not entries:
        return []
    out: list[dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        path = str(
            entry.get("path")
            or entry.get("local_path")
            or entry.get("absolute_path")
            or ""
        ).strip()
        name = str(
            entry.get("name")
            or entry.get("filename")
            or (path.rsplit("/", 1)[-1] if path else "")
            or (path.rsplit("\\", 1)[-1] if path else "")
        ).strip()
        if not path and not name:
            continue
        item: dict[str, str] = {}
        if name:
            item["name"] = name
        if path:
            item["path"] = path
        mime = str(entry.get("mime") or entry.get("mime_type") or "").strip()
        if mime:
            item["mime"] = mime
        out.append(item)
        if len(out) >= max(1, limit):
            break
    return out


def stamp_message_origin(
    run_context: dict[str, Any] | None,
    *,
    source: str,
    attachments: Any = None,
    session_key: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Write ``evf_message_source`` (+ optional attachments / session_key)."""
    ctx = run_context if isinstance(run_context, dict) else {}
    src = str(source or "").strip().lower()
    if src not in _VALID_SOURCES:
        return ctx
    if overwrite or not str(ctx.get(EVF_MESSAGE_SOURCE_KEY) or "").strip():
        ctx[EVF_MESSAGE_SOURCE_KEY] = src
    sk = str(session_key or ctx.get("session_key") or "").strip()
    if sk and not str(ctx.get("session_key") or "").strip():
        ctx["session_key"] = sk
    normalized = normalize_message_attachments(attachments)
    if normalized and (
        overwrite or not isinstance(ctx.get(EVF_MESSAGE_ATTACHMENTS_KEY), list)
    ):
        ctx[EVF_MESSAGE_ATTACHMENTS_KEY] = normalized
    if overwrite or str(ctx.get(EVF_MESSAGE_SOURCE_KEY) or "") == src:
        logger.info(
            "message_origin.stamp source=%s attachments=%d session_key=%s",
            src,
            len(normalized)
            if normalized
            else (
                len(ctx.get(EVF_MESSAGE_ATTACHMENTS_KEY) or [])
                if isinstance(ctx.get(EVF_MESSAGE_ATTACHMENTS_KEY), list)
                else 0
            ),
            str(ctx.get("session_key") or sk or "")[:80],
        )
    return ctx
