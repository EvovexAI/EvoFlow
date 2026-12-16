"""V4 会话历史 hydration：首次订阅时把持久 transcript 建成 ZCode v4 行。

动机：v4 投影此前只有 live 镜像（agui_mirror）的数据——打开历史会话时面板为空。
订阅面的正确做法（对齐 ZCode「冷恢复走同一投影」）：hub 首次为某 thread 建
session 时，把旧链路的 transcript（``evoflow_chat_messages``，与
``GET /api/chat/sessions/by-thread/{thread_id}/messages`` 同源）映射成 v4 行
写入权威日志，之后的 live 镜像在其上继续 append。

载荷形状（LangGraph message payload，display dict 的 ``content_json``）：
- user: ``{"content": str | [{"text": …} | {"type":"text","text":…}]}``
- assistant: ``{"content": …, "reasoning": str, "tool_calls": [{id,name,args}]}``
  —— 工具参数就在 tool_calls 里，随行 hydrate（inputText = args JSON）；
- tool: ``{"content": str, "result": "success"|"error", "data": …}``
  （display 仓已瘦身，全文在 tool-result store，ToolCallList 展开时自取）。

映射规则（v1）：
- 按 ``run_id`` 分组 = turn（缺 run_id 的消息归入前一连续段）；每组先落
  turnHeader（历史轮一律 completedSuccess；**当前 run 若 DB 仍在跑且新鲜
  （``_probe_running_run``）→ 最后一轮保持 running，并写 running control
  override——刷新/重连后 isRunning/停止键/轮尾 loading 恢复**）；
- assistant.tool_calls 先建 toolCall 行（running），随后同 turn 的 tool 行按
  tool_call_id 回填 status/output；
- tool 结果：与 live ``agui_mirror`` 对齐，从正文尾部
  ``{evoflow-cua-display:...}``（或 payload.cua_display）重建
  ``output.display``（kind:"cua" + media），否则冷恢复后截图轮尾为空；
- assistant.reasoning → reasoning 行；content 文本 → assistantText 行。

幂等：仅当 session 全新（rows 空）才 hydrate；live 镜像先到则跳过。
网关重启后 stream 404 remint：须在重发前 ``rehydrate_after_thread_remint``，
否则 note_user_input 先种 1–2 行会使 subscribe hydrate 跳过，历史整页消失。
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any

from evoflow.models.think_tags import merge_reasoning, strip_inline_think_tags

logger = logging.getLogger(__name__)

_HYDRATION_MAX_MESSAGES = 2000

# 运行态恢复探测（生命周期四件套第 1 件 / Phase B）：DB run_status=running 且
# updated_at 在此窗口内才信。超窗疑似 zombie，交 run_status_reconcile / zombie
# sweeper 收尾——hydrate 保持纯读，绝不 cancel。
_RUNNING_PROBE_MAX_AGE_MS = max(
    30_000,
    int(os.getenv("EVOFLOW_V4_HYDRATE_RUNNING_MAX_AGE_S", "120") or "120") * 1000,
)

# 与 chat_message_repositories._HIDDEN_CONTEXT_USER_NAMES 对齐（避免 raw 回落路径漏滤）。
_HIDDEN_CONTEXT_USER_TOOL_NAMES = frozenset(
    {
        "goal",
        "goal_controller",
        "hosted_autofollow",
        "task_autofollow",
        "tool_approval_resume",
        "tool_approval_command",
        "proactive_duty_brief",
        "xiaomi_ui_context",
        # 持久化给模型回灌，但不得进可见 userInput（刷新后曾把整段摘要当用户气泡）
        "conversation_summary",
        "tool_history",
    }
)

# 写类工具名（与 agui_mirror._WRITE_TOOL_NAMES 一致；历史行补 file_diff display 用）。
_WRITE_TOOL_NAMES = {
    "write", "write_file", "write_to_file", "edit", "edit_file",
    "replace", "str_replace", "replace_in_file", "multi_edit", "apply_patch",
}


def _is_hidden_context_user_tool_name(tool_name: str | None) -> bool:
    return str(tool_name or "").strip() in _HIDDEN_CONTEXT_USER_TOOL_NAMES


def _is_hidden_duty_brief_text(text: str) -> bool:
    """Live mirror 曾把值班 full brief 记成 userInput；正文嗅探兜底（无 tool_name 时）。"""
    head = str(text or "").lstrip()[:240]
    if not head:
        return False
    if head.startswith("# 值班") or head.startswith("# 值班 ·"):
        return True
    if "## 本轮行动" in head and ("对照职责" in head or "不要空建单" in head):
        return True
    if "<proactive_duty_brief" in head:
        return True
    return False


def _is_hidden_task_notification_text(text: str) -> bool:
    """``<task-notification>`` 是模型唤醒载体，冷恢复不得落成可见 userInput。"""
    head = str(text or "").lstrip()
    if not head:
        return False
    return head.startswith("<task-notification>") or head.startswith(
        "<subagent-notification>"
    )


def _is_hidden_context_compaction_text(text: str) -> bool:
    """上下文压缩摘要 / tool history：给模型看，对齐旧面板 isContextCompactionContent。"""
    head = str(text or "").lstrip()
    if not head:
        return False
    lower = head.lower()
    if lower.startswith("[context compaction"):
        return True
    if lower.startswith("here is a summary of the conversation to date"):
        return True
    if lower.startswith("here's a summary of the conversation to date"):
        return True
    return head.startswith(
        (
            "[上下文摘要",
            "[深度压缩摘要",
            "[tool:history]",
            "[tool:summary]",
        )
    )


def _is_hidden_task_notification_message_id(message_id: str | None) -> bool:
    mid = str(message_id or "").strip()
    if not mid:
        return False
    return mid.startswith("bash-task-notification:") or mid.startswith(
        "subagent-task-notification:"
    )


def _transcript_msg_is_visible_user(msg: dict[str, Any]) -> bool:
    """与落 userInput 行同一套过滤：无可见用户气泡的 run 段应并进上一轮。"""
    if str(msg.get("role") or "") != "user":
        return False
    content = msg.get("content_json")
    if isinstance(content, str):
        try:
            payload = json.loads(content)
        except Exception:
            payload = None
    else:
        payload = content
    text = _text_from_message_content(payload)
    attachments = _attachments_from_user_payload(payload)
    if not text and not attachments:
        return False
    from app.gateway.v4.agui_mirror import _is_hidden_tool_approval_user_text

    if text and _is_hidden_tool_approval_user_text(text) and not attachments:
        return False
    tool_name = str(msg.get("tool_name") or msg.get("toolName") or "").strip()
    if tool_name and _is_hidden_context_user_tool_name(tool_name):
        return False
    if text and _is_hidden_duty_brief_text(text) and not attachments:
        return False
    msg_id = str(msg.get("id") or msg.get("message_id") or "")
    if not attachments and (
        (text and _is_hidden_task_notification_text(text))
        or _is_hidden_task_notification_message_id(msg_id)
    ):
        return False
    if text and _is_hidden_context_compaction_text(text) and not attachments:
        return False
    return True


def _merge_continuation_turns(turns: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """无可见 user 的 run 段并进上一轮，避免 catchup 按 run_id 把 AI 回复劈成两截。

    对齐 agui_mirror：FINISHED 后再开无 note 的 RUN 续挂同一 product turn。
    """
    if len(turns) <= 1:
        return turns
    merged: list[dict[str, Any]] = []
    for turn in turns:
        msgs = list(turn.get("messages") or [])
        has_user = any(_transcript_msg_is_visible_user(m) for m in msgs if isinstance(m, dict))
        if merged and not has_user:
            merged[-1]["messages"].extend(msgs)
            continue
        merged.append({"run_id": turn.get("run_id"), "messages": msgs})
    return merged


def _text_from_message_content(content: Any) -> str:
    """message content 的文本提取：字符串 / 块数组（有无 type 均收）/ 嵌套 payload。"""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            text = block.get("text")
            if isinstance(text, str) and text and btype in (None, "text"):
                parts.append(text)
        return "\n".join(p for p in parts if p)
    if isinstance(content, dict):
        if isinstance(content.get("content"), (str, list)):
            return _text_from_message_content(content.get("content"))
        text = content.get("text")
        return str(text) if isinstance(text, str) else ""
    return ""


def _attachments_from_user_payload(payload: Any) -> list[dict[str, Any]]:
    """Project transcript ``contextFiles`` / ``image_url`` blocks → V4 AttachmentRef.

    Channel IM inbound stores durable local paths in ``contextFiles`` (same shape
    as desktop ``chatSend``). Desktop may also embed ``image_url`` content blocks.
    """
    import mimetypes
    from pathlib import Path

    if not isinstance(payload, dict):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def _push(*, ref: str, file_name: str = "", mime: str = "", size: int = 0) -> None:
        path = str(ref or "").strip()
        if not path or path in seen:
            return
        seen.add(path)
        name = str(file_name or "").strip() or Path(path).name or "attachment"
        mt = str(mime or "").strip()
        if not mt:
            guessed, _ = mimetypes.guess_type(name)
            mt = (guessed or "").split(";", 1)[0].strip() or "application/octet-stream"
        bytes_n = int(size) if isinstance(size, (int, float)) and size > 0 else 0
        if bytes_n <= 0:
            try:
                bytes_n = max(0, int(Path(path).stat().st_size))
            except (OSError, ValueError):
                # Windows raises ValueError ("path too long") for overlong paths;
                # treat like a missing file so hydration can still complete.
                bytes_n = 0
        out.append({"ref": path, "fileName": name, "mime": mt, "bytes": bytes_n})

    for entry in payload.get("contextFiles") or payload.get("context_files") or []:
        if isinstance(entry, str) and entry.strip():
            _push(ref=entry.strip())
            continue
        if not isinstance(entry, dict):
            continue
        _push(
            ref=str(entry.get("path") or entry.get("ref") or "").strip(),
            file_name=str(entry.get("name") or entry.get("fileName") or entry.get("filename") or ""),
            mime=str(entry.get("mime") or ""),
            size=int(entry["size"]) if isinstance(entry.get("size"), (int, float)) else 0,
        )

    body = payload.get("content")
    blocks = body if isinstance(body, list) else []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if str(block.get("type") or "").strip() != "image_url":
            continue
        image = block.get("image_url")
        url = ""
        if isinstance(image, dict):
            url = str(image.get("url") or "").strip()
        elif isinstance(image, str):
            url = image.strip()
        # data: URL（桌面 chatSend 的图片编码）：前端 readAttachment 对 data: ref
        # 直接当 URL 用，因此不再跳过。对齐 ZCode：小图保持行内（即时渲染），
        # 大图落盘 v4-image-cache、ref 换本地路径（前端走 convertFileSrc/serve-file），
        # 行与快照帧不再背大媒体字节。2.8MB 封顶保留作落盘失败时的兜底。
        if url and url.lower().startswith("data:"):
            if len(url) <= 2_800_000:
                header, _, _ = url.partition(",")
                mime = header[5:].split(";", 1)[0].strip().lower()
                if not mime.startswith("image/"):
                    mime = "image/png"
                ref = url
                try:
                    from app.gateway.v4.image_cache import materialize_image_data_url

                    ref = materialize_image_data_url(url) or url
                except Exception:
                    ref = url
                _push(ref=ref, file_name="image", mime=mime)
            continue
        if url:
            _push(ref=url, mime="image/jpeg")

    return out[:16]


def _tool_status_from_payload(payload: Any) -> str:
    if isinstance(payload, dict):
        result = str(payload.get("result") or payload.get("status") or "success").strip().lower()
        if result in {"error", "failed", "failure"}:
            return "error"
    return "success"


def _tool_output_text_from_payload(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    if isinstance(payload.get("content"), str):
        return payload["content"]
    data = payload.get("data")
    if isinstance(data, str):
        return data
    if data is not None:
        try:
            return json.dumps(data, ensure_ascii=False)[:4000]
        except Exception:
            return ""
    return ""


def _build_hydrated_tool_output(
    *,
    tool_name: str,
    out_text: str,
    status: str,
    payload: dict[str, Any] | None = None,
    msg: dict[str, Any] | None = None,
    input_text: str = "",
    thread_id: str = "",
) -> dict[str, Any]:
    """Build ``output = {text, display?}`` for a hydrated tool row（出口处截断预览）。

    Live 路径由 ``agui_mirror`` 把 CUA 标记剥成 ``output.display``；冷恢复必须
    用同一逻辑，否则刷新后轮尾截图/应用徽标消失（正文仍在，面板无图）。

    行内 ``output.text`` 只留预览（与 live agui_mirror._TOOL_OUTPUT_ROW_PREVIEW_MAX
    同阈值）：transcript 里的巨型工具结果（视频生成 base64 等，实测单条 10MB）不进
    投影行——快照字节预算收缩与 renderer OOM 的根因；全文走 /tool-results 按需拉取。
    截断只作用在最终 text：display 构建（platform 出码 / CUA / 截图 JSON 解析）
    全程使用全文。
    """
    output = _build_hydrated_tool_output_full(
        tool_name=tool_name,
        out_text=out_text,
        status=status,
        payload=payload,
        msg=msg,
        input_text=input_text,
        thread_id=thread_id,
    )
    row_text = output.get("text")
    if isinstance(row_text, str) and len(row_text) > _TOOL_OUTPUT_ROW_PREVIEW_MAX_LOCAL:
        output["text"] = (
            row_text[:_TOOL_OUTPUT_ROW_PREVIEW_MAX_LOCAL]
            + "\n…（已截断，完整内容点开工具卡查看）"
        )
    return output


# 与 live agui_mirror._TOOL_OUTPUT_ROW_PREVIEW_MAX 同阈值；本地常量避免循环 import。
_TOOL_OUTPUT_ROW_PREVIEW_MAX_LOCAL = 12_000


def _build_hydrated_tool_output_full(
    *,
    tool_name: str,
    out_text: str,
    status: str,
    payload: dict[str, Any] | None = None,
    msg: dict[str, Any] | None = None,
    input_text: str = "",
    thread_id: str = "",
) -> dict[str, Any]:
    """同 {@link _build_hydrated_tool_output}，但 output.text 不截断（内部实现）。"""
    from app.gateway.v4.agui_mirror import (
        _cua_display_block,
        _extract_diff_texts_from_args_dict,
        _media_image_cua_display,
        _platform_ui_display_block,
        _split_evoflow_cua_display,
        build_file_diff_display,
    )

    text = out_text or ""
    name_l = str(tool_name or "").strip().lower()
    output: dict[str, Any] = {"text": text}

    # platform 绑渠道：冷恢复也要出码（与 live agui_mirror 同形）。
    if name_l == "platform":
        wire_ui: dict[str, Any] | None = None
        for bag in (msg, payload):
            if not isinstance(bag, dict):
                continue
            raw_ui = bag.get("platform_ui")
            if isinstance(raw_ui, dict):
                wire_ui = raw_ui
                break
        platform_block = _platform_ui_display_block(wire_ui, text)
        if platform_block is not None:
            output["display"] = platform_block
            return output

    cua_display: dict[str, Any] | None = None
    for bag in (msg, payload):
        if not isinstance(bag, dict):
            continue
        raw = bag.get("cua_display")
        if isinstance(raw, dict):
            cua_display = raw
            break
    if cua_display is None:
        # node_repl / 任意仍带标记的历史正文（瘦身预览若保留尾部也能命中）。
        text, cua_display = _split_evoflow_cua_display(text)
        output["text"] = text

    if cua_display is not None:
        block = _cua_display_block(cua_display, text)
        if block is not None:
            output["display"] = block
            return output

    if status == "error":
        return output

    # 浏览器截图 JSON（image_url → browser-snapshots API）。
    if name_l in {
        "browser",
        "browser_navigate",
        "browser_click",
        "browser_type",
        "browser_screenshot",
        "browser_scroll",
        "browser_snapshot",
    }:
        try:
            blob = json.loads(text) if text.strip().startswith("{") else None
        except ValueError:
            blob = None
        if isinstance(blob, dict) and blob.get("type") == "browser_screenshot":
            image_url = str(blob.get("image_url") or "").strip()
            if image_url:
                output["display"] = {
                    "kind": "cua",
                    "schemaVersion": 1,
                    "toolName": tool_name,
                    "status": "success",
                    "media": [{"mimeType": "image/png", "artifactUri": image_url}],
                }
                return output

    if name_l in {"media_image_generate", "media_task_wait"}:
        media_block = _media_image_cua_display(thread_id, text, tool_name)
        if media_block is not None:
            output["display"] = media_block
            return output

    if name_l in _WRITE_TOOL_NAMES:
        try:
            args = json.loads(input_text or "{}")
        except ValueError:
            args = None
        if isinstance(args, dict):
            extracted = _extract_diff_texts_from_args_dict(args)
            if extracted is not None:
                diff = build_file_diff_display(*extracted)
                if diff is not None:
                    output["display"] = diff

    return output


def _load_raw_messages_by_thread(thread_id: str) -> list[dict[str, Any]]:
    """直接读 transcript 原始行（display 仓为空时的回退），输出与 display dict 同键形状。

    ``get_db()`` 返回自带锁的包装连接，调用方无需额外加锁。
    """
    from evoflow.persistence.db import get_db

    con = get_db()
    cursor = con.execute(
        """
        SELECT id, role, message_id, content_json, tool_call_id, tool_name,
               run_id, thread_id, created_at,
               input_tokens, output_tokens, total_tokens,
               cache_read_tokens, cache_creation_tokens, cache_miss_tokens
        FROM evoflow_chat_messages
        WHERE thread_id = ?
        ORDER BY seq ASC
        LIMIT ?
        """,
        (thread_id, _HYDRATION_MAX_MESSAGES),
    )
    rows: list[dict[str, Any]] = []
    for row in cursor.fetchall():
        item = dict(row)
        if not item.get("id") and item.get("message_id"):
            item["id"] = item["message_id"]
        rows.append(item)
    return rows


def _coerce_messages_run_ids(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure assistant/tool share the preceding user run_id (IM channel vs LG hop ids)."""
    try:
        from evoflow.persistence.transcript_run_id import enrich_run_ids_in_order

        return enrich_run_ids_in_order(list(messages or []))
    except Exception:
        logger.debug("[v4.hydration] enrich_run_ids skipped", exc_info=True)
        return list(messages or [])


