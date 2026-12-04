"""Re-invoke the lead agent after a background task exits (ZCode task-notification turn).

Reliability layer (aligned with ZCode's notification pipeline):

- durable dedupe: every notification message_id is claimed in the persistent
  ``evoflow_session_inject_receipts`` table before scheduling — the in-memory
  LRU is only a fast path, so a gateway restart no longer lets duplicates through
  (the old ``_DEDUP.clear()`` bug);
- per-thread batching: notifications arriving within a short collection window
  are merged into ONE follow-up turn (one synthetic message, multiple
  <task-notification> blocks) instead of one turn per completion;
- anti-misread prefix: the merged body is wrapped with a
  ``[SYSTEM NOTIFICATION - NOT USER INPUT]`` preamble so the model never reads
  the notification as user acknowledgement.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
from collections import OrderedDict

logger = logging.getLogger(__name__)

_NOTIFICATION_SOURCE_KIND = "task_notification_turn"

# ── fast-path dedupe: bounded LRU (evict oldest, never wholesale-clear) ──────
_DEDUP_MAX = 500
_DEDUP: OrderedDict[str, None] = OrderedDict()
_DEDUP_LOCK = threading.Lock()


def _dedup_seen_or_add(mid: str) -> bool:
    """True when ``mid`` was already seen; otherwise record it. Oldest entry evicted first."""
    with _DEDUP_LOCK:
        if mid in _DEDUP:
            _DEDUP.move_to_end(mid)
            return True
        _DEDUP[mid] = None
        while len(_DEDUP) > _DEDUP_MAX:
            _DEDUP.popitem(last=False)
        return False


def _dedup_discard(mid: str) -> None:
    with _DEDUP_LOCK:
        _DEDUP.pop(mid, None)


# ── durable ledger: claim-once in evoflow_session_inject_receipts ────────────
# Fail-open on any DB problem: notifications are low-frequency, and blocking
# every wake because the ledger is unavailable would strand finished work.
# The in-memory LRU above still guards the hot path.


def _ledger_claim(session_key: str, mid: str) -> bool:
    """True = caller may proceed (first claim or ledger unavailable).

    刻意不用 safe_try_claim_inject:它在 DB 故障时返回 False(fail-closed,
    语义是"不要 inject"),对通知意味着账本一挂所有完成事件都被吞掉。
    这里直接用 try_claim_inject 并自己 fail-open——账本不可用只损失
    去重强度,不能弄丢已完成的工作;热路径仍有内存 LRU 兜底。
    """
    try:
        from evoflow.persistence.session_runtime_repository import try_claim_inject

        return bool(try_claim_inject(session_key, _NOTIFICATION_SOURCE_KIND, mid))
    except Exception:
        logger.debug("notification ledger claim failed mid=%s", mid, exc_info=True)
        return True


def _ledger_release(session_key: str, mid: str) -> None:
    """Release a claim so a failed delivery can be retried by a later event."""
    try:
        from evoflow.persistence.session_runtime_repository import delete_inject_receipt

        delete_inject_receipt(session_key, _NOTIFICATION_SOURCE_KIND, mid)
    except Exception:
        logger.debug("notification ledger release failed mid=%s", mid, exc_info=True)


# ── per-thread batching: collect a short window, flush one merged turn ──────
_BATCH_WINDOW_SECONDS = 2.5
_BATCH_MAX_ITEMS = 20
_BATCH_LOCK = threading.Lock()
_PENDING: dict[str, list[tuple[str, str, str, str]]] = {}  # tid -> [(sk, src, text, mid)]
_COLLECTORS: dict[str, threading.Timer] = {}


def _is_shutdown_runtime_error(exc: BaseException) -> bool:
    """是否属于「进程/执行器正在关闭」这类不可补救的 RuntimeError。

    【self-evolution-bot · 2026-11-19 · 第79轮 · 模型:deepseek-v4.1-flash-1017】
    判据升级记录：第一版用 ``sys.is_finalizing()`` 在入口拦截，实测**无效** ——
    事件循环先关闭、解释器尚未进入终结阶段时它就返回 False，traceback 照刷。
    改为按异常文本判定（asyncio/futures 在 submit 时的固定文案）：
    - ``cannot schedule new futures after shutdown``
    - ``cannot schedule new futures after interpreter shutdown``
    只认这两句 + RuntimeError 类型，避免把真实通知失败也吞掉。
    """
    if not isinstance(exc, RuntimeError):
        return False
    text = str(exc)
    return "cannot schedule new futures after" in text


def _merge_batch_text(texts: list[str]) -> str:
    """One synthetic message carrying one <task-notification> block each.

    刻意**不加**防误读前缀:转写与 wire 上的文本必须保持 `<task-notification>`
    裸块开头——前后端所有过滤(agui_mirror 落行丢弃、前端 isHiddenProviderContextUserInput、
    chat-normalize 历史归一)都按这个前缀判定;前缀一旦写进持久文本就会全部失配,
    通知会穿透到用户气泡区(E2E 已踩过)。防误读前缀由
    TaskNotificationProviderPrefixMiddleware 在 provider 请求层注入。
    """
    return "\n\n".join(texts)


def _batch_message_id(mids: list[str]) -> str:
    digest = hashlib.sha1("\n".join(sorted(mids)).encode("utf-8")).hexdigest()[:16]
    return f"task-notification-batch:{digest}"


def _dispatch_notification_turn(
    thread_id: str,
    session_key: str,
    notification_text: str,
    message_id: str,
    *,
    source: str,
    claim_mids: list[str] | None = None,
) -> bool:
    """Schedule the follow-up turn on the detached loop. True = accepted."""
    from evoflow.subagents.detached_poll_scheduler import schedule_detached_poll

    claims = [str(m).strip() for m in (claim_mids or [message_id]) if str(m).strip()]
    schedule_detached_poll(
        _run_notification_turn(
            thread_id,
            session_key,
            notification_text,
            message_id,
            source=source,
            claim_mids=claims,
        ),
        name=f"{source}-{message_id[-24:]}",
    )
    return True


def _flush_thread_batch(thread_id: str) -> None:
    with _BATCH_LOCK:
        _COLLECTORS.pop(thread_id, None)
        items = _PENDING.pop(thread_id, [])
    if not items:
        return

    session_key = items[0][0]
    source = items[0][1]
    texts = [it[2] for it in items]
    mids = [it[3] for it in items]
    merged_mid = _batch_message_id(mids)

    try:
        _dispatch_notification_turn(
            thread_id,
            session_key,
            _merge_batch_text(texts),
            merged_mid,
            source=source,
            claim_mids=mids,
        )
        logger.info(
            "task-notification batch flushed thread=%s items=%d merged_mid=%s",
            thread_id,
            len(items),
            merged_mid,
        )
    except Exception:
        # Delivery failed before the turn was accepted — release the durable
        # claims so a later duplicate event can re-notify instead of stranding
        # the finished work. (At-least-once completion reconciliation arrives
        # with the persisted task registry; see outputs/ architecture doc §五.)
        for it in items:
            _ledger_release(it[0], it[3])
            _dedup_discard(it[3])
        logger.warning(
            "task-notification batch dispatch failed thread=%s items=%d — claims released",
            thread_id,
            len(items),
            exc_info=True,
        )


def schedule_task_notification_turn(
    *,
    thread_id: str,
    session_key: str,
    notification_text: str,
    message_id: str,
    source: str = "task-notification",
) -> bool:
    """Fire-and-forget: enqueue a follow-up LangGraph turn with a notification body.

    Used by background Bash and detached plain-chat subagents so the lead
    continues after the child finishes (``multitask_strategy=enqueue``).
    Notifications for the same thread are batched within
    ``_BATCH_WINDOW_SECONDS`` into one merged turn.

    Returns True when the notification was accepted (claimed + buffered — not
    when the turn finishes). False = deduped or invalid input — caller may
    retry later.
    """
    tid = str(thread_id or "").strip()
    text = str(notification_text or "").strip()
    mid = str(message_id or "").strip()
    if not tid or not text or not mid:
        return False
    sk = str(session_key or "").strip()
    src = str(source or "task-notification").strip() or "task-notification"

    if _dedup_seen_or_add(mid):
        return False
    if not _ledger_claim(sk, mid):
        # Durable ledger says this notification was already scheduled (possibly
        # in a previous process) — drop it.
        _dedup_discard(mid)
        return False

    flush_now = False
    with _BATCH_LOCK:
        buffer = _PENDING.setdefault(tid, [])
        buffer.append((sk, src, text, mid))
        if len(buffer) >= _BATCH_MAX_ITEMS:
            flush_now = True
        elif tid not in _COLLECTORS:
            timer = threading.Timer(
                _BATCH_WINDOW_SECONDS,
                _flush_thread_batch,
                args=(tid,),
            )
            timer.daemon = True
            _COLLECTORS[tid] = timer
            timer.start()

    if flush_now:
        _flush_thread_batch(tid)
    return True


def schedule_bash_task_notification_turn(
    *,
    thread_id: str,
    session_key: str,
    notification_text: str,
    task_id: str,
) -> None:
    """Fire-and-forget: enqueue a new LangGraph turn with the <task-notification> body."""
    schedule_task_notification_turn(
        thread_id=thread_id,
        session_key=session_key,
        notification_text=notification_text,
        message_id=f"bash-task-notification:{task_id}",
        source="bash_task_notification",
    )


def _note_collab_resume_outcome(
    notification_text: str,
    *,
    source: str,
    ok: bool,
    phase: str,
    detail: dict | None = None,
) -> None:
    """Best-effort audit into evoflow_collab_chat_call_events for collab receipts."""
    src = str(source or "").strip()
    if src != "collab_chat_receipt":
        return
    import re

    text = str(notification_text or "")
    try:
        from evoflow.collab.chat_callback import note_resume_turn_outcome

        # <task-id>ccc_…</task-id> (one or more when batched)
        ids = re.findall(r"<task-id>\s*(ccc_[a-zA-Z0-9]+)\s*</task-id>", text)
        if not ids:
            return
        for cid in ids:
            note_resume_turn_outcome(
                cid,
                ok=ok,
                phase=phase,
                detail=detail or {},
            )
    except Exception:
        logger.debug("collab resume outcome note failed phase=%s", phase, exc_info=True)


async def _run_notification_turn(
    thread_id: str,
    session_key: str,
    notification_text: str,
    message_id: str,
    *,
    source: str = "bash_task_notification",
    claim_mids: list[str] | None = None,
) -> None:
    from evoflow.langgraph_run_config import (
        default_langgraph_thread_metadata,
        ensure_langgraph_thread_exists,
        resolve_langgraph_base_url,
    )
    from evoflow.runtime.long_run_limits import LONG_RUN_RECURSION_LIMIT

    try:
        from langgraph_sdk import get_client
    except Exception:
        logger.warning("langgraph_sdk unavailable for task-notification")
        return

    src = str(source or "bash_task_notification").strip() or "bash_task_notification"

    # Persist FIRST (before any LangGraph network call). CLI/diag retries and
    # offline gateway must still land the wake row in SSOT; a hung ensure/stream
    # used to strand resumes with status=resumed and 0 new messages.
    # lead_agent provider payload is rebuilt from evoflow_chat_messages when
    # checkpoint is slim/stale — wake input only in run input can disappear.
    persist_ok = False
    try:
        from evoflow.persistence.chat_session_service import persist_user_message

        persisted_tid = await persist_user_message(
            session_key or "",
            notification_text,
            message_id=message_id,
            tool_name="task-notification",
        )
        if persisted_tid:
            thread_id = persisted_tid
            persist_ok = True
            logger.info(
                "task-notification persisted thread=%s session=%s mid=%s source=%s",
                thread_id[:36],
                str(session_key or "")[:64],
                message_id[:80],
                src,
            )
        else:
            logger.warning(
                "task-notification persist skipped/failed thread=%s session=%s mid=%s "
                "source=%s — releasing claim so resume can retry",
                thread_id[:36],
                str(session_key or "")[:64],
                message_id[:80],
                src,
            )
    except Exception:
        logger.warning(
            "persist task-notification user message failed tid=%s mid=%s",
            thread_id,
            message_id[:80],
            exc_info=True,
        )

    if not persist_ok:
        for mid in claim_mids or [message_id]:
            _ledger_release(session_key or "", mid)
            _dedup_discard(mid)
        _note_collab_resume_outcome(
            notification_text,
            source=src,
            ok=False,
            phase="persist_failed",
            detail={
                "message_id": message_id,
                "claim_mids": list(claim_mids or [message_id]),
                "thread_id": thread_id,
                "session_key": session_key,
            },
        )
        return

    _note_collab_resume_outcome(
        notification_text,
        source=src,
        ok=True,
        phase="persisted",
        detail={"message_id": message_id, "thread_id": thread_id, "session_key": session_key},
    )

    client = get_client(url=resolve_langgraph_base_url())
    meta = default_langgraph_thread_metadata(
        source=src,
        session_key=session_key,
    )
    try:
        await asyncio.wait_for(
            ensure_langgraph_thread_exists(client, thread_id, metadata=meta),
            timeout=15.0,
        )
    except Exception:
        logger.warning(
            "ensure thread for task-notification failed/timed out tid=%s — continuing to run",
            thread_id,
            exc_info=True,
        )

    # langgraph 0.7+ 拒绝 configurable 与 context 并存(HTTP 400 "Cannot specify
    # both configurable and context")。此前 run_body 同时带两者,导致
    # StreamBackgroundWorker/SDK 路径的唤醒轮全部 400——通知被账本认领后搁浅,
    # detached 任务完成但主对话永远等不到唤醒。会话身份只放 context(现代机制,
    # 面板自身的 run 也是这么发的);recursion_limit 留在 config。
    run_config = {
        "recursion_limit": LONG_RUN_RECURSION_LIMIT,
    }
    run_body = json.dumps(
        {
            "assistant_id": "lead_agent",
            "input": {"messages": [{"role": "human", "content": notification_text}]},
            "config": run_config,
            "context": {
                "session_key": session_key,
                "thread_id": thread_id,
                "triggered_by": "task-notification",
            },
            "stream_mode": ["messages-tuple", "values", "custom"],
            "multitask_strategy": "enqueue",
        },
        ensure_ascii=False,
    ).encode("utf-8")

    try:
        from evoflow.runtime.ports import get_stream_background_worker_cls

        WorkerCls = get_stream_background_worker_cls()
        if WorkerCls is None:
            raise RuntimeError("StreamBackgroundWorker adapter not registered")
        worker, is_new = await WorkerCls.get_or_create_with_langgraph(
            thread_id=thread_id,
            langgraph_path=f"threads/{thread_id}/runs/stream",
            request_method="POST",
            request_body=run_body,
            request_headers={"content-type": "application/json"},
        )
        if is_new:
            await worker.start()
            logger.info(
                "task-notification turn started thread=%s message_id=%s source=%s",
                thread_id,
                message_id,
                src,
            )
            _note_collab_resume_outcome(
                notification_text,
                source=src,
                ok=True,
                phase="turn_started",
                detail={"message_id": message_id, "thread_id": thread_id, "via": "stream_worker"},
            )
        else:
            # Worker already streaming this thread: enqueue a follow-up run.
            # Do not put this on the user steer queue — that surfaces as 纠偏 / 用户气泡.
            try:
                await client.runs.create(
                    thread_id,
                    "lead_agent",
                    input={"messages": [{"role": "human", "content": notification_text}]},
                    config=run_config,
                    multitask_strategy="enqueue",
                )
                logger.info(
                    "task-notification enqueued on busy thread=%s source=%s",
                    thread_id,
                    src,
                )
                _note_collab_resume_outcome(
                    notification_text,
                    source=src,
                    ok=True,
                    phase="turn_enqueued",
                    detail={"message_id": message_id, "thread_id": thread_id, "via": "runs.create"},
                )
            except Exception:
                logger.warning(
                    "task-notification enqueue on busy thread failed tid=%s source=%s",
                    thread_id,
                    src,
                    exc_info=True,
                )
                _note_collab_resume_outcome(
                    notification_text,
                    source=src,
                    ok=False,
                    phase="turn_enqueue_failed",
                    detail={"message_id": message_id, "thread_id": thread_id},
                )
    except Exception:
        # Gateway process may not expose StreamBackgroundWorker (harness-only). Fall back to SDK stream.
        try:
            async for _ in client.runs.stream(
                thread_id,
                "lead_agent",
                input={"messages": [{"role": "human", "content": notification_text}]},
                config=run_config,
                stream_mode=["messages-tuple", "values"],
                multitask_strategy="enqueue",
            ):
                pass
            logger.info(
                "task-notification SDK stream finished thread=%s source=%s",
                thread_id,
                src,
            )
            _note_collab_resume_outcome(
                notification_text,
                source=src,
                ok=True,
                phase="turn_started",
                detail={"message_id": message_id, "thread_id": thread_id, "via": "sdk_stream"},
            )
        except Exception as exc:
            # 【self-evolution-bot · 2026-11-19 · 第79轮 · 模型:deepseek-v4.1-flash-1017】
            # 改了什么：执行器已关闭这类「进程正在退出」的异常降为 debug，不刷 traceback。
            # 为什么：转后台通知线程是 daemon 线程，测试进程跑完时它可能仍在连网关，
            # langgraph_sdk 的 run_in_executor 抛 RuntimeError('cannot schedule new
            # futures after shutdown')。它发生在解释器退出路径上、没有任何补救动作，
            # 打了 warning + exc_info 只会在测试输出末尾刷两段栈，把真正的失败盖掉
            # （实测 test_warm_bash.py：17 passed 之后仍刷栈，让「测试是否干净」失效）。
            if _is_shutdown_runtime_error(exc):
                logger.debug(
                    "task-notification skipped during shutdown thread=%s", thread_id
                )
                return
            logger.warning(
                "task-notification turn failed thread=%s source=%s mid=%s",
                thread_id,
                src,
                message_id[:80],
                exc_info=True,
            )
            for mid in claim_mids or [message_id]:
                _ledger_release(session_key or "", mid)
                _dedup_discard(mid)
            _note_collab_resume_outcome(
                notification_text,
                source=src,
                ok=False,
                phase="turn_failed",
                detail={
                    "message_id": message_id,
                    "thread_id": thread_id,
                    "error": str(exc)[:200],
                },
            )
