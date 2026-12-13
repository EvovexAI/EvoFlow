"""Inject ``<message_origin>`` as a turn-tail HumanMessage — never into the static system prompt.

**Why**
- Five message entry points (IM, EvoPanel chatSend, automation, employee chat_send,
  duty) stamp origin metadata into ``run_context``, but historically none of it
  reached the model — the agent could not tell Feishu vs panel vs automation, nor
  see attached files without re-reading user text.
- Origin metadata is per-turn ephemeral. Putting it in the system prompt would
  invalidate the provider prefix cache every turn — the anti-pattern
  ``MemoryLiveFooterMiddleware`` already avoids via turn-tail HumanMessages.

**How**
- Prefers dedicated stamps ``evf_message_source`` / ``evf_message_attachments``
  (see ``message_origin_stamp``); falls back to channel / legacy ``source`` /
  ``session_key`` heuristics.
- Appends ``HumanMessage(name="session_message_origin")``; ``should_inject_turn_tail``
  gates to user turns only.

【self-evolution-bot · 2026-12-11 · 第151轮】初版 middleware。
【Cursor · 2026-12-12】收口 fork-230b40dc82：专用 stamp 字段 + 五入口写入。
"""

from __future__ import annotations

import logging
from typing import Any, override

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelCallResult, ModelRequest
from langchain_core.messages import HumanMessage

from evoflow.agents.message_analysis_utils import should_inject_turn_tail
from evoflow.agents.message_origin_stamp import (
    EVF_MESSAGE_ATTACHMENTS_KEY,
    EVF_MESSAGE_SOURCE_KEY,
    normalize_message_attachments,
    origin_behavior_lines,
)

logger = logging.getLogger(__name__)

_MESSAGE_ORIGIN_MESSAGE_NAME = "session_message_origin"


def _resolve_origin_type(ctx: dict[str, Any]) -> str:
    stamped = str(ctx.get(EVF_MESSAGE_SOURCE_KEY) or "").strip().lower()
    if stamped in {"im", "panel", "automation", "employee", "duty"}:
        return stamped

    channel = str(ctx.get("channel") or "").strip().lower()
    if channel and channel not in {"voice"}:
        return "im"
    if channel == "voice":
        return "panel"

    source = str(ctx.get("source") or "").strip().lower()
    if source == "automation":
        return "automation"
    if source in {"duty"}:
        return "duty"
    if source in {"employee", "xiaomi", "role", "chat_send", "wake", "dispatch"}:
        return "employee"
    if source in {"panel"}:
        return "panel"
    # Legacy proactive engine / interactive panel both used source=proactive.
    if source == "proactive":
        if ctx.get("proactive_process") is True or ctx.get("triggered_by") == "proactive_engine":
            return "duty"
        return "panel"

    session_key = str(ctx.get("session_key") or "").strip()
    if session_key.startswith("proactive:") and ctx.get("proactive_process") is True:
        return "duty"
    if session_key:
        return "panel"
    return ""


def _build_message_origin_block(ctx: dict[str, Any]) -> str:
    """Render ``<message_origin>`` from run_context origin fields."""
    origin_type = _resolve_origin_type(ctx)
    if not origin_type:
        return ""

    channel = str(ctx.get("channel") or "").strip().lower()
    chat_id = str(ctx.get("channel_chat_id") or "").strip()
    user_id = str(ctx.get("channel_user_id") or "").strip()
    topic_id = str(ctx.get("topic_id") or "").strip()
    account_id = str(ctx.get("account_id") or "").strip()
    session_key = str(ctx.get("session_key") or "").strip()

    lines: list[str] = [f"来源类型: {origin_type}"]

    if channel:
        lines.append(f"渠道: {channel}")
    if chat_id:
        lines.append(f"chat_id: {chat_id}")
    if user_id:
        lines.append(f"user_id: {user_id}")
    if topic_id:
        lines.append(f"topic_id: {topic_id}")
    if account_id:
        lines.append(f"account_id: {account_id}")
    if session_key and origin_type in {"panel", "employee", "duty", "automation"}:
        lines.append(f"session_key: {session_key}")

    attachments = ctx.get(EVF_MESSAGE_ATTACHMENTS_KEY)
    if not isinstance(attachments, list) or not attachments:
        # Fallback: some paths only put files on the human message kwargs.
        attachments = normalize_message_attachments(ctx.get("context_files"))
    else:
        attachments = normalize_message_attachments(attachments)

    if attachments:
        lines.append("附件:")
        for att in attachments:
            name = att.get("name") or ""
            path = att.get("path") or ""
            mime = att.get("mime") or ""
            parts = [p for p in (name, path, f"mime={mime}" if mime else "") if p]
            if parts:
                lines.append(f"  - {' · '.join(parts)}")

    behavior = origin_behavior_lines(origin_type)
    if behavior:
        lines.append("行为:")
        for tip in behavior:
            lines.append(f"  - {tip}")

    return "<message_origin>\n" + "\n".join(lines) + "\n</message_origin>"


class MessageOriginLiveFooterMiddleware(AgentMiddleware[AgentState]):
    """Inject ``<message_origin>`` as a turn-tail HumanMessage (per-turn ephemeral)."""

    state_schema = AgentState

    def _patch_request(self, request: ModelRequest) -> ModelRequest:
        from evoflow.agents.middlewares.dynamic_system_prompt_middleware import (
            _merged_runtime_context,
        )

        ctx = _merged_runtime_context(request)
        block = _build_message_origin_block(ctx if isinstance(ctx, dict) else {})
        if not block:
            return request

        messages = list(getattr(request, "messages", None) or [])
        if not messages or not should_inject_turn_tail(messages):
            return request

        messages = [
            m
            for m in messages
            if not (
                isinstance(m, HumanMessage)
                and str(getattr(m, "name", "") or "") == _MESSAGE_ORIGIN_MESSAGE_NAME
            )
        ]

        tail = HumanMessage(content=block, name=_MESSAGE_ORIGIN_MESSAGE_NAME)
        # 验收：grep gateway 日志 `message_origin.inject`；turn-tail 不进 checkpoint / chat_messages。
        try:
            origin_line = next(
                (ln for ln in block.splitlines() if ln.startswith("来源类型:")),
                "",
            )
            att_n = block.count("\n  - ")
            logger.info(
                "message_origin.inject %s attachments=%d session_key=%s",
                origin_line or "来源类型:?",
                att_n,
                str(ctx.get("session_key") or "")[:80],
            )
        except Exception:
            logger.debug("message_origin.inject log failed", exc_info=True)
        return request.override(messages=[*messages, tail])

    @override
    def wrap_model_call(self, request: ModelRequest, handler) -> ModelCallResult:
        return handler(self._patch_request(request))

    @override
    async def awrap_model_call(self, request: ModelRequest, handler) -> ModelCallResult:
        return await handler(self._patch_request(request))