# evoflow_chat_messages 六个 token 列（harness transcript 每条 assistant 行带
# 自己那次模型调用的 per-call usage；normalize_usage_counts 已归一化各家缓存字段）。
_USAGE_SUM_KEYS = (
    "input_tokens",
    "output_tokens",
    "total_tokens",
    "cache_read_tokens",
    "cache_creation_tokens",
    "cache_miss_tokens",
)


def _turn_usage_from_messages(messages: list[dict[str, Any]]) -> dict[str, int] | None:
    """该轮 assistant 消息的 token 六字段求和 → assistantTextRow.usage（camelCase）。

    per-call 求和即轮累计，与 live mirror 消费的 CUSTOM(name="usage")（同样是各次
    模型调用累计，sse_ui_normalize._cumulative_usage_triplet）同口径；Anthropic 风格
    per-call input 已含 cache_read/write，直接累加不重不漏。全 0 / 无值返回 None
    （老会话没有 usage 列值 → 该轮不显示）。
    """
    sums = {key: 0 for key in _USAGE_SUM_KEYS}
    for msg in messages:
        if str(msg.get("role") or "") != "assistant":
            continue
        for key in _USAGE_SUM_KEYS:
            value = msg.get(key)
            if isinstance(value, (int, float)) and value > 0:
                sums[key] += int(value)
    if sums["input_tokens"] <= 0 and sums["output_tokens"] <= 0 and sums["total_tokens"] <= 0:
        return None
    usage: dict[str, int] = {
        "inputTokens": sums["input_tokens"],
        "outputTokens": sums["output_tokens"],
        "totalTokens": sums["total_tokens"],
    }
    if sums["cache_read_tokens"] > 0:
        usage["cacheReadTokens"] = sums["cache_read_tokens"]
    if sums["cache_creation_tokens"] > 0:
        usage["cacheWriteTokens"] = sums["cache_creation_tokens"]
    return usage


