"""上下文占用自省：挂到**工具结果末尾**，不进 system（避免打穿 prompt cache）。

原实现每轮 ``before_model`` 注入 ``SystemMessage(name=context_usage_hint)`` →
占用数字一变就变成新的 system segment，前缀缓存整段作废。

现改为 ``wrap_tool_call``：占用 ≥ 阈值时把 ``<context_usage>`` 追加到本次
ToolMessage 正文后面（同批工具只挂一条）。system 前缀保持稳定。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Any

try:
    from typing import override
except ImportError:  # pragma: no cover
    from typing_extensions import override  # type: ignore

from langchain.agents import AgentState
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.runtime import Runtime
from langgraph.types import Command

logger = logging.getLogger(__name__)

_HINT_NAME = "context_usage_hint"  # 保留：白名单/测试兼容；不再作 SystemMessage.name
_HINT_FROM_PCT = 35.0
_HINT_REFRESH_PCT = 5.0
_HINT_FORCE_PCT = 85.0

_USAGE_BLOCK_RE = re.compile(r"<context_usage>[\s\S]*?</context_usage>\s*", re.IGNORECASE)


def _resolve_self_compact(runtime: Runtime | Any) -> tuple[bool, str]:
    """本岗位能不能自己调 sessions.compact（挂载闸 + scope 闸都得过）。"""
    ctx = getattr(runtime, "context", None)
    if not hasattr(ctx, "get"):
        ctx = {}
    code = (
        str(
            ctx.get("agent_id")
            or ctx.get("agent_name")
            or ctx.get("proactive_agent_code")
            or ""
        ).strip()
        or None
    )
    if not code:
        return True, ""
    try:
        from evoflow.config.agents_config import get_agent_kb_injection_config, load_agent_config
        from evoflow.tools.tool_catalog import should_mount_platform_tool

        cfg = load_agent_config(code)
        tools = list(cfg.tools) if (cfg is not None and cfg.tools is not None) else None
        kb = get_agent_kb_injection_config(code)
        if not should_mount_platform_tool(
            code,
            mount_platform_tools=bool(kb.mount_platform_tools),
            tools_whitelist=tools,
        ):
            return False, "platform_not_mounted"
        from evoflow.config.platform_scope import action_allowed, resolve_agent_platform_scope

        ok, reason = action_allowed(
            resolve_agent_platform_scope(code), "sessions.compact", "write"
        )
        if not ok:
            return False, str(reason or "scope_denied")
        return True, ""
    except Exception:  # pragma: no cover
        logger.debug("self-compact capability probe failed", exc_info=True)
        return True, ""


def _parse_pct(content: Any) -> float | None:
    text = content if isinstance(content, str) else str(content or "")
    marker = "（"
    idx = text.find(marker)
    if idx < 0:
        return None
    pct_idx = text.find("%", idx)
    if pct_idx < 0:
        return None
    seg = text[idx + len(marker) : pct_idx]
    try:
        return float(seg.strip())
    except (TypeError, ValueError):
        return None


def _build_hint_text(
    *,
    used: int,
    window: int,
    pct: float,
    msg_count: int,
    can_self_compact: bool = True,
) -> str:
    if pct >= 85:
        tier = (
            "**该压了**：已过 85%。请在本轮结束时立刻压缩——"
            "再往上会触发系统自动压缩，那时由**另一个压缩模型**代写摘要，"
            "它看不到你手上的细节，质量一定不如你自己写。"
        )
    elif pct >= 60:
        tier = (
            "**建议压**：已过 60%。若手上这一段落已收尾（结论已出、门禁已过、无未完成动作），"
            "就趁这一轮压缩，别等 90% 被自动压缩接管。"
        )
    else:
        tier = (
            "**可以压但不急**：35%~60% 属可选区间。只在「一个完整任务段刚收尾、"
            "接下来要开新话题」时压；正在做的事没做完就先别动它。"
        )
    if not can_self_compact:
        return (
            f"<context_usage>\n"
            f"当前对话上下文占用 {used}/{window} tokens（{pct:.1f}%），消息 {msg_count} 条。\n"
            f"{tier}\n"
            f"但**你这一岗没有压缩入口**（工具箱未挂 `platform`，或平台能力清单不含 write），"
            f"调不到 `sessions.compact`——别去试，试了只会拿到「未知工具」。\n"
            f"系统会在 90% 自动压缩：那时由压缩模型代写摘要，且只保留「摘要 + 最近几条」。\n"
            f"所以你当场能做的只有一件事：**把后面还要用的东西写进文件/任务产出**"
            f"（改到哪、下一步、用户定过的约束、还没答的问题），别只留在上下文里。\n"
            f"</context_usage>"
        )
    return (
        f"<context_usage>\n"
        f"当前对话上下文占用 {used}/{window} tokens（{pct:.1f}%），消息 {msg_count} 条。\n"
        f"{tier}\n"
        f"压缩就是把历史折叠成**你亲手写的摘要**，之后你只带着摘要+最近几条继续干活：\n"
        f'platform(action="sessions.compact", args_json={{"summary": "<你的结构化摘要>"}}, confirm=true)\n'
        f"摘要按这些章节写：目标 / 进展（已完成·进行中·受阻）/ 关键决策 / 已解决问题 / "
        f"待处理请求 / 相关文件 / 剩余工作 / 关键上下文。\n"
        f"写的时候专挑「下一轮我还会用到、但读不到」的东西：改过的文件路径、跑过的门禁结果、"
        f"用户明确要求的约束、还没答完的问题。别复述已经完成的细节。\n"
        f"注意：压缩会让下一轮走新上下文（缓存重算），只在**任务段收尾**时做一次，不要连续压。\n"
        f"</context_usage>"
    )


def _messages_from_request(request: ToolCallRequest) -> list:
    state = request.state if isinstance(request.state, dict) else {}
    return list(state.get("messages") or [])


def _latest_hint_pct(messages: list) -> float | None:
    for m in reversed(messages):
        content = getattr(m, "content", None)
        text = content if isinstance(content, str) else str(content or "")
        if "<context_usage>" not in text:
            continue
        return _parse_pct(text)
    return None


def _current_batch_already_hinted(messages: list) -> bool:
    for m in reversed(messages):
        content = getattr(m, "content", None)
        text = content if isinstance(content, str) else str(content or "")
        if isinstance(m, ToolMessage) and "<context_usage>" in text:
            return True
        if isinstance(m, AIMessage) and getattr(m, "tool_calls", None):
            break
    return False


def _append_hint_to_tool_message(result: ToolMessage, hint: str) -> ToolMessage:
    content = result.content
    if isinstance(content, str):
        base = _USAGE_BLOCK_RE.sub("", content).rstrip()
        new_content = f"{base}\n\n{hint}" if base else hint
    else:
        new_content = f"{content}\n\n{hint}"
    try:
        return result.model_copy(update={"content": new_content})
    except Exception:
        logger.debug("context usage hint: model_copy failed", exc_info=True)
        return result


class ContextUsageHintMiddleware(AgentMiddleware[AgentState]):
    """占用提示挂工具结果；绝不写 SystemMessage。"""

    state_schema = AgentState

    def _maybe_append(
        self, request: ToolCallRequest, result: ToolMessage | Command
    ) -> ToolMessage | Command:
        if not isinstance(result, ToolMessage):
            return result
        try:
            return self._append_if_needed(request, result)
        except Exception:  # pragma: no cover
            logger.debug("context usage hint (tool append) failed", exc_info=True)
            return result

    def _append_if_needed(self, request: ToolCallRequest, result: ToolMessage) -> ToolMessage:
        from evoflow.agents.context_compaction_core import compaction_token_snapshot
        from evoflow.agents.middlewares.context_compaction_middleware import (
            _model_name_from_runtime,
            _session_key_from_runtime,
        )
        from evoflow.utils.model_context_length import resolve_model_context_length

        runtime = getattr(request, "runtime", None)
        messages = _messages_from_request(request)
        snap_msgs = [*messages, result]

        model_name = _model_name_from_runtime(runtime) if runtime is not None else ""
        window = resolve_model_context_length(model_name)
        snap = compaction_token_snapshot(snap_msgs, context_length=window)
        used = int(snap["gate_tokens"])
        pct = float(snap["pct_of_context"])
        if pct < _HINT_FROM_PCT:
            return result

        if _current_batch_already_hinted(messages):
            return result

        prev_pct = _latest_hint_pct(messages)
        if (
            prev_pct is not None
            and abs(prev_pct - pct) < _HINT_REFRESH_PCT
            and pct < _HINT_FORCE_PCT
        ):
            return result

        can_self_compact = _resolve_self_compact(runtime)[0] if runtime is not None else True
        text = _build_hint_text(
            used=used,
            window=int(window),
            pct=pct,
            msg_count=int(snap["message_count"]),
            can_self_compact=can_self_compact,
        )
        logger.info(
            "[context-usage-hint] tool-append session=%s pct=%.1f used=%d window=%d tool=%s",
            str(_session_key_from_runtime(runtime) if runtime is not None else "")[:24],
            pct,
            used,
            int(window),
            str((request.tool_call or {}).get("name") or ""),
        )
        return _append_hint_to_tool_message(result, text)

    @override
    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command],
    ) -> ToolMessage | Command:
        result = handler(request)
        return self._maybe_append(request, result)

    @override
    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command]],
    ) -> ToolMessage | Command:
        result = await handler(request)
        return self._maybe_append(request, result)
