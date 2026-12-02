"""Disable IM channels after permanent credential failures.

Wecom/Feishu already stop their WS loops on invalid secrets, but Gateway
restarts / multi-account starts still re-hit the same error and flood logs.
Persisting ``enabled=false`` stops the thrash until the user fixes credentials.
"""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_disabled_once: set[str] = set()


def disable_channel_after_permanent_auth_error(
    platform: str,
    *,
    detail: str = "",
) -> bool:
    """Persist *platform* as disabled. Idempotent per process; best-effort."""
    name = str(platform or "").strip().lower()
    if not name:
        return False
    with _lock:
        if name in _disabled_once:
            return False
        _disabled_once.add(name)

    try:
        from evoflow.persistence import config_repositories as cfg_repo

        docs = cfg_repo.get_all_channel_configs() or {}
        doc: dict[str, Any] = dict(docs.get(name) or {})
        doc["enabled"] = False
        cfg_repo.upsert_channel_config(name, doc)
        logger.error(
            "channel %s persisted enabled=false after permanent auth error: %s",
            name,
            (detail or "")[:180],
        )
    except Exception:
        logger.exception("failed to persist channel disable for %s", name)
        return False

    # Best-effort: stop live sockets if ChannelService is up on this loop.
    try:
        from app.channels.service import get_channel_service

        svc = get_channel_service()
        if svc is None:
            return True
        import asyncio

        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return True
        loop.create_task(svc.set_channel_enabled(name, False))
    except Exception:
        logger.debug("live channel stop after auth fail skipped for %s", name, exc_info=True)
    return True


def reset_auth_fail_disable_for_tests() -> None:
    with _lock:
        _disabled_once.clear()