def _load_messages(thread_id: str) -> list[dict[str, Any]]:
    """display 仓优先；为空时按 thread 直读 transcript 原始行。

    协作节点 executor thread（``{lead}__sub__{sid}`` / ``SubThread_*``）必须只按
    ``thread_id`` 取行。``find_session_key_by_thread_id`` 在无专用会话时会回退到
    **lead 主会话**；若再 ``list_messages_for_display_all``，会把主对话整段 hydrate
    进节点面板（侧栏点节点「串台」）。
    """
    from evoflow.collab.thread_ids import is_collab_executor_thread
    from evoflow.persistence import chat_message_repositories as msg_repo
    from evoflow.persistence import session_repositories as sess_repo

    tid = str(thread_id or "").strip()
    loaded: list[dict[str, Any]] = []
    if is_collab_executor_thread(tid):
        scoped = list(
            msg_repo.list_messages_for_thread_id(tid, limit=_HYDRATION_MAX_MESSAGES) or []
        )
        if scoped:
            loaded = scoped
        else:
            archived = list(
                msg_repo.conversation_archive_from_thread_id(tid, limit=_HYDRATION_MAX_MESSAGES)
                or []
            )
            loaded = archived or _load_raw_messages_by_thread(tid)
        return _coerce_messages_run_ids(loaded)

    sk = str(sess_repo.find_session_key_by_thread_id(tid) or "").strip()
    if sk and not sess_repo.is_session_deleted(sk):
        page = msg_repo.list_messages_for_display_all(sk, max_rows=_HYDRATION_MAX_MESSAGES)
        messages = list(page.get("messages") or [])
        if messages:
            return _coerce_messages_run_ids(messages)
    archived = list(
        msg_repo.conversation_archive_from_thread_id(tid, limit=_HYDRATION_MAX_MESSAGES) or []
    )
    if archived:
        return _coerce_messages_run_ids(archived)
    return _coerce_messages_run_ids(_load_raw_messages_by_thread(tid))


