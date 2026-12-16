"""Register application-layer adapters into the kernel runtime ports.

This is the **only** sanctioned bridge from ``evoflow`` back to ``app``
(backend/ARCHITECTURE.md, rule R1). It runs once during Gateway startup,
before any router mounts, so every ``evoflow.runtime.ports`` accessor resolves
to the real Gateway implementation.

External LangGraph processes / CLI / harness tests never import this module,
so the ports stay in their no-op / None degradation — exactly like the legacy
``try: from app... except ImportError`` blocks this replaces.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger(__name__)

_registered = False


def register_runtime_adapters() -> None:
    """Install every app-layer adapter into ``evoflow.runtime.ports`` (idempotent)."""
    global _registered
    if _registered:
        return
    _registered = True

    from evoflow.runtime import ports

    # ── events: SSE broadcaster ─────────────────────────────────────────
    try:
        from app.gateway.routers import events as _ev

        broadcaster_obj = getattr(_ev, "broadcaster", None)
        broadcaster_cls = getattr(_ev, "EventBroadcaster", None)
        ports.register("events.broadcaster", broadcaster_obj)
        if broadcaster_cls is not None:
            ports.register("events.broadcaster_cls", broadcaster_cls)
    except Exception:
        logger.debug("register events failed", exc_info=True)

    # ── stream inject queue ─────────────────────────────────────────────
    try:
        from app.gateway.streaming import session_stream_inject as _sji

        ports.register("stream_inject.schedule_evf_frame", _sji.schedule_inject_evf_frame)
        ports.register("stream_inject.inject_langgraph_custom", _sji.inject_langgraph_custom)
        ports.register("stream_inject.has_pending_collab_subtasks", _sji._has_pending_collab_subtasks)
    except Exception:
        logger.debug("register stream_inject failed", exc_info=True)

    # ── middle layer ────────────────────────────────────────────────────
    try:
        from app.gateway.streaming import stream_middle_layer as _sml

        ports.register("middle_layer.covers_thread", _sml.middle_layer_covers_thread)
        ports.register("middle_layer.get_active", _sml.get_active_middle_layer)
        ports.register("middle_layer.resume_tool_approval", _sml.resume_middle_layer_tool_approval)
    except Exception:
        logger.debug("register middle_layer failed", exc_info=True)

    # ── langgraph proxy / snapshot / defer ──────────────────────────────
    try:
        from app.gateway.routers import langgraph_proxy as _lgp

        ports.register("proxy.asgi_stream_active", lambda tid: str(tid or "").strip() in _lgp._active_stream_proxies)
        ports.register("proxy.active_stream_proxies", lambda: _lgp._active_stream_proxies)
        ports.register("proxy.unregister_active_stream_proxy", _lgp.unregister_active_stream_proxy)
        ports.register("proxy.touch_session_run_started", _lgp._touch_session_run_started)
    except Exception:
        logger.debug("register langgraph_proxy failed", exc_info=True)

    try:
        from app.gateway.streaming import live_run_snapshot as _lrs

        ports.register("snapshot.clear_gateway_live_snapshot", _lrs.clear_gateway_live_snapshot)
    except Exception:
        logger.debug("register live_run_snapshot failed", exc_info=True)

    try:
        from app.gateway.streaming import post_stream_ui_normalize as _psui

        ports.register("defer.thread_in_tool_approval_pause", _psui.thread_in_tool_approval_pause)
        ports.register("defer.should_defer_run_finished", _psui._should_defer_run_finished)
    except Exception:
        logger.debug("register post_stream_ui_normalize failed", exc_info=True)

    # ── run status reconcile ────────────────────────────────────────────
    try:
        from app.gateway import run_status_reconcile as _rsr

        ports.register("reconcile.invalidate_runs_probe_cache", _rsr.invalidate_runs_probe_cache)
        ports.register("reconcile.invalidate_active_sessions_cache", _rsr._invalidate_active_sessions_cache)
        ports.register("reconcile.is_thread_run_active", _rsr.is_thread_run_active)
    except Exception:
        logger.debug("register run_status_reconcile failed", exc_info=True)

    # ── stream mirror + model bridge + normalizer + background worker ────
    try:
        from app.gateway.streaming import stream_mirror as _sm

        ports.register("mirror.enqueue_wire_text", _sm.enqueue_wire_text)
        ports.register("mirror.stream_mirror_writes_enabled", _sm.stream_mirror_writes_enabled)
    except Exception:
        logger.debug("register stream_mirror failed", exc_info=True)

    try:
        from app.gateway.streaming import stream_mirror_model_bridge as _smb

        ports.register("mirror.set_model_ctx", _smb.set_mirror_model_ctx)
        ports.register("mirror.clear_model_ctx", _smb.clear_mirror_model_ctx)
        ports.register("mirror.token_callback_cls", _smb.MirrorStreamTokenCallback)
    except Exception:
        logger.debug("register stream_mirror_model_bridge failed", exc_info=True)

    try:
        from app.gateway import sse_ui_normalize as _sui

        ports.register("stream.ui_normalizer_cls", _sui.UiStreamNormalizer)
    except Exception:
        logger.debug("register sse_ui_normalize failed", exc_info=True)

    try:
        from app.gateway.streaming import background_worker as _bw

        ports.register("stream.background_worker_cls", _bw.StreamBackgroundWorker)
    except Exception:
        logger.debug("register background_worker failed", exc_info=True)

    try:
        from app.gateway.streaming.kb_citations_publisher import publish_kb_citations

        ports.register("kb_citations.publish", publish_kb_citations)
    except Exception:
        logger.debug("register kb_citations_publisher failed", exc_info=True)

    # ── v4 conversation / AG-UI mirror ──────────────────────────────────
    try:
        from app.gateway.v4.agui_mirror import mirror_seal_user_stop as _seal_stop

        ports.register("v4.mirror_seal_user_stop", _seal_stop)
    except Exception:
        logger.debug("register v4.mirror_seal_user_stop failed", exc_info=True)

    try:
        from app.gateway.v4.conversation import HUB as _v4_hub

        ports.register("v4.upsert_workflow_run_from_task", _v4_hub.upsert_workflow_run_from_task)
    except Exception:
        logger.debug("register v4.upsert_workflow_run_from_task failed", exc_info=True)

    # ── channels + push routing + feishu ────────────────────────────────
    try:
        from app.channels.service import get_channel_service

        ports.register("channels.service", get_channel_service)
    except Exception:
        logger.debug("register channels.service failed", exc_info=True)

    try:
        from app.channels.service import registry_channel_status, start_channel_service

        def _start_channel_service_sync():
            """Run the async ``start_channel_service()`` from sync context.

            Mirrors ``platform_handlers._run_coro_sync``: if already on a loop
            (e.g. platform tool invoked from async gateway code), hop to a
            worker thread with its own loop instead of deadlocking.
            """
            coro = start_channel_service()
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return asyncio.run(coro)
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                return pool.submit(asyncio.run, coro).result(timeout=120)

        ports.register("channels.start_service", _start_channel_service_sync)
        ports.register("channels.registry_channel_status", registry_channel_status)
    except Exception:
        logger.debug("register channels.start/registry_status failed", exc_info=True)

    try:
        from app.gateway.channel_result_push import (
            list_my_push_routes,
            list_push_targets,
            push_automation_run_terminal,
            push_to_chosen_target,
            push_to_inbound_origin,
            route_allowed_for_agent,
        )

        ports.register("channels.list_push_targets", list_push_targets)
        ports.register("channels.list_my_push_routes", list_my_push_routes)
        ports.register("channels.push_to_inbound_origin", push_to_inbound_origin)
        ports.register("channels.push_to_chosen_target", push_to_chosen_target)
        ports.register("channels.route_allowed_for_agent", route_allowed_for_agent)
        ports.register("channels.push_automation_run_terminal", push_automation_run_terminal)
    except Exception:
        logger.debug("register channels.list_push_targets failed", exc_info=True)

    try:
        from app.channels.weixin_registration import get_weixin_registration_client

        # Resolved singleton client (same rationale as the feishu/wecom ones).
        ports.register("channels.weixin_registration_client", get_weixin_registration_client())
    except Exception:
        logger.debug("register channels.weixin_registration_client failed", exc_info=True)

    try:
        from app.channels.weixin_setup import save_weixin_credentials
        from app.channels.wecom_setup import save_wecom_credentials

        ports.register("channels.weixin_setup_save", save_weixin_credentials)
        ports.register("channels.wecom_setup_save", save_wecom_credentials)
    except Exception:
        logger.debug("register channels setup saves failed", exc_info=True)

    try:
        from app.gateway.channel_result_push import resolve_push_target

        ports.register("channels.resolve_push_target", resolve_push_target)
    except Exception:
        logger.debug("register channels.resolve_push_target failed", exc_info=True)

    try:
        from app.channels.feishu_registration import get_registration_client

        # Register the *resolved* singleton client (not the factory function).
        # The router calls `client.get_session(...)` directly, so storing the
        # factory here causes an `AttributeError: 'function' object has no
        # attribute 'get_session'` at request time.
        ports.register("channels.feishu_registration_client", get_registration_client())
    except Exception:
        logger.debug("register channels.feishu_registration_client failed", exc_info=True)

    try:
        from app.channels.wecom_registration import get_wecom_registration_client

        ports.register("channels.wecom_registration_client", get_wecom_registration_client())
    except Exception:
        logger.debug("register channels.wecom_registration_client failed", exc_info=True)

    try:
        from app.channels.dingtalk_registration import get_dingtalk_registration_client

        ports.register("channels.dingtalk_registration_client", get_dingtalk_registration_client())
    except Exception:
        logger.debug("register channels.dingtalk_registration_client failed", exc_info=True)

    try:
        from app.channels.feishu_stream_bridge import get_feishu_stream_bridge

        ports.register("channels.feishu_stream_bridge", get_feishu_stream_bridge)
    except Exception:
        logger.debug("register channels.feishu_stream_bridge failed", exc_info=True)

    try:
        from app.channels import feishu_automation_learned_chat as _flc

        ports.register("channels.feishu_learned_account_id", _flc.read_learned_feishu_automation_account_id)
        ports.register("channels.feishu_learned_chat_id", _flc.read_learned_feishu_automation_chat_id)
    except Exception:
        logger.debug("register feishu_automation_learned_chat failed", exc_info=True)

    # ── speech ──────────────────────────────────────────────────────────
    try:
        from app.gateway.speech import volcengine_speech as _vs

        ports.register("speech.configured", _vs.speech_configured)
        ports.register("speech.streaming_asr_available", _vs.speech_streaming_asr_available)
        ports.register("speech.synthesize_v3", _vs.synthesize_speech_v3)
    except Exception:
        logger.debug("register speech failed", exc_info=True)

    # ── diagnostics / logs / automation / goal events / unattended ──────
    try:
        from app.gateway import hang_diagnostics as _hd

        ports.register("diagnostics.event_loop_lag_seconds", _hd.get_event_loop_lag_seconds)
        ports.register("diagnostics.listen_socket_broken", _hd.is_listen_socket_broken)
        ports.register("diagnostics.listen_socket_broken_detail", _hd.listen_socket_broken_detail)
        ports.register("diagnostics.event_loop_overloaded", _hd.is_event_loop_overloaded)
    except Exception:
        logger.debug("register hang_diagnostics failed", exc_info=True)

    try:
        def _gateway_ready_state() -> dict:
            from app.gateway import app as gateway_app_mod  # type: ignore

            app = getattr(gateway_app_mod, "app", None) or getattr(gateway_app_mod, "_app", None)
            state = getattr(app, "state", None) if app is not None else None
            if state is None:
                return {}
            out: dict = {
                "ready": bool(getattr(state, "startup_ready", False)),
                "phase": str(getattr(state, "startup_phase", "") or "") or None,
                "core_routers": bool(getattr(state, "routers_registered", False)),
                "extended_routers": bool(getattr(state, "extended_routers_registered", False)),
                "langgraph": bool(getattr(state, "langgraph_ready", False)),
            }
            err = getattr(state, "startup_error", None)
            if err:
                out["error"] = str(err)
            app_port = getattr(state, "app_server_port", None)
            if app_port:
                out["app_server_port"] = app_port
            return out

        ports.register("diagnostics.gateway_ready_state", _gateway_ready_state)
    except Exception:
        logger.debug("register diagnostics.gateway_ready_state failed", exc_info=True)

    try:
        from app.gateway.routers.observability import _build_runtime_status_payload

        ports.register("observability.build_runtime_status_payload", _build_runtime_status_payload)
    except Exception:
        logger.debug("register observability.build_runtime_status_payload failed", exc_info=True)

    try:
        from app.gateway import logging_setup as _ls

        ports.register("logs.resolve_gateway_logs_dir", _ls.resolve_gateway_logs_dir)
        ports.register("logs.prune_old_daily_logs", _ls.prune_old_daily_logs)
    except Exception:
        logger.debug("register logging_setup failed", exc_info=True)

    try:
        from app.gateway.automation_runner import _AUTOMATION_LANGGRAPH_OUTER_RULES

        ports.register("automation.outer_rules", _AUTOMATION_LANGGRAPH_OUTER_RULES)
    except Exception:
        logger.debug("register automation_runner outer rules failed", exc_info=True)

    try:
        from app.gateway.streaming.goal_stream_events import is_goal_active_for_session

        ports.register("goal.is_active_for_session", is_goal_active_for_session)
    except Exception:
        logger.debug("register goal_stream_events failed", exc_info=True)

    try:
        from app.gateway.unattended_task_pipeline import advance_unattended_task

        ports.register("unattended.advance_task", advance_unattended_task)
    except Exception:
        logger.debug("register unattended_task_pipeline failed", exc_info=True)

    # ── db thread pool (session_execution / async route offload) ────────
    try:
        from app.gateway.db_async import run_db as _run_db

        ports.register("db.run_db", _run_db)
    except Exception:
        logger.debug("register db.run_db failed", exc_info=True)
