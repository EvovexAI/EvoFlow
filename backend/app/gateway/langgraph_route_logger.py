"""ASGI middleware: log and transform /api/langgraph traffic."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time as _lg_time

from fastapi import FastAPI

logger = logging.getLogger(__name__)


def _remint_cors_headers(scope) -> list[tuple[bytes, bytes]]:
    """remint 手工响应的 CORS 头（与本文件顶部 CORSMiddleware 同语义）。

    LangGraphRouteLoggerMiddleware 在 CORSMiddleware 之外（后注册者在外层），
    404 remint 的 loopback re-dispatch 手工构造 response.start 会绕过 CORS：
    curl / Rust 代理不校验所以正常，WebView2 fetch 强制校验 → Failed to fetch
    （2026-11-18 部门群唤醒「服务未启动」实锤）。FE 还必须能从
    expose-headers 读到 remint 新线程 id，否则永远用旧 tid → 404 死循环。
    """
    origin = ""
    for k, v in (scope.get("headers") or []):
        if k.decode("latin-1").lower() == "origin":
            origin = v.decode("latin-1").strip()
            break
    if not origin:
        return []
    try:
        from app.gateway.config import get_gateway_config

        if origin not in get_gateway_config().cors_origins:
            return []
    except Exception:
        return []
    return [
        (b"access-control-allow-origin", origin.encode("latin-1")),
        (b"access-control-allow-credentials", b"true"),
        (
            b"access-control-expose-headers",
            b"Accept-Ranges, Content-Range, Content-Length, x-evoflow-new-thread-id, x-evoflow-old-thread-id",
        ),
        (b"vary", b"Origin"),
    ]


class LangGraphRouteLoggerMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith("/api/langgraph"):
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "")
        query = scope.get("query_string", b"").decode()
        qs = f"?{query}" if query else ""
        t0 = _lg_time.monotonic()
        t0_wall_ms = int(_lg_time.time() * 1000)
        from app.gateway.streaming.stream_mirror import langgraph_post_mirror_tee_enabled

        mirror_stream_resume = langgraph_post_mirror_tee_enabled(
            method=method,
            path=path,
            query=query,
            headers=scope.get("headers", []),
        )
        ui_transform = None
        middle_layer = None
        body_chunks: list[bytes] = []
        stream_fmt = "agui"
        print(f"[LG-ROUTE] >>> {method} {path}{qs}", file=sys.stderr, flush=True)
        logger.info("[LG-ROUTE] >>> %s %s%s", method, path, qs)

        # Extract thread_id / run_id from path for run stream requests
        lg_thread_id: str | None = None
        lg_run_id: str | None = None
        if "/runs/" in path and "stream" in path:
            parts = path.split("/")
            for i, p in enumerate(parts):
                if p == "threads" and i + 1 < len(parts):
                    lg_thread_id = parts[i + 1]
                if p == "runs" and i + 1 < len(parts) and parts[i + 1] != "stream":
                    lg_run_id = parts[i + 1]
                    break

        # 【self-evolution-bot · 2026-11-19 · 第68轮 · 模型:deepseek-v4.1-flash-1017】
        # 本中间件是最外层（install_pre_start_middleware 晚于 setup_middleware 注册），
        # 在这里把 thread_id 挂到 scope，内层 GatewayRequestLoggingMiddleware 落库时
        # 就能带上它 —— 这是「只写一条」仍然保留 LangGraph 元信息的关键。
        if lg_thread_id:
            try:
                _extra = scope.get("evoflow_obs_extra")
                if not isinstance(_extra, dict):
                    _extra = {}
                    scope["evoflow_obs_extra"] = _extra
                _extra["thread_id"] = lg_thread_id
                _extra["source"] = "langgraph_mount"
            except Exception:
                pass

        # Set the stream-trace contextvar early so the chat-model layer
        # (vendor_roundtrip) can find the thread id even when its async
        # stack does not carry langgraph's runnable config.
        try:
            from evoflow.debug.stream_trace import set_current_thread_id as _st_set_tid
            _st_set_tid(lg_thread_id)
        except Exception:
            pass

        # Extract user_input_ts_ms from POST body (evf_user_input_ts_ms in runContext).
        # Must eagerly drain the body BEFORE Step 1 fires, then replay to LangGraph.
        user_input_ts_ms: int | None = None
        _client_send_prep: dict | None = None

        def _init_ui_sse_transform() -> None:
            nonlocal ui_transform, stream_fmt, middle_layer
            if not lg_thread_id:
                return
            is_post_run = method == "POST" and "/runs/stream" in path
            # GET /threads/{tid}/runs/{rid}/stream is handled by
            # langgraph_proxy.attach_run_stream which produces its own UI SSE —
            # do NOT apply middleware ui_transform (would double-transform).
            if not is_post_run:
                return
            try:
                from app.gateway.streaming.post_stream_ui_normalize import (
                    PostStreamUiTransform,
                    stream_format_from_query,
                    ui_sse_enabled_from_query,
                )
                from app.gateway.streaming.session_stream_inject import begin_thread_inject

                if not ui_sse_enabled_from_query(query):
                    return
                stream_fmt = stream_format_from_query(query)
                begin_thread_inject(lg_thread_id)
                route_kind = "POST /runs/stream"
                if mirror_stream_resume and is_post_run:
                    from app.gateway.streaming.stream_middle_layer import start_post_middle_layer

                    middle_layer = start_post_middle_layer(
                        thread_id=lg_thread_id,
                        body=b"".join(body_chunks),
                        stream_format=stream_fmt,
                        run_id=lg_run_id,
                    )
                else:
                    ui_transform = PostStreamUiTransform(
                        thread_id=lg_thread_id,
                        body=b"".join(body_chunks),
                        stream_format=stream_fmt,
                        run_id=lg_run_id,
                        mirror_enabled=False,
                    )
                tee_on = bool(mirror_stream_resume and is_post_run)
                print(
                    f"[LG-ROUTE] ui_sse transform=ON format={stream_fmt} thread={lg_thread_id} route={route_kind} middle_layer={tee_on}",
                    file=sys.stderr,
                    flush=True,
                )
            except Exception:
                logger.warning(
                    "ui sse transform init failed thread=%s method=%s path=%s",
                    lg_thread_id,
                    method,
                    path,
                    exc_info=True,
                )
                ui_transform = None
                middle_layer = None

        if method == "POST" and "/runs/stream" in path:
            body_chunks = []
            _orig_receive = receive
            # Phone photos / multi-image JSON can arrive as hundreds of small ASGI chunks.
            # Cap was 100 and truncated the body, then replay marked more_body=False →
            # LangGraph orjson: "Invalid JSON in request body".
            _BODY_DRAIN_MAX_CHUNKS = 100_000
            _BODY_DRAIN_MAX_BYTES = 300 * 1024 * 1024

            async def _capture_body():
                msg = await _orig_receive()
                if msg.get("type") == "http.request":
                    chunk = msg.get("body", b"")
                    if chunk:
                        body_chunks.append(chunk)
                return msg

            # Eagerly drain the full request body, then replay to LangGraph.
            receive = _capture_body
            _body_bytes = 0
            _body_incomplete = False
            for _ in range(_BODY_DRAIN_MAX_CHUNKS):
                msg = await receive()
                if msg.get("type") == "http.request":
                    _body_bytes += len(msg.get("body", b"") or b"")
                    if _body_bytes > _BODY_DRAIN_MAX_BYTES:
                        _body_incomplete = True
                        logger.warning(
                            "POST /runs/stream body exceeded %s bytes while draining",
                            _BODY_DRAIN_MAX_BYTES,
                        )
                        break
                if not msg.get("more_body", True):
                    break
            else:
                _body_incomplete = True
                logger.warning(
                    "POST /runs/stream body drain hit chunk cap (%s)",
                    _BODY_DRAIN_MAX_CHUNKS,
                )

            if _body_incomplete:
                # Drain remainder so the client connection stays healthy, then 413.
                while True:
                    try:
                        rest = await _orig_receive()
                    except Exception:
                        break
                    if rest.get("type") != "http.request" or not rest.get("more_body", True):
                        break
                err = b'{"detail":"Request body too large"}'
                await send(
                    {
                        "type": "http.response.start",
                        "status": 413,
                        "headers": [
                            (b"content-type", b"application/json; charset=utf-8"),
                            (b"content-length", str(len(err)).encode("ascii")),
                        ],
                    }
                )
                await send({"type": "http.response.body", "body": err, "more_body": False})
                return

            # Parse the captured body for user_input_ts_ms + interactive multitask fix.
            _multitask_meta: dict | None = None
            if body_chunks:
                try:
                    parsed = json.loads(b"".join(body_chunks))
                    if isinstance(parsed, dict):
                        # evf_user_input_ts_ms is nested inside body.context
                        ctx = parsed.get("context") or {}
                        if isinstance(ctx, dict):
                            raw = ctx.get("evf_user_input_ts_ms") or ctx.get("user_input_ts_ms")
                            if raw is not None:
                                user_input_ts_ms = int(raw)
                            _prep: dict = {}
                            for _ck, _alias in (
                                ("evf_client_ensure_thread_ms", "client_ensure_thread_ms"),
                                ("evf_client_ensure_cache_hit", "client_ensure_cache_hit"),
                                ("evf_client_prep_ms", "client_prep_ms"),
                                ("evf_client_fetch_start_ms", "client_fetch_start_ms"),
                            ):
                                if _ck in ctx and ctx.get(_ck) is not None:
                                    _prep[_alias] = ctx.get(_ck)
                            if _prep:
                                _client_send_prep = _prep
                        # Also check top-level configurable (LangGraph style)
                        if user_input_ts_ms is None:
                            cfg = parsed.get("config") or {}
                            if isinstance(cfg, dict):
                                cg = cfg.get("configurable") or {}
                                if isinstance(cg, dict):
                                    raw = cg.get("evf_user_input_ts_ms") or cg.get("user_input_ts_ms")
                                    if raw is not None:
                                        user_input_ts_ms = int(raw)
                        # Fallback: top-level direct keys
                        if user_input_ts_ms is None:
                            raw = parsed.get("evf_user_input_ts_ms") or parsed.get("user_input_ts_ms")
                            if raw is not None:
                                user_input_ts_ms = int(raw)

                        # Interactive UI / employee chat: interrupt prior run instead of
                        # enqueue (zombie HOL → UI stuck on bootstrap「准备中…」).
                        # ★ ui_stream 必须以 ui_sse 为准，不能用 mirror_stream_resume：
                        # 后者是 stream-resume/tee 开关；普通聊天 ui_sse=1 时若误传 False，
                        # multitask 会保持 enqueue，旧 run 占槽 → 永远不 claim。
                        from app.gateway.streaming.post_stream_ui_normalize import (
                            ui_sse_enabled_from_query,
                        )
                        from evoflow.langgraph_run_config import (
                            apply_interactive_chat_multitask_strategy,
                            ensure_minimum_run_recursion_limit,
                        )

                        _ui_stream = bool(ui_sse_enabled_from_query(query)) or bool(mirror_stream_resume)
                        parsed, _multitask_meta = apply_interactive_chat_multitask_strategy(
                            parsed,
                            ui_stream=_ui_stream,
                        )
                        parsed, _rec_meta = ensure_minimum_run_recursion_limit(parsed)
                        _body_rewritten = bool(_multitask_meta.get("changed")) or bool(
                            _rec_meta.get("changed")
                        )
                        if _body_rewritten:
                            body_chunks = [json.dumps(parsed, ensure_ascii=False).encode("utf-8")]
                        if _multitask_meta.get("changed"):
                            print(
                                f"[LG-ROUTE] multitask_strategy {_multitask_meta.get('before')!r} -> {_multitask_meta.get('after')!r} reason={_multitask_meta.get('reason')} thread={lg_thread_id}",
                                file=sys.stderr,
                                flush=True,
                            )
                        if _rec_meta.get("changed"):
                            print(
                                f"[LG-ROUTE] recursion_limit {_rec_meta.get('before')!r} -> {_rec_meta.get('after')!r} reason={_rec_meta.get('reason')} floor={_rec_meta.get('floor')} thread={lg_thread_id}",
                                file=sys.stderr,
                                flush=True,
                            )
                        try:
                            from evoflow.observability.thread_run_queue_log import (
                                log_thread_run_queue,
                            )

                            _sk = ""
                            if isinstance(ctx, dict):
                                _sk = str(ctx.get("session_key") or "").strip()
                            log_thread_run_queue(
                                "stream_post_prep",
                                thread_id=lg_thread_id or "",
                                session_key=_sk,
                                multitask_before=_multitask_meta.get("before"),
                                multitask_after=_multitask_meta.get("after") or parsed.get("multitask_strategy"),
                                multitask_changed=bool(_multitask_meta.get("changed")),
                                multitask_reason=_multitask_meta.get("reason"),
                                ui_stream=_ui_stream,
                                employee_talk_mode=_multitask_meta.get("employee_talk_mode"),
                                source=_multitask_meta.get("source"),
                                body_bytes=sum(len(c) for c in body_chunks),
                            )
                        except Exception:
                            logger.debug(
                                "thread-run-queue stream_post_prep log failed",
                                exc_info=True,
                            )
                except (ValueError, json.JSONDecodeError, TypeError):
                    pass
            if user_input_ts_ms is not None:
                print(f"[LG-ROUTE] user_input_ts_ms={user_input_ts_ms}", file=sys.stderr, flush=True)

            # Build replay deque and wire up replay receive
            import collections as _lg_collections

            _body_replay = _lg_collections.deque()
            for _i, _chunk in enumerate(body_chunks):
                _is_last = _i == len(body_chunks) - 1
                _body_replay.append({"type": "http.request", "body": _chunk, "more_body": not _is_last})
            if not body_chunks:
                _body_replay.append({"type": "http.request", "body": b"", "more_body": False})

            async def _replay_body():
                if _body_replay:
                    return _body_replay.popleft()
                # Body 已完整 drain+replay；之后必须把 receive 交还给上游，
                # 供 SSE listen_for_disconnect 收取 http.disconnect。
                # 若继续伪造 http.request，BaseHTTPMiddleware 会报
                # Unexpected message received: http.request。
                return await _orig_receive()

            receive = _replay_body

        _init_ui_sse_transform()

        # --- Step 1: gateway_stream_post (replaces deleted catch-all proxy event) ---
        if method == "POST" and lg_thread_id:
            try:
                from evoflow.observability.run_latency_trace import write_run_latency_event as _rl_write

                now_ms = int(_lg_time.time() * 1000)
                evt = {"gateway_stream_post_ms": now_ms}
                if user_input_ts_ms is not None:
                    evt["user_input_ts_ms"] = user_input_ts_ms
                if _client_send_prep:
                    evt.update(_client_send_prep)
                _rl_write(lg_thread_id, "gateway_stream_post", evt)
            except Exception:
                pass

        response_started = False
        response_status = 0
        response_headers = {}
        body_logged = False
        is_stream_response = False
        stream_proxy_registered = False
        obs_logged = False
        _gs_upstream_ready_ms: int | None = None
        _gs_thread_id = lg_thread_id  # capture for heartbeat

        def _record_langgraph_obs(*, stream_status: str | None = None) -> None:
            """Fallback writer — only fires when the HTTP middleware did NOT record.

            【self-evolution-bot · 2026-11-19 · 第68轮 · 模型:deepseek-v4.1-flash-1017】
            缺陷（现网实证）：`/api/langgraph/threads/{id}/runs/stream` 被记两次 —
            本中间件记一条 `source=langgraph_mount`，外层
            `GatewayRequestLoggingMiddleware` 又记一条 `source=gateway`，时长几乎相同
            （653,493ms vs 653,500ms），实测 161 对 161 完全对齐。按路由聚合时
            调用量与总耗时都翻倍。

            修法：**由外层中间件作为唯一写入方**（它测的是整条 HTTP 请求，口径统一），
            本层只在发现外层没写时才补一条 —— 既去掉重复行，又不会因外层被排除/
            异常而丢掉 LangGraph 路由的可见性。线程 id 已在请求开始时装进
            ``scope["evoflow_obs_extra"]``，由外层带入。
            """
            nonlocal obs_logged
            if obs_logged:
                return
            obs_logged = True
            try:
                if scope.get("evoflow_obs_recorded"):
                    return
                status = int(response_status or 500)
                # 1xx/204/304 之类没有 body 的响应不该被记成 500（旧实现按 `or 500`）。
                if response_status is None:
                    status = 500 if not response_started else 200
                from app.gateway.gateway_obs_record import build_gateway_obs_payload, schedule_gateway_observability_record

                elapsed_ms = (_lg_time.monotonic() - t0) * 1000
                meta: dict[str, object] = {"source": "langgraph_mount"}
                # 兜底写入也打标记，重启后能直接从库里数出
                # 「谁写的这条」，不用靠时长猜（第68轮）。
                meta["obs_writer"] = "langgraph_fallback"
                if stream_status:
                    meta["stream_status"] = stream_status
                if lg_thread_id:
                    meta["thread_id"] = lg_thread_id
                schedule_gateway_observability_record(
                    build_gateway_obs_payload(
                        method=method,
                        path=path,
                        status_code=status,
                        duration_ms=elapsed_ms,
                        query_string=query or None,
                        metadata=meta,
                    )
                )
            except Exception:
                logger.debug("langgraph observability record failed path=%s", path, exc_info=True)

        client_gone = False
        mirror_tail_launched = False

        def _resolved_mirror_run_id() -> str | None:
            if middle_layer is not None and middle_layer.run_id:
                return middle_layer.run_id
            if ui_transform is not None and getattr(ui_transform, "run_id", None):
                return str(ui_transform.run_id).strip() or None
            return lg_run_id

        def _launch_background_mirror_if_needed(*, reason: str = "") -> None:
            """Tail/join disabled — mirror only from StreamMiddleLayer POST upstream."""
            return

        async def _launch_background_mirror_fallback_if_needed(
            upstream_task: asyncio.Task[None] | None,
        ) -> None:
            return

        async def _drain_upstream_for_mirror(upstream_task: asyncio.Task[None] | None) -> None:
            """Keep LangGraph upstream draining after client left so transform can mirror."""
            if middle_layer is not None:
                return
            is_post_run_stream = method == "POST" and lg_thread_id and "/runs/" in path and "stream" in path
            if upstream_task is None or upstream_task.done() or not mirror_stream_resume or not is_post_run_stream:
                return
            logger.info(
                "[LG-ROUTE] draining upstream for mirror after disconnect thread=%s",
                lg_thread_id,
            )
            try:
                await asyncio.shield(upstream_task)
            except (asyncio.CancelledError, Exception):
                logger.debug(
                    "upstream mirror drain ended thread=%s done=%s",
                    lg_thread_id,
                    upstream_task.done(),
                    exc_info=True,
                )

        async def _safe_send(message: dict) -> None:
            nonlocal client_gone
            if client_gone:
                return
            try:
                await send(message)
            except (ConnectionResetError, BrokenPipeError, OSError):
                client_gone = True
            except asyncio.CancelledError:
                client_gone = True
                raise

        async def _logging_send(message):
            nonlocal response_started, response_status, response_headers, body_logged, is_stream_response, stream_proxy_registered
            if message["type"] == "http.response.start":
                response_status = message.get("status", 0)
                response_headers = {k.decode(): v.decode() for k, v in message.get("headers", [])}
                response_started = True
                elapsed_ms = int((_lg_time.monotonic() - t0) * 1000)
                ct = response_headers.get("content-type", "")
                is_stream = "text/event-stream" in ct
                is_stream_response = is_stream
                print(f"[LG-ROUTE] <<< {method} {path} -> {response_status} in {elapsed_ms}ms ct={ct[:50]} stream={is_stream}", file=sys.stderr, flush=True)
                logger.info("[LG-ROUTE] <<< %s %s -> %s in %sms ct=%s stream=%s", method, path, response_status, elapsed_ms, ct[:50], is_stream)

                if is_stream and lg_thread_id and "/runs/" in path and "stream" in path:
                    try:
                        from app.gateway.routers.langgraph_proxy import _touch_session_run_started

                        _touch_session_run_started(lg_thread_id, run_id=lg_run_id)
                        stream_proxy_registered = True
                    except Exception:
                        logger.debug(
                            "active stream register failed thread=%s",
                            lg_thread_id,
                            exc_info=True,
                        )

                # --- Step 2: gateway_upstream_ready (SSE response started) ---
                if is_stream and lg_thread_id:
                    try:
                        from evoflow.observability.run_latency_trace import write_run_latency_event as _rl_write

                        now_ms = int(_lg_time.time() * 1000)
                        evt = {
                            "gateway_upstream_ready_ms": now_ms,
                            "upstream_status": response_status,
                        }
                        if user_input_ts_ms is not None:
                            evt["user_input_ts_ms"] = user_input_ts_ms
                        _rl_write(lg_thread_id, "gateway_upstream_ready", evt)
                        # Record for Step 2.5 delta
                        _gs_upstream_ready_ms = now_ms
                    except Exception:
                        pass

                await _safe_send(message)
            elif message["type"] == "http.response.body":
                more = message.get("more_body", False)
                raw_body = message.get("body", b"")
                # Mirror persistence: background writer when stream-resume header is set.
                if ui_transform is None and not mirror_stream_resume and is_stream_response and lg_thread_id and raw_body and "/runs/" in path and "stream" in path:
                    try:
                        from app.gateway.streaming.stream_mirror import enqueue_wire_chunk_sync

                        enqueue_wire_chunk_sync(lg_thread_id, raw_body, run_id=lg_run_id)
                    except Exception:
                        pass
                # Stream trace: log gateway SSE chunk
                if is_stream_response and lg_thread_id and raw_body:
                    try:
                        from evoflow.debug.stream_trace import stream_trace as _get_stream_trace
                        _st = _get_stream_trace(str(lg_thread_id))
                        if _st.is_enabled:
                            _st.log_gateway_chunk(raw_body)
                    except Exception as _e:
                        print(f"[STREAM_TRACE_DEBUG] gateway chunk log failed: {_e!r}", file=sys.stderr, flush=True)
                if not body_logged:
                    body_logged = True
                    chunk_preview = ""
                    raw = message.get("body", b"")
                    if raw:
                        text = raw[:120].decode("utf-8", errors="replace")
                        chunk_preview = f" first={text!r}"
                    print(f"[LG-ROUTE] ~body~ {method} {path} more={more}{chunk_preview}", file=sys.stderr, flush=True)

                    # --- Step 4: gateway_first_token (first SSE data chunk) ---
                    if lg_thread_id:
                        try:
                            from evoflow.observability.run_latency_trace import write_run_latency_event as _rl_write

                            now_ms = int(_lg_time.time() * 1000)
                            evt = {"gateway_first_token_ts_ms": now_ms}
                            if user_input_ts_ms is not None:
                                evt["user_input_ts_ms"] = user_input_ts_ms
                            _rl_write(lg_thread_id, "gateway_first_token", evt)
                            # Step 2.5: show queue/processing wait time (Step 4 - Step 2)
                            if _gs_upstream_ready_ms is not None:
                                gap_ms = now_ms - _gs_upstream_ready_ms
                                total_ms = now_ms - t0_wall_ms
                                print(f"[LG-ROUTE] ⏱ Step2→Step4 gap={gap_ms}ms total={total_ms}ms", file=sys.stderr, flush=True)
                                _rl_write(
                                    lg_thread_id,
                                    "gateway_upstream_processing",
                                    {
                                        "gateway_upstream_processing_ms": now_ms,
                                        "user_input_ts_ms": _gs_upstream_ready_ms,
                                    },
                                )
                        except Exception:
                            pass
                elif not more and lg_thread_id:
                    # --- Step 6: gateway_stream_end (SSE stream finished) ---
                    # Stream trace: log gateway stream end
                    try:
                        from evoflow.debug.stream_trace import stream_trace as _get_stream_trace
                        _st = _get_stream_trace(str(lg_thread_id))
                        if _st.is_enabled:
                            _st.log_stream_end({"duration_ms": int((_lg_time.monotonic() - t0) * 1000)})
                    except Exception:
                        pass

                    try:
                        from evoflow.observability.run_latency_trace import write_run_latency_event as _rl_write

                        now_ms = int(_lg_time.time() * 1000)
                        evt = {"gateway_stream_end_ms": now_ms}
                        if user_input_ts_ms is not None:
                            evt["user_input_ts_ms"] = user_input_ts_ms
                        _rl_write(lg_thread_id, "gateway_stream_end", evt)
                    except Exception:
                        pass
                    try:
                        from evoflow.observability.thread_run_queue_log import (
                            log_thread_run_queue,
                        )

                        _dur_ms = int((_lg_time.monotonic() - t0) * 1000)
                        log_thread_run_queue(
                            "gateway_stream_end",
                            level=logging.WARNING if _dur_ms >= 30_000 else logging.INFO,
                            thread_id=lg_thread_id or "",
                            duration_ms=_dur_ms,
                            client_stream_resume=bool(mirror_stream_resume),
                            note=("if stuck on 准备中 with no lg_queue_claim above, prior run likely held the thread (enqueue HOL)" if _dur_ms >= 5_000 else None),
                        )
                    except Exception:
                        pass
                    try:
                        from evoflow.observability.run_latency_trace import clear_live_progress

                        clear_live_progress(lg_thread_id)
                    except Exception:
                        pass
                    if is_stream_response and not mirror_stream_resume:
                        try:
                            from app.gateway.streaming.stream_mirror import shrink_mirror_for_thread

                            shrink_mirror_for_thread(lg_thread_id)
                        except Exception:
                            pass
                    if stream_proxy_registered and lg_thread_id:
                        try:
                            from app.gateway.routers.langgraph_proxy import unregister_active_stream_proxy

                            unregister_active_stream_proxy(lg_thread_id)
                            stream_proxy_registered = False
                        except Exception:
                            logger.debug(
                                "active stream unregister failed thread=%s",
                                lg_thread_id,
                                exc_info=True,
                            )

                if not more:
                    _record_langgraph_obs(
                        stream_status="completed" if is_stream_response else None,
                    )

                await _safe_send(message)

        async def _dispatch_send(message):
            nonlocal ui_transform
            if ui_transform is not None:
                if message.get("type") == "http.response.start":
                    hdrs = {k.decode("latin-1"): v.decode("latin-1") for k, v in message.get("headers", [])}
                    ct = str(hdrs.get("content-type") or "")
                    status = int(message.get("status") or 200)
                    is_ui_sse_stream = method == "POST" and "/runs/stream" in path
                    if status >= 400 or (not is_ui_sse_stream and "text/event-stream" not in ct.lower()):
                        print(
                            f"[LG-ROUTE] ui_sse transform=OFF passthrough status={status} ct={ct!r}",
                            file=sys.stderr,
                            flush=True,
                        )
                        ui_transform = None
                        await _logging_send(message)
                        return
                if ui_transform is not None:
                    async for out_msg in ui_transform.process_asgi_message(message):
                        await _logging_send(out_msg)
                    return
            await _logging_send(message)

        # Heartbeat: report waiting state on stderr every 10s
        heartbeat_task = None

        def _read_progress(tid: str | None) -> str:
            if not tid:
                return ""
            try:
                from evoflow.observability.run_latency_trace import get_live_progress

                p = get_live_progress(tid)
                return f" [{p}]" if p else ""
            except Exception:
                return ""

        async def _heartbeat():
            try:
                while True:
                    await asyncio.sleep(2)
                    elapsed_s = int(_lg_time.monotonic() - t0)
                    if not response_started:
                        progress = _read_progress(_gs_thread_id)
                        print(f"[LG-ROUTE] ...等待 LangGraph 接受请求 ({elapsed_s}s){progress}", file=sys.stderr, flush=True)
                    elif not body_logged:
                        progress = _read_progress(_gs_thread_id)
                        print(f"[LG-ROUTE] ...SSE 已开启,等待第一个 token ({elapsed_s}s){progress}", file=sys.stderr, flush=True)
                    else:
                        break
            except asyncio.CancelledError:
                pass

        # --- Step 1.5: gateway_pre_dispatch (after body captured, before calling LangGraph) ---
        if method == "POST" and lg_thread_id:
            try:
                from evoflow.observability.run_latency_trace import write_run_latency_event as _rl_write

                _rl_write(
                    lg_thread_id,
                    "gateway_pre_dispatch",
                    {
                        "gateway_pre_dispatch_ms": int(_lg_time.time() * 1000),
                        "user_input_ts_ms": user_input_ts_ms,
                    },
                )
            except Exception:
                pass

        # Optional emergency only (EVOFLOW_CHAT_PREEMPT_PROACTIVE=1). Default:
        # multi-session — never cancel other threads for chat.
        if method == "POST" and lg_thread_id and "/runs/" in path and "stream" in path:
            try:
                from app.gateway.interactive_run_preempt import (
                    chat_preempt_proactive_enabled,
                    preempt_background_runs_for_chat,
                )

                if chat_preempt_proactive_enabled():
                    await asyncio.wait_for(
                        preempt_background_runs_for_chat(
                            chat_thread_id=lg_thread_id,
                            reason="chat_runs_stream",
                        ),
                        timeout=3.0,
                    )
            except Exception:
                logger.debug("interactive preempt before chat stream failed", exc_info=True)

        is_post_run_stream = method == "POST" and lg_thread_id and "/runs/" in path and "stream" in path

        upstream_task: asyncio.Task[None] | None = None
        # === H3-B-1: 404 thread-missing transparent retry ============================
        # 当 LangGraph 返回 404 'Thread or assistant not found'（通常由进程重启、
        # in-memory store 清空导致）时，gateway 中间件主动调用
        # ``ensure_session_thread(force_recreate=True)`` 重建线程，然后用新
        # thread_id 透明重发上游请求；客户端无感，避免前端多次重试（原先路径下
        # 一次发送会触发 2–3 次 404 + 重新建连）。
        _retried_with_new_thread = False
        captured_start: dict | None = None
        captured_body_chunks: list[bytes] = []
        thread_missing_detected = False

        async def _recover_thread_and_retry() -> bool:
            """Try to recreate a fresh LangGraph thread and resend upstream request.

            Returns True when a successful re-dispatch completed (or was attempted);
            False when recovery was skipped (no session_key / recreate failed).
            The function absorbs the captured first-error messages and never
            forwards them to the client.
            """
            nonlocal _retried_with_new_thread, lg_thread_id, lg_run_id, ui_transform
            if _retried_with_new_thread:
                return False
            _retried_with_new_thread = True
            if not lg_thread_id:
                return False
            # Extract session_key from body (context.session_key / config.configurable.session_key).
            sk = ""
            if body_chunks:
                try:
                    parsed = json.loads(b"".join(body_chunks))
                    if isinstance(parsed, dict):
                        ctx = parsed.get("context") or {}
                        if isinstance(ctx, dict):
                            sk = str(ctx.get("session_key") or ctx.get("sessionKey") or "").strip()
                        if not sk:
                            cfg = parsed.get("config") or {}
                            if isinstance(cfg, dict):
                                cg = cfg.get("configurable") or {}
                                if isinstance(cg, dict):
                                    sk = str(cg.get("session_key") or cg.get("sessionKey") or "").strip()
                except Exception:
                    logger.debug(
                        "404 fallback: parse body for session_key error",
                        exc_info=True,
                    )
            if not sk:
                logger.warning(
                    "[LG-ROUTE] 404 thread-missing fallback skipped: no session_key in body thread=%s",
                    lg_thread_id,
                )
                return False
            try:
                from evoflow.persistence import chat_session_service as chat_svc

                new_thread_id = await chat_svc.ensure_session_thread(sk, force_recreate=True)
            except Exception as e:
                logger.warning(
                    "[LG-ROUTE] 404 thread-missing fallback: ensure_session_thread failed sk=%s: %s",
                    sk,
                    e,
                    exc_info=True,
                )
                return False
            new_thread_id = str(new_thread_id or "").strip()
            if not new_thread_id or new_thread_id == lg_thread_id:
                logger.warning(
                    "[LG-ROUTE] 404 thread-missing fallback: ensure_session_thread returned same/empty thread sk=%s old=%s new=%s",
                    sk,
                    lg_thread_id,
                    new_thread_id,
                )
                return False
            # Rewrite body: replace thread_id occurrences (top-level + nested +
            # context.thread_id,run body 的三种携带位置都要改,否则重发仍指旧线程)。
            new_body_bytes = b""
            try:
                parsed = json.loads(b"".join(body_chunks))
                if isinstance(parsed, dict):
                    parsed["thread_id"] = new_thread_id
                    cfg = parsed.get("config")
                    if isinstance(cfg, dict):
                        cg = cfg.get("configurable")
                        if isinstance(cg, dict) and isinstance(cg.get("thread_id"), str):
                            cg["thread_id"] = new_thread_id
                    ctx = parsed.get("context")
                    if isinstance(ctx, dict) and isinstance(ctx.get("thread_id"), str):
                        ctx["thread_id"] = new_thread_id
                    new_body_bytes = json.dumps(parsed, ensure_ascii=False).encode("utf-8")
            except Exception:
                logger.warning(
                    "[LG-ROUTE] 404 fallback: body rewrite failed, will use raw bytes",
                    exc_info=True,
                )
                new_body_bytes = b"".join(body_chunks)
            # 顺序 bug(2026-11-15 实锤):此前先把 lg_thread_id 改写成 new_thread_id
            # 再做 replace——拿新 id 在旧路径里找,替换必然不生效,重发永远打到
            # 旧死线程 404,透明自愈从未成功过。必须用 old_tid 做搜索串。
            old_path_tid = str(lg_thread_id)
            new_path = path.replace(f"/threads/{old_path_tid}/", f"/threads/{new_thread_id}/", 1)
            if new_path == path:
                logger.warning(
                    "[LG-ROUTE] 404 fallback: path rewrite no-op old=%s (path=%s)",
                    old_path_tid,
                    path,
                )
            new_scope = dict(scope)
            new_scope["path"] = new_path
            new_headers = []
            for k, v in scope.get("headers") or []:
                kl = k.decode("latin-1").lower()
                if kl in ("content-length",):
                    new_headers.append((k, str(len(new_body_bytes)).encode("latin-1")))
                else:
                    new_headers.append((k, v))
            if not any(k.decode("latin-1").lower() == "content-length" for k, _ in new_headers):
                new_headers.append((b"content-length", str(len(new_body_bytes)).encode("latin-1")))
            new_scope["headers"] = new_headers

            # Build a fresh replay receive for the new upstream call.
            import collections as _recover_collections

            _recover_replay = _recover_collections.deque()
            _recover_replay.append({"type": "http.request", "body": new_body_bytes, "more_body": False})

            async def _recover_receive() -> dict:
                if _recover_replay:
                    return _recover_replay.popleft()
                return await _orig_receive()

            old_tid = lg_thread_id
            lg_thread_id = new_thread_id
            lg_run_id = None  # run_id will be re-extracted from new response
            # Remap 后立刻 force-rehydrate：否则重发 stream 先 note_user_input
            # 种 1–2 行，FE subscribe hydrate 跳过 → 历史整页消失。
            try:
                from app.gateway.v4.hydration import rehydrate_after_thread_remint

                loaded = await asyncio.to_thread(
                    rehydrate_after_thread_remint, new_thread_id
                )
                logger.info(
                    "[LG-ROUTE] 404 remint v4 rehydrate old=%s new=%s rows=%s sk=%s",
                    old_tid,
                    new_thread_id,
                    loaded,
                    sk,
                )
            except Exception:
                logger.warning(
                    "[LG-ROUTE] 404 remint v4 rehydrate failed new=%s sk=%s",
                    new_thread_id,
                    sk,
                    exc_info=True,
                )
            # Re-bind ui_transform to the new thread_id so SSE frames and mirror
            # bookkeeping use the rebound thread, not the stale one.
            if ui_transform is not None:
                try:
                    from app.gateway.streaming.session_stream_inject import (
                        end_thread_inject,
                    )
                    end_thread_inject(old_tid)
                except Exception:
                    logger.debug(
                        "404 fallback: end_thread_inject(old) failed",
                        exc_info=True,
                    )
                try:
                    setattr(ui_transform, "thread_id", new_thread_id)
                    normalizer = getattr(ui_transform, "normalizer", None)
                    if normalizer is not None:
                        setattr(normalizer, "thread_id", new_thread_id)
                        # 【self-evolution-bot · 2026-11-27 · 第139轮 · 模型:deepseek-v4-1-flash-261017】
                        # 上面那个 setattr 只改了类属性，AG-UI 编码器真正读的是
                        # ``_state.thread_id``（独立 dataclass 字段）→ 改了等于没改，
                        # 镜像继续往旧投影写。现网取证：旧 tid feed_events 3060 条、
                        # 新 tid 0 条，本轮流式行在用户屏幕上永不出现，轮尾 catchup
                        # 一次性灌进来 = 用户说的「流式没返回、过一会突然整段显示」。
                        rebind = getattr(normalizer, "rebind_thread", None)
                        if callable(rebind):
                            rebind(new_thread_id)
                except Exception:
                    logger.debug(
                        "404 fallback: re-bind ui_transform thread_id failed",
                        exc_info=True,
                    )
                # 镜像 per-thread 状态机跟到新 tid，否则本轮进度留在旧投影。
                try:
                    from app.gateway.v4.agui_mirror import mirror_remap_thread

                    remapped = mirror_remap_thread(old_tid, new_thread_id)
                    logger.info(
                        "[LG-ROUTE] 404 remint mirror remap old=%s new=%s cleared_row_ids=%s",
                        old_tid,
                        new_thread_id,
                        remapped,
                    )
                except Exception:
                    logger.warning(
                        "[LG-ROUTE] 404 remint mirror remap failed old=%s new=%s",
                        old_tid,
                        new_thread_id,
                        exc_info=True,
                    )
                try:
                    from app.gateway.streaming.session_stream_inject import (
                        begin_thread_inject,
                    )
                    begin_thread_inject(new_thread_id)
                except Exception:
                    logger.debug(
                        "404 fallback: begin_thread_inject(new) failed",
                        exc_info=True,
                    )

            # Tell downstream the new thread_id (response header).
            new_headers_extra: list[tuple[bytes, bytes]] = [
                (b"x-evoflow-new-thread-id", new_thread_id.encode("latin-1")),
                (b"x-evoflow-old-thread-id", old_tid.encode("latin-1")),
            ]

            async def _recover_send(msg: dict) -> None:
                if msg.get("type") == "http.response.start":
                    hdrs = list(msg.get("headers") or [])
                    hdrs.extend(new_headers_extra)
                    msg = {**msg, "headers": hdrs}
                    # remint 调试:重发响应状态 + 实际路径,定位 404 穿透
                    logger.warning(
                        "[LG-ROUTE] 404 remint re-dispatch response status=%s path=%s root_path=%s",
                        msg.get("status"),
                        new_scope.get("path"),
                        new_scope.get("root_path"),
                    )
                await _dispatch_send(msg)

            logger.warning(
                "[LG-ROUTE] 404 remint re-dispatch begin new_path=%s root_path=%s body_bytes=%d",
                new_scope.get("path"),
                new_scope.get("root_path"),
                len(new_body_bytes),
            )

            print(
                f"[LG-ROUTE] 404 thread-missing fallback: rebuild thread old={old_tid} new={new_thread_id} sk={sk}",
                file=sys.stderr,
                flush=True,
            )
            logger.warning(
                "[LG-ROUTE] 404 thread-missing fallback: rebuild thread old=%s new=%s sk=%s",
                old_tid,
                new_thread_id,
                sk,
            )

            # Re-dispatch: 不走 self.app——remint 请求经 self.app 会在 langgraph
            # 路由之前被通用 404({"detail":"Not Found"})拦截,重建线程的 re-dispatch
            # 0 命中 langgraph 路由(2026-11-15 实锤:重发 0 条 access log)。改为
            # loopback HTTP 直连 langgraph 挂载点(与面板正常请求同一条路),SSE
            # 原样回传客户端。
            import httpx as _httpx

            _lg_base = ""
            try:
                from evoflow.langgraph_run_config import resolve_langgraph_base_url

                _lg_base = str(resolve_langgraph_base_url() or "").rstrip("/")
            except Exception:
                _lg_base = ""
            if not _lg_base:
                # 兜底:resolver 不可用时仍走原 self.app 重发
                await self.app(new_scope, _recover_receive, _recover_send)
                return True

            _qs = b""
            raw_qs = new_scope.get("query_string")
            if isinstance(raw_qs, bytes) and raw_qs:
                _qs = b"?" + raw_qs
            elif isinstance(raw_qs, str) and raw_qs:
                _qs = ("?" + raw_qs).encode("latin-1")
            # 双重前缀陷阱(2026-11-15 实锤):resolve_langgraph_base_url() 已含
            # /api/langgraph 挂载前缀,而 remint 的 scope path 同样带前缀——直接
            # 拼接会得到 /api/langgraph/api/langgraph/... → 通用 404。剥掉 path
            # 上的挂载前缀再拼。
            _p = str(new_scope.get("path") or "")
            _mount = "/api/langgraph"
            if _p.startswith(_mount + "/"):
                _p = _p[len(_mount):]
            _target = _lg_base + _p + _qs.decode("latin-1", errors="replace")
            _upstream_headers = [
                (k, v)
                for k, v in (new_scope.get("headers") or [])
                if k.decode("latin-1").lower()
                not in ("host", "content-length", "connection", "transfer-encoding")
            ]

            async def _redispatch_via_http() -> None:
                async with _httpx.AsyncClient(timeout=_httpx.Timeout(600.0)) as _hc:
                    async with _hc.stream(
                        "POST",
                        _target,
                        content=new_body_bytes,
                        headers=_upstream_headers,
                    ) as _up:
                        logger.warning(
                            "[LG-ROUTE] 404 remint loopback re-dispatch status=%s target=%s",
                            _up.status_code,
                            _target,
                        )
                        await _recover_send(
                            {
                                "type": "http.response.start",
                                "status": _up.status_code,
                                "headers": [
                                    (b"content-type", b"text/event-stream; charset=utf-8"),
                                    # 手工响应绕过外层 CORSMiddleware，必须自带 CORS 头
                                    # （缺了会被 WebView2 CORS 校验拒收 → Failed to fetch）
                                    *_remint_cors_headers(new_scope),
                                ],
                            }
                        )
                        async for _chunk in _up.aiter_bytes():
                            if not _chunk:
                                continue
                            await _recover_send(
                                {"type": "http.response.body", "body": _chunk, "more_body": True}
                            )
                        await _recover_send(
                            {"type": "http.response.body", "body": b"", "more_body": False}
                        )

            try:
                await _redispatch_via_http()
            except Exception:
                logger.warning(
                    "[LG-ROUTE] 404 remint loopback re-dispatch failed new=%s",
                    new_thread_id,
                    exc_info=True,
                )
                raise
            return True

        async def _capturing_dispatch_send(msg: dict) -> None:
            """Wrap _dispatch_send to absorb a 404 Thread-or-assistant-not-found response.

            Captured 404 messages are stored locally (no forward to client). When
            thread_missing_detected becomes True and recovery succeeds, the client
            never sees the 404.
            """
            nonlocal captured_start, thread_missing_detected
            if msg.get("type") == "http.response.start":
                try:
                    status = int(msg.get("status") or 0)
                except Exception:
                    status = 0
                if (
                    status == 404
                    and not thread_missing_detected
                    and not _retried_with_new_thread
                    and is_post_run_stream
                ):
                    captured_start = msg
                    return
            elif msg.get("type") == "http.response.body":
                if captured_start is not None and not thread_missing_detected:
                    captured_body_chunks.append(msg.get("body") or b"")
                    if not msg.get("more_body", False):
                        body_text = b"".join(captured_body_chunks).decode("utf-8", errors="replace")
                        low = body_text.lower()
                        # 两种 404 文本都要认:
                        # - "Thread or assistant not found"(graph/assistant 缺失)
                        # - "Thread with ID ... not found"(in-memory 线程库随网关
                        #   进程重启清空——重启后旧会话发送的实际形态,2026-11-15
                        #   E2E 实锤)。漏认第二种会让重启后所有旧会话的发送 404
                        #   透传,用户消息石沉大海。
                        if (
                            "thread or assistant not found" in low
                            or "not found" in low
                        ):
                            thread_missing_detected = True
                            return
                    return
            await _dispatch_send(msg)

        async def _forward_captured_404_to_client() -> None:
            """Forward the captured 404 to the client (recovery fallback path)."""
            if captured_start is not None:
                await _safe_send(captured_start)
            for chunk in captured_body_chunks:
                await _safe_send(
                    {"type": "http.response.body", "body": chunk, "more_body": True}
                )
            await _safe_send(
                {"type": "http.response.body", "body": b"", "more_body": False}
            )

        try:
            heartbeat_task = asyncio.create_task(_heartbeat())
            if middle_layer is not None:
                from app.gateway.streaming.stream_middle_layer import pump_post_through_middle_layer

                await pump_post_through_middle_layer(
                    layer=middle_layer,
                    lg_app=self.app,
                    scope=scope,
                    request_body=b"".join(body_chunks) if body_chunks else b"",
                    deliver_asgi=_logging_send,
                    client_gone=lambda: client_gone,
                )
            else:
                if is_post_run_stream:
                    upstream_task = asyncio.create_task(
                        self.app(scope, receive, _capturing_dispatch_send)
                    )
                else:
                    upstream_task = asyncio.create_task(self.app(scope, receive, _dispatch_send))
                await upstream_task

                if thread_missing_detected and not _retried_with_new_thread and not client_gone:
                    try:
                        ok = await _recover_thread_and_retry()
                        if not ok:
                            await _forward_captured_404_to_client()
                    except Exception:
                        logger.debug(
                            "404 fallback: recovery raised after first dispatch",
                            exc_info=True,
                        )
                        try:
                            await _forward_captured_404_to_client()
                        except Exception:
                            logger.debug(
                                "404 fallback forward captured 404 failed",
                                exc_info=True,
                            )
                        raise
        except asyncio.CancelledError:
            client_gone = True
            if middle_layer is None:
                await _drain_upstream_for_mirror(upstream_task)
                await _launch_background_mirror_fallback_if_needed(upstream_task)
            return
        except Exception as e:
            elapsed_ms = int((_lg_time.monotonic() - t0) * 1000)
            print(f"[LG-ROUTE] !!! {method} {path} EXCEPTION after {elapsed_ms}ms: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
            logger.error("[LG-ROUTE] !!! %s %s EXCEPTION after %sms: %s: %s", method, path, elapsed_ms, type(e).__name__, e)
            raise
        finally:
            is_post_run_stream = method == "POST" and lg_thread_id and "/runs/" in path and "stream" in path
            should_launch_bg = False
            launch_reason = ""
            if mirror_stream_resume and is_post_run_stream and not mirror_tail_launched and middle_layer is None:
                if client_gone:
                    should_launch_bg = True
                    launch_reason = "client_gone"
                elif lg_thread_id:
                    try:
                        from app.gateway.streaming.stream_mirror_background import is_run_still_active

                        still = await is_run_still_active(
                            thread_id=lg_thread_id,
                            run_id=_resolved_mirror_run_id(),
                        )
                        if still:
                            should_launch_bg = True
                            launch_reason = "post_stream_ended_run_still_active"
                    except Exception:
                        logger.debug(
                            "mirror finally probe failed thread=%s",
                            lg_thread_id,
                            exc_info=True,
                        )
            if should_launch_bg:
                _launch_background_mirror_if_needed(reason=launch_reason)
            elif mirror_stream_resume and is_post_run_stream:
                pass
            if ui_transform is not None and lg_thread_id:
                try:
                    async for out_msg in ui_transform.close_stream():
                        await _logging_send(out_msg)
                except Exception:
                    logger.debug(
                        "post stream ui transform close failed thread=%s",
                        lg_thread_id,
                        exc_info=True,
                    )
                try:
                    from app.gateway.streaming.session_stream_inject import end_thread_inject

                    end_thread_inject(lg_thread_id)
                except Exception:
                    logger.debug(
                        "post stream inject end failed thread=%s",
                        lg_thread_id,
                        exc_info=True,
                    )
            if stream_proxy_registered and lg_thread_id and middle_layer is None:
                try:
                    from app.gateway.routers.langgraph_proxy import unregister_active_stream_proxy

                    unregister_active_stream_proxy(lg_thread_id)
                except Exception:
                    logger.debug(
                        "active stream unregister failed in finally thread=%s",
                        lg_thread_id,
                        exc_info=True,
                    )
            if heartbeat_task:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass
            if not obs_logged and response_started:
                _record_langgraph_obs(
                    stream_status="cancelled" if client_gone and is_stream_response else None,
                )

        if not response_started:
            elapsed_ms = int((_lg_time.monotonic() - t0) * 1000)
            print(f"[LG-ROUTE] !!! {method} {path} NO RESPONSE sent in {elapsed_ms}ms (handler returned without sending any response)", file=sys.stderr, flush=True)
            logger.warning("[LG-ROUTE] !!! %s %s NO RESPONSE in %sms", method, path, elapsed_ms)


def install_langgraph_route_logger(app: FastAPI) -> None:
    """Register LangGraph route logger (must run before uvicorn startup)."""
    app.add_middleware(LangGraphRouteLoggerMiddleware)