def transcript_fingerprint(messages: list[Any] | None) -> str:
    """Stable-ish fingerprint for observer catchup (count + tail id + tail content len)."""
    msgs = list(messages or [])
    if not msgs:
        return "0:"
    last = msgs[-1] if isinstance(msgs[-1], dict) else {}
    mid = str(last.get("message_id") or last.get("id") or "").strip()
    payload = last.get("content_json")
    if isinstance(payload, dict):
        content_len = len(str(payload.get("content") or ""))
    elif isinstance(payload, str):
        content_len = len(payload)
    else:
        content_len = len(str(last.get("content") or ""))
    return f"{len(msgs)}:{mid}:{content_len}"


def transcript_fingerprint_for_thread(thread_id: str) -> str:
    tid = str(thread_id or "").strip()
    if not tid:
        return "0:"
    return transcript_fingerprint(_load_messages(tid))


def force_rehydrate_session_from_transcript(
    hub: Any,
    thread_id: str,
    *,
    fingerprint: str | None = None,
    reset_mirror: bool = True,
) -> int:
    """清空现有投影后从 transcript 重建。飞书旁观 resync 不够时用（hydrate 遇非空会跳过）。

    ``reset_mirror=False``：catchup 路径勿清 IM live mirror（否则 run_started 被清，
    下一 tick 又 wipe，与 channel mirror 对打 → 189↔350 recovery 闪烁）。
    """
    tid = str(thread_id or "").strip()
    if not tid or tid.startswith("v4-"):
        return 0
    if reset_mirror:
        try:
            from app.gateway.v4.agui_mirror import mirror_reset_thread

            mirror_reset_thread(tid)
        except Exception:
            logger.debug("[v4.hydration] mirror_reset_thread skipped thread=%s", tid, exc_info=True)
    try:
        hub.clear_projection_for_rehydrate(tid)
    except Exception:
        logger.exception("[v4.hydration] clear_projection failed thread=%s", tid)
        return 0
    loaded = hydrate_session_from_transcript(hub, tid)
    sess = hub.get_session(tid)
    if sess is not None:
        fp = fingerprint if fingerprint is not None else transcript_fingerprint_for_thread(tid)
        sess.catchup_fp = fp
    return loaded


def rehydrate_after_thread_remint(thread_id: str) -> int:
    """force_recreate / stream-404 remint 后：把已 remap 的 transcript 灌进新 thread 投影。

    竞态：重发 stream 的 ``note_user_input`` 会先在新 session 上种 1–2 行；
    随后 FE subscribe 走普通 hydrate，见 ``sess.rows`` 非空直接 return 0，
    用户只看见本轮输入/回复，像「开启了新线程」。必须在重发前 force-rehydrate。
    """
    tid = str(thread_id or "").strip()
    if not tid or tid.startswith("v4-"):
        return 0
    try:
        from app.gateway.v4.conversation import HUB

        loaded = force_rehydrate_session_from_transcript(HUB, tid)
        logger.info(
            "[v4.hydration] remint rehydrate thread=%s rows=%s",
            tid,
            loaded,
        )
        return int(loaded or 0)
    except Exception:
        logger.exception("[v4.hydration] remint rehydrate failed thread=%s", tid)
        return 0


def read_run_status_row(thread_id: str) -> dict[str, Any] | None:
    """读原始 run_status 行（**不做**新鲜窗判定）。

    ``_probe_running_run`` 用于「恢复 running」——超窗宁可当作已完成；
    终态收口（catchup / reconcile）需要相反方向的证据：只要 DB 明确给出
    终态（done/success/fail/cancelled/…）就允许把陈旧 running control
    settle 掉。running 且超窗在这条路径上**不**当终态（疑似 zombie，
    交 zombie sweeper），返回原值让调用方保守处理。
    """
    tid = str(thread_id or "").strip()
    if not tid:
        return None
    try:
        from evoflow.persistence.db import run_db_read

        def _query(conn: Any) -> Any:
            return conn.execute(
                """
                SELECT run_status, updated_at, current_run_id
                FROM evoflow_chat_sessions
                WHERE is_deleted = 0 AND thread_id = ?
                ORDER BY updated_at DESC
                LIMIT 1
                """,
                (tid,),
            ).fetchone()

        row = run_db_read(_query)
    except Exception:
        logger.debug("[v4.hydration] run status read failed thread=%s", tid, exc_info=True)
        return None
    if not row:
        return None
    updated_ms = 0
    raw_updated = str(row[1] or "").strip()
    if raw_updated:
        try:
            from evoflow.persistence.timestamps import iso_z_to_ms

            updated_ms = int(iso_z_to_ms(raw_updated) or 0)
        except Exception:
            updated_ms = 0
    return {
        "status": str(row[0] or "").strip().lower(),
        "updated_at_ms": updated_ms,
        "run_id": str(row[2] or "").strip(),
    }


def _probe_running_run(thread_id: str) -> dict[str, Any] | None:
    """DB run_status 探测：running/pending 且 updated_at 新鲜 → 返回运行态摘要。

    只读（read pool，hydrate 已在 to_thread 里），不做 cancel——zombie 交
    run_status_reconcile / zombie sweeper。status 非活跃或超窗返回 None。
    """
    tid = str(thread_id or "").strip()
    if not tid:
        return None
    row = read_run_status_row(tid)
    if not row:
        return None
    status = str(row.get("status") or "").strip().lower()
    if status not in {"running", "pending"}:
        return None
    updated_ms = int(row.get("updated_at_ms") or 0)
    now_ms = int(time.time() * 1000)
    if updated_ms <= 0 or now_ms - updated_ms > _RUNNING_PROBE_MAX_AGE_MS:
        # running 但不新鲜：疑似 zombie，hydrate 维持「已完成」现状。
        logger.debug(
            "[v4.hydration] running probe stale thread=%s status=%s age_ms=%s",
            tid,
            status,
            now_ms - updated_ms if updated_ms else -1,
        )
        return None
    return {
        "run_id": str(row.get("run_id") or "").strip(),
        "status": status,
        "updated_at_ms": updated_ms,
    }


def hydrate_session_from_transcript(hub: Any, thread_id: str) -> int:
    """把 thread 的持久 transcript hydrate 成 v4 行。返回写入的行数（0=跳过/无历史）。

    调用时机：hub ``subscribe`` 建会话后、构建首帧快照前；仅全新 session 生效。
    失败只记日志返回 0——hydration 缺席只影响历史显示，绝不阻断订阅。
    """
    tid = str(thread_id or "").strip()
    if not tid or tid.startswith("v4-"):
        return 0
    # 全新会话可能尚未在 hub 建 session（独立调用/subscribe 前置）；get_or_create。
    sess = hub._get_or_create_session(tid)  # noqa: SLF001 — 同包协作单例
    # Only skip when the session already carries *content*. A session that was
    # created by a bare subscribe (rows=0, seq=0) but whose transcript landed
    # afterwards must still be hydratable — otherwise the panel stays empty
    # forever. This is the common collab-subtask ordering: the right-stage pane
    # opens while the step is still running, subscribes an empty session, and
    # the worker's messages are persisted seconds later.
    if sess.rows:
        return 0
    try:
        from evoflow.persistence import session_repositories as sess_repo

        sk = str(sess_repo.find_session_key_by_thread_id(tid) or "").strip()
        if sk and sess_repo.is_session_deleted(sk):
            return 0
        messages = _load_messages(tid)
    except Exception:
        logger.exception("[v4.hydration] transcript load failed thread=%s", tid)
        return 0
    if not messages:
        return 0

    now_ms = int(time.time() * 1000)

    def next_row_id() -> int:
        s = hub.get_session(tid)
        if s is None:
            s = hub._get_or_create_session(tid)  # noqa: SLF001 — 同包协作单例
        rid = int(s.next_row_id)
        s.next_row_id += 1
        return rid

    def parse_content(msg: dict[str, Any]) -> Any:
        content = msg.get("content_json")
        if isinstance(content, str):
            try:
                return json.loads(content)
            except Exception:
                return None
        return content

    # 1) 分组成轮：连续段按 run_id；缺 run_id 的消息归入前一段。
    #    随后把「无可见 user」的续跑段并进上一轮——否则 catchup remint 会把
    #    live mirror 已续挂的一轮重新劈成 turnHeader(goalContinuation) 假新轮。
    turns: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for msg in messages:
        run = str(msg.get("run_id") or "").strip()
        if current is None or (run and run != current["run_id"]):
            current = {"run_id": run or f"turn-seq-{len(turns) + 1}", "messages": []}
            turns.append(current)
        current["messages"].append(msg)
    turns = _merge_continuation_turns(turns)

    def _msg_timestamp_ms(msg: dict[str, Any]) -> int | None:
        """消息时间戳（ms）：display 路径 turn_started_at；raw 路径 created_at（ISO）。"""
        for key in ("turn_started_at", "created_at"):
            value = msg.get(key)
            if value is None:
                continue
            if isinstance(value, (int, float)) and value > 0:
                return int(value)
            if isinstance(value, str) and value.strip():
                try:
                    return int(value)
                except ValueError:
                    try:
                        from evoflow.persistence.timestamps import iso_z_to_ms

                        ms = iso_z_to_ms(value.strip())
                        return int(ms) if ms else None
                    except Exception:
                        return None
        return None

    # 2) 逐轮构建行（先本地成行、tool 结果回填 tool 行 + file_diff，再一次性 seed）。
    #    禁止逐行 author_append_row：会对全局 _write_lock + delta_log 打 N 次，
    #    与 live AG-UI 抢锁把 Gateway 事件循环拖死（多会话卡机）。
    #    turnHeader 最后写入（携带真实起止 + fileChanges 聚合），rowId 先分配保排序。
    #
    #    createdAt 必须吃消息真实时间并跨轮单调——旧逻辑整轮盖 now_ms，而
    #    turnHeader.createdAt=turn_start，软窗里会出现
    #    assistantText@now → 下一轮 turnHeader@更早，前端 display_order_anomaly。
    seeded_rows: list[dict[str, Any]] = []
    seed_clock_ms = 0
    for turn in turns:
        turn_id = str(turn["run_id"])
        msg_times = [t for t in (_msg_timestamp_ms(m) for m in turn["messages"]) if t]
        turn_start = min(msg_times) if msg_times else now_ms
        turn_end = max(msg_times) if msg_times else now_ms
        for msg in turn["messages"]:
            started = _msg_timestamp_ms(msg)
            dur = msg.get("turn_duration_ms")
            if started and isinstance(dur, (int, float)) and dur > 0:
                turn_end = max(turn_end, int(started + dur))
        header_created_at = max(int(turn_start), seed_clock_ms)
        seed_clock_ms = header_created_at
        header_row_id = next_row_id()
        rows: list[dict[str, Any]] = []
        tool_row_by_call_id: dict[str, dict[str, Any]] = {}
        # subagent 工具（task_id ≡ tool_call_id）→ 从 args 解析出的元数据。
        # tool 结果到达时据此合成 kind:"subagent" 行（ZCode 契约：subagent 镜像
        # 事件进事件日志；冷恢复没有镜像事件，用 transcript 工具行重建）。
        subagent_meta_by_call_id: dict[str, dict[str, str]] = {}
        for msg in turn["messages"]:
            role = str(msg.get("role") or "")
            msg_id = str(msg.get("id") or msg.get("message_id") or "")
            payload = parse_content(msg)
            msg_ts = _msg_timestamp_ms(msg) or turn_start or now_ms

            def _next_created_at() -> int:
                """跨行单调 +1ms：同毫秒多段 assistantText 不能共用一个 createdAt。"""
                nonlocal seed_clock_ms
                created = max(int(msg_ts), seed_clock_ms)
                if created <= seed_clock_ms:
                    created = seed_clock_ms + 1
                seed_clock_ms = created
                return created

            if role == "user":
                text = _text_from_message_content(payload)
                attachments = _attachments_from_user_payload(payload)
                if not text and not attachments:
                    continue
                # 工具审批内部标记不进可见 userInput（对齐旧面板 isHiddenToolApprovalUserMessage）
                from app.gateway.v4.agui_mirror import _is_hidden_tool_approval_user_text

                if text and _is_hidden_tool_approval_user_text(text) and not attachments:
                    continue
                # Duty brief / goal injects etc.：display_all 已滤，raw 回落路径仍要挡。
                tool_name = str(msg.get("tool_name") or msg.get("toolName") or "").strip()
                if tool_name and _is_hidden_context_user_tool_name(tool_name):
                    continue
                if text and _is_hidden_duty_brief_text(text) and not attachments:
                    continue
                # 后台任务续跑通知：给模型看；刷新后历史里也不该冒成用户气泡。
                if not attachments and (
                    (text and _is_hidden_task_notification_text(text))
                    or _is_hidden_task_notification_message_id(msg_id)
                ):
                    continue
                # 上下文压缩摘要：持久化供回灌，UI 只应看到 timeline compact 分隔线。
                if text and _is_hidden_context_compaction_text(text) and not attachments:
                    continue
                # 同轮连续相同正文（brief/beat 镜像 + transcript 双写）只留一条。
                if (
                    text
                    and rows
                    and rows[-1].get("kind") == "userInput"
                    and str(rows[-1].get("text") or "").strip() == text.strip()
                    and not attachments
                ):
                    continue
                # 值班节拍不可编辑（系统开场，非真人输入）。
                can_edit = tool_name != "proactive_duty_beat"
                created_at = _next_created_at()
                row: dict[str, Any] = {
                    "rowId": next_row_id(),
                    "turnId": turn_id,
                    "kind": "userInput",
                    "text": text or "",
                    "origin": "realUser",
                    "createdAt": created_at,
                    "createdAtSeq": 0,
                    # ZCode 行内「编辑」入口：canEdit + entityId（message_id）同时成立才展示。
                    "actions": {"canEdit": can_edit},
                }
                if attachments:
                    row["attachments"] = attachments
                if msg_id:
                    row["entityId"] = msg_id
                rows.append(row)
            elif role == "assistant":
                reasoning = str((payload or {}).get("reasoning") or "") if isinstance(payload, dict) else ""
                text_raw = _text_from_message_content(
                    payload.get("content") if isinstance(payload, dict) else None
                )
                text, inline_think = strip_inline_think_tags(text_raw)
                reasoning_merged = merge_reasoning(reasoning or None, inline_think) or ""
                if reasoning_merged:
                    created_at = _next_created_at()
                    rows.append(
                        {
                            "rowId": next_row_id(),
                            "turnId": turn_id,
                            "kind": "reasoning",
                            "text": reasoning_merged,
                            "state": "complete",
                            "createdAt": created_at,
                            "createdAtSeq": 0,
                        }
                    )
                for tc in (payload or {}).get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        continue
                    tcid = str(tc.get("id") or "").strip()
                    # 失败轮 / remint 偶发把上一轮 tool_call id 再挂到新 assistant；
                    # 同 id 已有行则跳过，避免再开一张空红卡。
                    if tcid and tcid in tool_row_by_call_id:
                        continue
                    args = tc.get("args")
                    try:
                        args_text = (
                            args if isinstance(args, str) else json.dumps(args, ensure_ascii=False)
                        )
                    except Exception:
                        args_text = "{}"
                    created_at = _next_created_at()
                    row = {
                        "rowId": next_row_id(),
                        "turnId": turn_id,
                        "kind": "toolCall",
                        "toolCallId": tcid or f"hist-{len(rows)}",
                        "toolName": str(tc.get("name") or "tool"),
                        "status": "running",
                        "inputText": args_text or "{}",
                        "createdAt": created_at,
                        "createdAtSeq": 0,
                        "startedAt": created_at,
                    }
                    rows.append(row)
                    if tcid:
                        tool_row_by_call_id[tcid] = row
                        if str(tc.get("name") or "").strip().lower() == "subagent":
                            try:
                                args_obj = json.loads(args_text) if args_text else None
                            except ValueError:
                                args_obj = None
                            desc = ""
                            sa_type = ""
                            if isinstance(args_obj, dict):
                                desc = str(args_obj.get("description") or "").strip()
                                sa_type = str(args_obj.get("subagent_type") or "").strip()
                            subagent_meta_by_call_id[tcid] = {
                                "subagentType": sa_type or "general",
                                "summary": desc or "子任务",
                            }
                # strip_inline_think_tags 故意不 .strip()（保流式换行）；此处只判断是否有可见正文。
                if text.strip():
                    created_at = _next_created_at()
                    row = {
                        "rowId": next_row_id(),
                        "turnId": turn_id,
                        "kind": "assistantText",
                        "text": text,
                        "state": "complete",
                        "createdAt": created_at,
                        "createdAtSeq": 0,
                    }
                    if msg_id:
                        row["entityId"] = msg_id
                    rows.append(row)
            elif role == "tool":
                tcid = str(msg.get("tool_call_id") or "").strip()
                target = tool_row_by_call_id.get(tcid)
                payload_d = payload if isinstance(payload, dict) else {}
                status = _tool_status_from_payload(payload_d)
                out_text = _tool_output_text_from_payload(payload_d)
                created_at = _next_created_at()
                if target is not None:
                    target["status"] = status
                    target["endedAt"] = created_at
                    target["output"] = _build_hydrated_tool_output(
                        tool_name=str(target.get("toolName") or "tool"),
                        out_text=out_text,
                        status=status,
                        payload=payload_d,
                        msg=msg,
                        input_text=str(target.get("inputText") or ""),
                        thread_id=tid,
                    )
                    if status == "error":
                        err_text = str((target["output"] or {}).get("text") or out_text)
                        target["error"] = {"code": "tool_error", "message": err_text[:2000]}
                    # subagent 工具行 → 合成 kind:"subagent" 镜像行（状态映射对齐
                    # live 镜像：completed→success，error→failed）。summaryText 优先
                    # 用任务描述，缺失时回退结果正文前 160 字。
                    meta = subagent_meta_by_call_id.pop(tcid, None)
                    if meta is not None:
                        fallback_summary = out_text.strip()[:160]
                        rows.append(
                            {
                                "rowId": next_row_id(),
                                "turnId": turn_id,
                                "kind": "subagent",
                                "parentToolCallId": tcid,
                                "subagentType": meta["subagentType"],
                                "status": "failed" if status == "error" else "success",
                                "summaryText": meta["summary"]
                                if meta["summary"] != "子任务"
                                else (fallback_summary or "子任务"),
                                "createdAt": created_at,
                                "createdAtSeq": 0,
                                "startedAt": created_at,
                                "endedAt": created_at,
                            }
                        )
                    continue
                # 孤儿 tool 行（call 不在本轮 assistant 里）：独立成行。
                tname = str(msg.get("tool_name") or msg.get("name") or "tool").strip() or "tool"
                orphan_output = _build_hydrated_tool_output(
                    tool_name=tname,
                    out_text=out_text,
                    status=status,
                    payload=payload_d,
                    msg=msg,
                    thread_id=tid,
                )
                row = {
                    "rowId": next_row_id(),
                    "turnId": turn_id,
                    "kind": "toolCall",
                    "toolCallId": tcid or f"hist-{len(rows)}",
                    "toolName": tname,
                    "status": status,
                    "inputText": "",
                    "createdAt": created_at,
                    "createdAtSeq": 0,
                    "startedAt": created_at,
                    "endedAt": created_at,
                    "output": orphan_output,
                }
                if status == "error":
                    err_text = str((orphan_output or {}).get("text") or out_text)
                    row["error"] = {"code": "tool_error", "message": err_text[:2000]}
                rows.append(row)

        # 轮级文件变更聚合（ZCode「N 个文件已更改 +A/-D」卡片 = turnHeader.fileChanges）。
        file_agg: dict[str, dict[str, int]] = {}
        for row in rows:
            display = (row.get("output") or {}).get("display") or {}
            if row.get("kind") == "toolCall" and display.get("kind") == "file_diff":
                agg = file_agg.setdefault(str(display.get("filePath")), {"additions": 0, "deletions": 0})
                agg["additions"] += int(display.get("additions") or 0)
                agg["deletions"] += int(display.get("deletions") or 0)

        # 轮累计 token 用量盖轮尾正文行（V4 动作行显示；live 轮由 mirror 的
        # CUSTOM(name="usage") 盖章，两侧口径一致）。正在跑的最后一轮也先盖——
        # mirror 接管后终态帧会以同形状覆盖。
        turn_usage_row = _turn_usage_from_messages(turn["messages"])
        if turn_usage_row is not None:
            for row in reversed(rows):
                if row.get("kind") == "assistantText":
                    row["usage"] = turn_usage_row
                    # 动作行时间显示收尾时刻；createdAt 仍是消息起点（可能≈turn_started）。
                    row["endedAt"] = max(int(row.get("createdAt") or 0), int(turn_end))
                    break
        else:
            # 无用量时也给轮尾正文一个 endedAt，避免 UI 只能显示开流时间。
            for row in reversed(rows):
                if row.get("kind") == "assistantText" and str(row.get("text") or "").strip():
                    row["endedAt"] = max(int(row.get("createdAt") or 0), int(turn_end))
                    break

        # 无可见 userInput 时勿写 origin=userInput——否则浮层右栏「有头无气泡」，
        # 左栏像把同一段 AI 回复劈成两轮。
        has_visible_user = any(
            str(r.get("kind") or "") == "userInput"
            and str(r.get("origin") or "") in ("", "realUser", "goalContinuation")
            for r in rows
        )

        def _rows_have_assistant_work(turn_rows: list[dict[str, Any]]) -> bool:
            for row in turn_rows:
                kind = str(row.get("kind") or "")
                if kind not in ("assistantText", "reasoning", "toolCall", "subagent"):
                    continue
                eid = str(row.get("entityId") or "")
                if eid.startswith("empty-run-"):
                    continue
                if kind == "assistantText" and not str(row.get("text") or "").strip():
                    continue
                return True
            return False

        # 持久 transcript 里确有 user、却无助手/工具产出（真实 API 空跑）：
        # remint/hydrate 也要落空跑占位，否则浮层仍是 !EMPTY_ASSISTANT。
        if has_visible_user and not _rows_have_assistant_work(rows):
            from app.gateway.v4.agui_mirror import EMPTY_RUN_NOTICE_TEXT

            notice_at = _next_created_at()
            rows.append(
                {
                    "rowId": next_row_id(),
                    "turnId": turn_id,
                    "kind": "assistantText",
                    "text": EMPTY_RUN_NOTICE_TEXT,
                    "state": "complete",
                    "createdAt": notice_at,
                    "createdAtSeq": 0,
                    "entityId": f"empty-run-{turn_id}",
                }
            )

        header_row: dict[str, Any] = {
            "rowId": header_row_id,
            "turnId": turn_id,
            "entityId": turn_id,
            "kind": "turnHeader",
            "origin": "userInput" if has_visible_user else "goalContinuation",
            "state": "completedSuccess",
            "startedAt": turn_start,
            "endedAt": turn_end,
            "createdAt": header_created_at,
            "createdAtSeq": 0,
        }
        if rows:
            seed_clock_ms = max(seed_clock_ms, int(rows[-1].get("createdAt") or seed_clock_ms))
        if file_agg:
            header_row["fileChanges"] = {
                "additions": sum(v["additions"] for v in file_agg.values()),
                "deletions": sum(v["deletions"] for v in file_agg.values()),
                "files": len(file_agg),
            }

        seeded_rows.append(header_row)
        seeded_rows.extend(rows)

    # ── 运行态恢复（生命周期四件套第 1 件 / Phase B）────────────────────────
    # mirror 活跃时跳过（在线镜像才是真值；正常 mirror live ⇒ rows 非空早已
    # return 0，这里是「探测与 RUN_STARTED 竞态」的守卫）。命中且探测 run_id
    # 与最后一轮 turnId 一致 → 该轮 turnHeader 保持 running（不再一律盖
    # completedSuccess）；run_id 不一致（run 刚起还没落任何消息）只恢复 control
    # 不动历史轮——避免把上一轮错标成 running。
    running_restore: dict[str, Any] | None = None
    try:
        from app.gateway.v4.agui_mirror import mirror_thread_is_live

        mirror_live = bool(mirror_thread_is_live(tid))
    except Exception:
        mirror_live = False
    if not mirror_live:
        running_restore = _probe_running_run(tid)
    if running_restore:
        probe_run_id = str(running_restore.get("run_id") or "").strip()
        last_header = next(
            (r for r in reversed(seeded_rows) if r.get("kind") == "turnHeader"), None
        )
        matches_last_turn = bool(
            last_header
            and probe_run_id
            and str(last_header.get("turnId") or "").strip() == probe_run_id
        )
        if matches_last_turn and last_header is not None:
            last_header["state"] = "running"
            last_header.pop("endedAt", None)
        running_restore["_restore_header"] = bool(matches_last_turn)

    seed = getattr(hub, "author_seed_rows", None)
    if callable(seed):
        row_count = int(seed(tid, seeded_rows) or 0)
    else:
        # 旧 hub（无 seed API）回退：行为正确但会锁竞争——仅兜底。
        row_count = 0
        for row in seeded_rows:
            hub.author_append_row(tid, row)
            row_count += 1

    sess_final = hub.get_session(tid)
    if sess_final is not None and row_count > 0:
        # 与 observer catchup 指纹对齐，避免首轮 catchup 无意义 force-wipe。
        sess_final.catchup_fp = transcript_fingerprint(messages)
    if running_restore:
        # running control override：刷新/重连后快照 control=running/canStop=true，
        # 前端 isRunning/停止键全部恢复（snapshot 与增量同源，见 Phase A）。
        try:
            from app.gateway.v4.conversation import _minimal_control

            started_at = 0
            if running_restore.get("_restore_header"):
                last_header = next(
                    (r for r in reversed(seeded_rows) if r.get("kind") == "turnHeader"), None
                )
                started_at = int((last_header or {}).get("startedAt") or 0)
            hub.set_control_override(
                tid, _minimal_control("running", run_started_at=started_at or None)
            )
            logger.info(
                "[v4.hydration] running run restored thread=%s run_id=%s header=%s",
                tid,
                running_restore.get("run_id"),
                bool(running_restore.get("_restore_header")),
            )
        except Exception:
            logger.debug(
                "[v4.hydration] running control restore failed thread=%s", tid, exc_info=True
            )
    logger.info(
        "[v4.hydration] thread=%s rows=%d messages=%d seq=%s",
        tid,
        row_count,
        len(messages),
        sess_final.seq if sess_final else -1,
    )
    return row_count


__all__ = [
    "hydrate_session_from_transcript",
    "force_rehydrate_session_from_transcript",
    "read_run_status_row",
    "transcript_fingerprint",
    "transcript_fingerprint_for_thread",
]
