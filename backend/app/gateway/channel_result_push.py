"""Push task/goal completion summaries to a chosen IM channel target."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)

PUSH_CHANNELS = frozenset({"feishu", "wecom", "dingtalk", "weixin", "slack", "telegram"})
_CHANNEL_LABELS = {
    "feishu": "飞书",
    "wecom": "企业微信",
    "dingtalk": "钉钉",
    "weixin": "微信",
    "slack": "Slack",
    "telegram": "Telegram",
}
_EMPLOYEE_PUSH_CHANNELS = ("feishu", "wecom", "dingtalk", "weixin")
_MAX_MARKDOWN = 7800


def _channel_label(name: str) -> str:
    return _CHANNEL_LABELS.get(str(name or "").strip(), str(name or "渠道"))


def _parse_context_json(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        import json

        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _short_id(raw: str, *, keep: int = 14) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    if len(s) <= keep:
        return s
    return f"{s[: max(8, keep - 2)]}…"


def _agent_code_from_session_key(session_key: str) -> str:
    sk = str(session_key or "").strip()
    if not sk.startswith("agent:"):
        return ""
    parts = sk.split(":")
    if len(parts) < 2:
        return ""
    return str(parts[1] or "").strip()


def _role_name_lookup() -> dict[str, str]:
    """agent_code → role_name (best-effort)."""
    try:
        from evoflow.proactive.repositories import ProactiveRepository

        out: dict[str, str] = {}
        for role in ProactiveRepository.list_roles() or []:
            code = str(getattr(role, "agent_code", "") or "").strip()
            if not code:
                continue
            name = str(getattr(role, "role_name", "") or "").strip()
            out[code] = name or code
        return out
    except Exception:
        logger.debug("list_push_targets: role name lookup failed", exc_info=True)
        return {}


def _who_label(agent_code: str, *, role_names: dict[str, str] | None = None) -> str:
    code = str(agent_code or "").strip()
    if not code or code in {"main", "lead_agent"}:
        return "主对话"
    names = role_names if role_names is not None else {}
    role_name = str(names.get(code) or "").strip()
    if role_name and role_name != code:
        return f"{role_name}（{code}）"
    if code == "xiaomi":
        return "小V（xiaomi）"
    return f"智能体 {code}"


def format_im_push_target_label(
    *,
    channel: str,
    target_id: str,
    session_key: str = "",
    title: str = "",
    source: str = "",
    agent_code: str = "",
    role_names: dict[str, str] | None = None,
) -> str:
    """Human-readable selector label: 渠道 · 岗位/主对话 · id."""
    ch = _channel_label(channel)
    tid = str(target_id or "").strip()
    short = _short_id(tid)
    code = str(agent_code or "").strip() or _agent_code_from_session_key(session_key)
    who = _who_label(code, role_names=role_names)

    if source == "feishu_default":
        return f"{ch} · 默认推送（主机器人） · {short}" if short else f"{ch} · 默认推送（主机器人）"
    if source == "role_binding":
        return f"{ch} · {who} · 私聊绑定" + (f" · {short}" if short else "")

    bits = [ch, who]
    # Keep a distinct human title only when it adds info beyond channel/id
    t = str(title or "").strip()
    if t:
        weak_prefix = f"{ch} · "
        if t.startswith(weak_prefix):
            rest = t[len(weak_prefix) :].strip()
            # Old auto titles are just the chat id — skip
            if rest and rest != short and not rest.startswith(tid[:8]):
                if who not in rest and rest not in who:
                    bits.append(rest)
        elif who not in t and ch not in t:
            bits.append(t)
    if short:
        bits.append(short)
    return " · ".join(bits)


def list_push_targets(*, limit: int = 200) -> list[dict[str, Any]]:
    """List selectable IM push destinations (bound sessions + Feishu default)."""
    from evoflow.persistence.db import get_db

    targets: list[dict[str, Any]] = []
    seen: set[str] = set()
    role_names = _role_name_lookup()

    def _add(
        *,
        channel: str,
        target_id: str,
        label: str = "",
        source: str,
        session_key: str = "",
        agent_code: str = "",
        title: str = "",
    ) -> None:
        ch = str(channel or "").strip().lower()
        tid = str(target_id or "").strip()
        if not ch or not tid or ch not in PUSH_CHANNELS:
            return
        key = f"{ch}:{tid}"
        pretty = label or format_im_push_target_label(
            channel=ch,
            target_id=tid,
            session_key=session_key,
            title=title,
            source=source,
            agent_code=agent_code,
            role_names=role_names,
        )
        if key in seen:
            # Prefer a richer label when the same chat_id appears from multiple sessions
            for item in targets:
                if item.get("id") == key and len(pretty) > len(str(item.get("label") or "")):
                    item["label"] = pretty
                    if session_key and not item.get("sessionKey"):
                        item["sessionKey"] = session_key
                    if agent_code and not item.get("agentCode"):
                        item["agentCode"] = agent_code
            return
        seen.add(key)
        code = str(agent_code or "").strip() or _agent_code_from_session_key(session_key)
        targets.append(
            {
                "id": key,
                "channel": ch,
                "targetId": tid,
                "label": pretty,
                "source": source,
                "sessionKey": session_key or "",
                "agentCode": code,
            }
        )

    try:
        from app.gateway.routers.channels import get_feishu_automation_default_chat_id

        feishu_default = str(get_feishu_automation_default_chat_id() or "").strip()
        if feishu_default:
            _add(
                channel="feishu",
                target_id=feishu_default,
                source="feishu_default",
                agent_code="main",
            )
    except Exception:
        logger.debug("list_push_targets: feishu default unavailable", exc_info=True)

    # Employee Feishu open_id bindings (DM) — shown separately when present
    try:
        from evoflow.proactive.repositories import ProactiveRepository

        for role in ProactiveRepository.list_roles() or []:
            cfg = getattr(role, "config", None)
            open_id = str(getattr(cfg, "feishu_open_id", "") or "").strip()
            code = str(getattr(role, "agent_code", "") or "").strip()
            if not open_id or not code:
                continue
            _add(
                channel="feishu",
                target_id=open_id,
                source="role_binding",
                agent_code=code,
                session_key=f"agent:{code}:feishu-binding",
            )
    except Exception:
        logger.debug("list_push_targets: role binding scan failed", exc_info=True)

    lim = max(1, min(int(limit), 500))
    try:
        rows = (
            get_db()
            .execute(
                """
                SELECT session_key, title, context_json
                FROM evoflow_chat_sessions
                WHERE is_deleted = 0
                  AND COALESCE(session_status, 'active') != 'prewarmed'
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (lim,),
            )
            .fetchall()
        )
        for row in rows:
            d = {k: row[k] for k in row.keys()}
            ctx = _parse_context_json(d.get("context_json"))
            ch = str(ctx.get("channel") or "").strip().lower()
            tid = str(ctx.get("channel_chat_id") or "").strip()
            if not ch or not tid:
                continue
            title = str(d.get("title") or "").strip()
            sk = str(d.get("session_key") or "").strip()
            agent = str(ctx.get("agent_code") or ctx.get("agent_name") or "").strip() or _agent_code_from_session_key(sk)
            _add(
                channel=ch,
                target_id=tid,
                source="session",
                session_key=sk,
                agent_code=agent,
                title=title,
            )
    except Exception:
        logger.warning("list_push_targets: session scan failed", exc_info=True)

    # WeChat (iLink) peers reachable for proactive push: the context_token store
    # is disk-backed and keyed by peer id, so every peer who ever messaged the
    # bot is a candidate. Ask the *running* channel instances which accounts are
    # live instead of guessing a directory: the Gateway process often has no
    # EVOFLOW_HOME, and a path guess listed two retired bots from a stale repo
    # cache while omitting the account actually serving traffic.
    try:
        from app.channels.service import get_channel_service

        service = get_channel_service()
        if service is not None:
            for account_id in service.running_accounts("weixin"):
                channel = service.get_account_channel("weixin", account_id)
                store = getattr(channel, "_token_store", None) if channel is not None else None
                if store is None:
                    continue
                try:
                    peers = store.cached_peers(account_id)
                except Exception:
                    logger.debug(
                        "list_push_targets: peers for weixin/%s unavailable", account_id, exc_info=True
                    )
                    continue
                for peer_id in peers:
                    _add(
                        channel="weixin",
                        target_id=peer_id,
                        source="weixin_token_store",
                        label=(
                            f"微信 · {account_id} · {peer_id[:18]}…"
                            "（iLink 只能推给近期进过线的好友）"
                        ),
                    )
    except Exception:
        logger.debug("list_push_targets: weixin token store scan failed", exc_info=True)

    return targets


def push_targets_configured() -> bool:
    return bool(list_push_targets(limit=50))


def _channel_running_map() -> dict[str, dict[str, Any]]:
    """``{channel: {enabled, running}}`` best-effort from ChannelService."""
    out: dict[str, dict[str, Any]] = {}
    try:
        from app.channels.service import get_channel_service

        service = get_channel_service()
        if service is None:
            return out
        status = service.get_status() or {}
        channels = status.get("channels") if isinstance(status, dict) else None
        if not isinstance(channels, dict):
            return out
        for name, entry in channels.items():
            ch = str(name or "").strip().lower()
            if not ch or not isinstance(entry, dict):
                continue
            out[ch] = {
                "enabled": bool(entry.get("enabled")),
                "running": bool(entry.get("running")),
            }
    except Exception:
        logger.debug("channel_running_map failed", exc_info=True)
    return out


def _role_binding_snapshot(agent_code: str) -> dict[str, dict[str, Any]]:
    """Per-channel binding snapshot for one employee (no secrets)."""
    code = str(agent_code or "").strip()
    empty = {ch: {"bound": False} for ch in _EMPLOYEE_PUSH_CHANNELS}
    if not code:
        return empty
    try:
        from evoflow.proactive.repositories import ProactiveRepository

        role = ProactiveRepository.get_role(code)
    except Exception:
        return empty
    if role is None:
        return empty
    cfg = getattr(role, "config", None)
    snap: dict[str, dict[str, Any]] = {ch: {"bound": False} for ch in _EMPLOYEE_PUSH_CHANNELS}
    try:
        from evoflow.proactive.feishu_binding import feishu_binding_public

        fe = feishu_binding_public(cfg)
        snap["feishu"] = {
            "bound": bool(fe.get("bound")),
            "app_id_suffix": str(fe.get("app_id_suffix") or ""),
            "open_id": str(getattr(cfg, "feishu_open_id", "") or "").strip() if cfg else "",
            "account_id": code if fe.get("bound") else "",
        }
    except Exception:
        logger.debug("role_binding feishu snapshot failed", exc_info=True)
    try:
        from evoflow.proactive.wecom_binding import wecom_binding_public

        wc = wecom_binding_public(cfg)
        bot = str(getattr(cfg, "wecom_bot_id", "") or "").strip() if cfg else ""
        snap["wecom"] = {
            "bound": bool(wc.get("bound")),
            "bot_id_suffix": str(wc.get("bot_id_suffix") or ""),
            "account_id": code if wc.get("bound") else "",
            "bot_id": bot,
        }
    except Exception:
        logger.debug("role_binding wecom snapshot failed", exc_info=True)
    try:
        dingtalk_cid = str(getattr(cfg, "dingtalk_client_id", "") or "").strip() if cfg else ""
        dingtalk_sec = str(getattr(cfg, "dingtalk_client_secret", "") or "").strip() if cfg else ""
        bound = bool(dingtalk_cid and dingtalk_sec)
        snap["dingtalk"] = {
            "bound": bound,
            "client_id_suffix": f"…{dingtalk_cid[-4:]}" if bound and len(dingtalk_cid) >= 4 else "",
            "account_id": code if bound else "",
        }
    except Exception:
        logger.debug("role_binding dingtalk snapshot failed", exc_info=True)
    try:
        from evoflow.persistence.config_repositories import get_bot_binding
        from evoflow.proactive.weixin_binding import weixin_binding_public

        aid = str(getattr(cfg, "weixin_account_id", "") or "").strip() if cfg else ""
        row = get_bot_binding("weixin", aid) if aid else None
        wx = weixin_binding_public(row)
        snap["weixin"] = {
            "bound": bool(wx.get("bound")),
            "account_id": str(wx.get("account_id") or aid or ""),
            "bot_id_suffix": str(wx.get("bot_id_suffix") or ""),
        }
    except Exception:
        logger.debug("role_binding weixin snapshot failed", exc_info=True)
    return snap


def list_my_push_routes(
    agent_code: str,
    *,
    limit: int = 100,
    session_key: str = "",
) -> dict[str, Any]:
    """Usable push routes for one employee: bindings + recent targets + channel health.

    Agents should call this before ``channels.send_message`` with an explicit
    ``channel`` + ``target_id`` when the user asks to push somewhere specific.
    """
    code = str(agent_code or "").strip()
    lim = max(1, min(int(limit or 100), 300))
    running_map = _channel_running_map()
    bindings = _role_binding_snapshot(code) if code else {ch: {"bound": False} for ch in _EMPLOYEE_PUSH_CHANNELS}

    # Concrete chat targets this agent can address.
    targets_by_ch: dict[str, list[dict[str, Any]]] = {ch: [] for ch in _EMPLOYEE_PUSH_CHANNELS}
    seen_tid: dict[str, set[str]] = {ch: set() for ch in _EMPLOYEE_PUSH_CHANNELS}

    def _add_target(ch: str, tid: str, *, label: str = "", source: str = "", session_key_s: str = "") -> None:
        channel = str(ch or "").strip().lower()
        target_id = str(tid or "").strip()
        if channel not in targets_by_ch or not target_id:
            return
        if target_id in seen_tid[channel]:
            return
        seen_tid[channel].add(target_id)
        targets_by_ch[channel].append(
            {
                "id": f"{channel}:{target_id}",
                "channel": channel,
                "target_id": target_id,
                "label": label or format_im_push_target_label(
                    channel=channel,
                    target_id=target_id,
                    session_key=session_key_s,
                    source=source,
                    agent_code=code,
                ),
                "source": source,
                "session_key": session_key_s or "",
            }
        )

    # Binding DM (feishu open_id) — always list when bound.
    fe_open = str((bindings.get("feishu") or {}).get("open_id") or "").strip()
    if fe_open:
        _add_target("feishu", fe_open, source="role_binding", label=f"飞书私聊 · {code or '本岗'}")

    # Global push-target table filtered to this agent.
    try:
        for item in list_push_targets(limit=max(lim, 200)):
            if not isinstance(item, dict):
                continue
            item_code = str(item.get("agentCode") or item.get("agent_code") or "").strip()
            if code and item_code and item_code != code:
                continue
            if code and not item_code and str(item.get("source") or "") == "feishu_default":
                # Main automation default is not "my" route unless caller is main.
                if code not in {"main", "xiaomi"}:
                    continue
            _add_target(
                str(item.get("channel") or ""),
                str(item.get("targetId") or item.get("target_id") or ""),
                label=str(item.get("label") or ""),
                source=str(item.get("source") or "session"),
                session_key_s=str(item.get("sessionKey") or item.get("session_key") or ""),
            )
    except Exception:
        logger.debug("list_my_push_routes: push_targets filter failed", exc_info=True)

    # Current session origin (if IM) — always include as a route.
    sk = str(session_key or "").strip()
    if sk:
        origin = resolve_inbound_origin_from_session(sk)
        if origin:
            _add_target(
                str(origin.get("channel") or ""),
                str(origin.get("chat_id") or ""),
                source="current_session",
                session_key_s=sk,
                label="当前会话来源",
            )

    channels_out: list[dict[str, Any]] = []
    for ch in _EMPLOYEE_PUSH_CHANNELS:
        bind = dict(bindings.get(ch) or {"bound": False})
        st = running_map.get(ch) or {}
        enabled = bool(st.get("enabled")) if st else None
        running = bool(st.get("running")) if st else None
        targets = list(targets_by_ch.get(ch) or [])[:lim]
        bound = bool(bind.get("bound"))
        usable = bool(running) and (bound or bool(targets))
        channels_out.append(
            {
                "channel": ch,
                "label": _channel_label(ch),
                "bound": bound,
                "enabled": enabled,
                "running": running,
                "usable": usable,
                "account_id": str(bind.get("account_id") or ""),
                "binding": {k: v for k, v in bind.items() if k != "account_id"},
                "targets": targets,
                "target_count": len(targets),
            }
        )

    usable_n = sum(1 for c in channels_out if c.get("usable"))
    return {
        "ok": True,
        "agent_code": code,
        "channels": channels_out,
        "usable_channel_count": usable_n,
        "hint": (
            "先看 channels[].usable / targets；指定推送时 channels.send_message 传 "
            "channel + target_id（或 chat_id / target=channel:id）；不传则回推当前进线会话。"
        ),
    }


def resolve_push_target(
    *,
    push_enabled: bool,
    push_channel: str | None = None,
    push_target_id: str | None = None,
) -> tuple[str, str] | None:
    """Return (channel, target_id) when push is enabled, else None."""
    if not push_enabled:
        return None
    ch = str(push_channel or "").strip().lower()
    tid = str(push_target_id or "").strip()
    if ch and tid:
        return ch, tid
    if ch == "feishu" or not ch:
        try:
            from app.gateway.routers.channels import get_feishu_automation_default_chat_id

            fallback = str(get_feishu_automation_default_chat_id() or "").strip()
            if fallback:
                return "feishu", fallback
        except Exception:
            logger.debug("resolve_push_target: feishu fallback failed", exc_info=True)
    return None


_PUSH_RETRY_DELAYS_S = (2.0, 6.0)
"""P0-2: transient IM failures must not sink the result — retry twice with backoff."""


async def _push_with_retry(label: str, send) -> tuple[bool, str]:
    last_err = "unknown"
    for attempt in range(len(_PUSH_RETRY_DELAYS_S) + 1):
        if attempt:
            await asyncio.sleep(_PUSH_RETRY_DELAYS_S[attempt - 1])
        try:
            return await send()
        except Exception as e:
            last_err = str(e)[:200]
            logger.warning("push %s attempt %d failed: %s", label, attempt + 1, e, exc_info=True)
    return False, last_err


def resolve_inbound_origin_from_session(session_key: str) -> dict[str, Any] | None:
    """Load IM origin (channel/chat/account/topic) stamped when the user messaged in.

    Returns ``None`` when this is not an IM-backed session (no channel routing).
    """
    sk = str(session_key or "").strip()
    if not sk:
        return None
    try:
        from evoflow.persistence.session_repositories import (
            get_session_context_for_run_config,
            get_session_row_for_ui,
        )
    except Exception:
        logger.debug("resolve_inbound_origin: session repos unavailable", exc_info=True)
        return None

    ctx = get_session_context_for_run_config(sk) or {}
    if not isinstance(ctx, dict):
        ctx = {}
    channel = str(ctx.get("channel") or "").strip().lower()
    chat_id = str(ctx.get("channel_chat_id") or "").strip()
    if not channel or not chat_id:
        return None
    # 【self-evolution-bot · 2026-12-15 · 第N轮 · 模型:Xing4.1-Preview】改了什么 / 为什么：
    # 飞书回推 230002（bot 不在目标会话）的真因：session context 里 channel_chat_id
    # 可能是 bot 自身 open_id（ou_…/on_…）而非用户所在会话（oc_…）。回推按 open_id
    # 发 message.create，飞书判定 bot 不在该目标会话 → 230002。归一：若 chat_id 以
    # ou_/on_ 开头，优先取 context 里的群 id（oc_ 前缀），取不到再沿用原值。
    if channel == "feishu" and (chat_id.startswith("ou_") or chat_id.startswith("on_")):
        group_cid = str(ctx.get("channel_chat_id") or "").strip()
        for alt_key in ("group_chat_id", "feishu_chat_id", "chat_id"):
            alt = str(ctx.get(alt_key) or "").strip()
            if alt.startswith("oc_"):
                group_cid = alt
                break
        if group_cid.startswith("oc_"):
            chat_id = group_cid
    row = get_session_row_for_ui(sk) or {}
    thread_id = str(row.get("threadId") or row.get("thread_id") or "").strip()
    return {
        "session_key": sk,
        "channel": channel,
        "chat_id": chat_id,
        "account_id": str(ctx.get("account_id") or "").strip(),
        "topic_id": str(ctx.get("topic_id") or "").strip() or None,
        "user_id": str(ctx.get("user_id") or "").strip(),
        "thread_id": thread_id,
        "agent_code": str(ctx.get("agent_code") or ctx.get("agent_name") or "").strip(),
    }



def _is_remote_media_url(raw: str) -> bool:
    s = str(raw or "").strip().lower()
    return s.startswith("http://") or s.startswith("https://")


def _materialize_remote_attachment(url: str):
    """Download an http(s) image/file URL into a temp file for IM upload.

    Feishu/WeCom upload APIs need a local path; agents often pass jimeng/TOS
    HTTPS links via ``image_url``. Returns ``ResolvedAttachment`` or None.
    """
    import mimetypes
    import tempfile
    import uuid
    from pathlib import Path
    from urllib.parse import unquote, urlparse

    cleaned = str(url or "").strip()
    if not _is_remote_media_url(cleaned):
        return None

    path_part = unquote(urlparse(cleaned).path or "")
    name = Path(path_part).name or "attachment.bin"
    name = name.split("?")[0].strip() or "attachment.bin"
    suffix = Path(name).suffix.lower()
    image_exts = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
    if not suffix:
        name = f"{name}.jpg"
        suffix = ".jpg"

    try:
        import httpx
    except Exception:
        logger.warning("push_to_inbound_origin: httpx missing; cannot fetch %s", cleaned[:80])
        return None

    dest_dir = Path(tempfile.gettempdir()) / "evoflow-im-push"
    try:
        dest_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    dest = dest_dir / f"{uuid.uuid4().hex[:12]}_{name}"

    ctype = ""
    data = b""
    try:
        with httpx.Client(timeout=60.0, follow_redirects=True) as client:
            resp = client.get(cleaned)
            resp.raise_for_status()
            data = resp.content
            if not data:
                return None
            if len(data) > 30 * 1024 * 1024:
                logger.warning(
                    "push_to_inbound_origin: remote attachment too large url=%s",
                    cleaned[:80],
                )
                return None
            dest.write_bytes(data)
            ctype = str(resp.headers.get("content-type") or "").split(";")[0].strip()
    except Exception:
        logger.warning(
            "push_to_inbound_origin: download failed url=%s",
            cleaned[:120],
            exc_info=True,
        )
        try:
            dest.unlink(missing_ok=True)
        except OSError:
            pass
        return None

    mime, _ = mimetypes.guess_type(str(dest))
    if ctype and ctype != "application/octet-stream":
        mime = ctype
    mime = mime or "application/octet-stream"
    if mime.startswith("image/") or suffix in image_exts:
        is_image = True
        if not mime.startswith("image/"):
            mime = {
                ".png": "image/png",
                ".jpg": "image/jpeg",
                ".jpeg": "image/jpeg",
                ".gif": "image/gif",
                ".webp": "image/webp",
                ".bmp": "image/bmp",
            }.get(suffix, "image/jpeg")
    else:
        is_image = mime.startswith("image/")

    from app.channels.message_bus import ResolvedAttachment

    try:
        size = int(dest.stat().st_size)
    except OSError:
        size = len(data)
    return ResolvedAttachment(
        virtual_path=cleaned,
        actual_path=dest,
        filename=name,
        mime_type=mime,
        size=size,
        is_image=bool(is_image),
    )


async def push_to_inbound_origin(
    *,
    session_key: str,
    text: str = "",
    paths: list[str] | None = None,
    title: str = "",
) -> dict[str, Any]:
    """Push text/files back to the same IM chat+bot that originated this session.

    Does **not** accept a channel/account picker — routing is taken from the
    session index written by ChannelManager on inbound.
    """
    origin = resolve_inbound_origin_from_session(session_key)
    if origin is None:
        return {
            "ok": False,
            "error": "not_im_session",
            "hint": "当前会话没有 IM 来源（channel/channel_chat_id）。只在飞书/企微等通道会话里用 channels.send_message。",
        }

    body = str(text or "").strip()
    title_s = str(title or "").strip()
    if title_s and body:
        body = f"**{title_s}**\n\n{body}"
    elif title_s:
        body = f"**{title_s}**"
    if len(body) > _MAX_MARKDOWN:
        body = body[: _MAX_MARKDOWN - 20] + "\n\n…（已截断）"

    path_list = [str(p).strip() for p in (paths or []) if str(p or "").strip()]
    if not body and not path_list:
        return {"ok": False, "error": "empty_payload", "hint": "请提供 text 和/或 paths（文件路径）"}

    channel = str(origin["channel"])
    chat_id = str(origin["chat_id"])
    account_id = str(origin.get("account_id") or "")
    topic_id = origin.get("topic_id")
    thread_id = str(origin.get("thread_id") or "")

    from app.channels.message_bus import OutboundMessage
    from app.channels.service import get_channel_service

    service = get_channel_service()
    if service is None or service.bus is None:
        return {"ok": False, "error": "channel_service_unavailable"}

    status = service.get_status()
    ch_status = (status.get("channels") or {}).get(channel) or {}
    if not ch_status.get("running"):
        return {"ok": False, "error": f"{channel}_not_running", "channel": channel}

    attachments = []
    unresolved: list[str] = []
    if path_list:
        try:
            from pathlib import Path as _P

            from app.channels.manager import _resolve_attachments, _resolve_one_attachment

            local_paths = [p for p in path_list if not _is_remote_media_url(p)]
            remote_urls = [p for p in path_list if _is_remote_media_url(p)]

            attachments = _resolve_attachments(thread_id, local_paths) if thread_id else []
            resolved_names = {a.filename.lower() for a in attachments}
            for p in local_paths:
                if _P(str(p).replace(chr(92), "/")).name.lower() in resolved_names:
                    continue
                # Absolute path fallback (sandbox miss or missing thread_id).
                att = _resolve_one_attachment(thread_id or "", p)
                if att is not None:
                    attachments.append(att)
                    resolved_names.add(att.filename.lower())
                else:
                    unresolved.append(p)

            for url in remote_urls:
                att = _materialize_remote_attachment(url)
                if att is not None:
                    attachments.append(att)
                else:
                    unresolved.append(url)
        except Exception as exc:
            logger.warning("push_to_inbound_origin: resolve attachments failed: %s", exc, exc_info=True)
            unresolved = list(path_list)

    if not body and attachments:
        body = "📎 " + "、".join(a.filename for a in attachments)

    msg = OutboundMessage(
        channel_name=channel,
        chat_id=chat_id,
        thread_id=thread_id,
        text=body or "",
        artifacts=[str(a.virtual_path or a.actual_path) for a in attachments],
        attachments=list(attachments),
        is_final=True,
        topic_id=str(topic_id) if topic_id else None,
        metadata={
            "kind": "platform_channel_send",
            "triggered_by": "platform",
            "account_id": account_id,
        },
        account_id=account_id,
    )

    async def _send() -> tuple[bool, str]:
        out = await service.bus.publish_outbound(msg)
        # The bus knows whether a slot was registered and whether send() raised.
        # Trusting "publish returned" is what made every channel report success
        # while DingTalk had no webhook / WeCom's socket was down.
        if isinstance(out, dict) and not out.get("ok", True):
            return False, str(out.get("error") or out.get("delivery") or "send_failed")
        return True, "ok"

    ok, err = await _push_with_retry(f"{channel}/{account_id or 'primary'}", _send)
    out: dict[str, Any] = {
        "ok": bool(ok),
        "channel": channel,
        "chat_id": chat_id,
        "account_id": account_id or "",
        "topic_id": topic_id,
        "text_len": len(body or ""),
        "attachments": [a.filename for a in attachments],
        "unresolved_paths": unresolved,
    }
    if not ok:
        out["error"] = err
    return out


def _account_id_for_agent_channel(agent_code: str, channel: str) -> str:
    """Bot slot for this employee on ``channel`` (never trust model-supplied account)."""
    code = str(agent_code or "").strip()
    ch = str(channel or "").strip().lower()
    if not code or not ch:
        return ""
    bind = _role_binding_snapshot(code).get(ch) or {}
    return str(bind.get("account_id") or "").strip()


def route_allowed_for_agent(
    *,
    agent_code: str,
    channel: str,
    target_id: str,
    session_key: str = "",
) -> dict[str, Any]:
    """Whether ``channel``+``target_id`` is a known usable route for this agent."""
    ch = str(channel or "").strip().lower()
    tid = str(target_id or "").strip()
    code = str(agent_code or "").strip()
    if not ch or not tid:
        return {"ok": False, "error": "missing_channel_or_target"}
    if ch not in PUSH_CHANNELS:
        return {"ok": False, "error": f"unsupported_channel:{ch}"}

    routes = list_my_push_routes(code, session_key=session_key, limit=200)
    for entry in routes.get("channels") or []:
        if str(entry.get("channel") or "").strip().lower() != ch:
            continue
        for t in entry.get("targets") or []:
            if str(t.get("target_id") or "").strip() == tid:
                return {
                    "ok": True,
                    "channel": ch,
                    "target_id": tid,
                    "account_id": str(entry.get("account_id") or "") or _account_id_for_agent_channel(code, ch),
                    "running": bool(entry.get("running")),
                    "bound": bool(entry.get("bound")),
                    "source": str(t.get("source") or ""),
                    "label": str(t.get("label") or ""),
                }
        # Bound but no concrete target yet — allow feishu open_id from binding.
        if ch == "feishu" and bool(entry.get("bound")):
            open_id = str((entry.get("binding") or {}).get("open_id") or "").strip()
            if open_id and open_id == tid:
                return {
                    "ok": True,
                    "channel": ch,
                    "target_id": tid,
                    "account_id": str(entry.get("account_id") or code),
                    "running": bool(entry.get("running")),
                    "bound": True,
                    "source": "role_binding",
                    "label": "飞书私聊绑定",
                }
    return {
        "ok": False,
        "error": "route_not_allowed",
        "hint": "目标不在本岗可用路由里。先 platform action=channels.my_routes 查看 targets，再传 channel+target_id。",
        "agent_code": code,
        "channel": ch,
        "target_id": tid,
    }


async def push_to_chosen_target(
    *,
    channel: str,
    target_id: str,
    text: str = "",
    paths: list[str] | None = None,
    title: str = "",
    account_id: str = "",
    agent_code: str = "",
    thread_id: str = "",
) -> dict[str, Any]:
    """Push text/files to an explicit IM chat using the employee's own bot slot."""
    ch = str(channel or "").strip().lower()
    tid = str(target_id or "").strip()
    if not ch or not tid:
        return {"ok": False, "error": "missing_channel_or_target"}
    if ch not in PUSH_CHANNELS:
        return {"ok": False, "error": f"unsupported_channel:{ch}"}

    body = str(text or "").strip()
    title_s = str(title or "").strip()
    if title_s and body:
        body = f"**{title_s}**\n\n{body}"
    elif title_s:
        body = f"**{title_s}**"
    if len(body) > _MAX_MARKDOWN:
        body = body[: _MAX_MARKDOWN - 20] + "\n\n…（已截断）"

    path_list = [str(p).strip() for p in (paths or []) if str(p or "").strip()]
    if not body and not path_list:
        return {"ok": False, "error": "empty_payload", "hint": "请提供 text 和/或 paths"}

    acct = str(account_id or "").strip() or _account_id_for_agent_channel(agent_code, ch)

    from app.channels.message_bus import OutboundMessage
    from app.channels.service import get_channel_service

    service = get_channel_service()
    if service is None or service.bus is None:
        return {"ok": False, "error": "channel_service_unavailable"}

    status = service.get_status()
    ch_status = (status.get("channels") or {}).get(ch) or {}
    if not ch_status.get("running"):
        return {"ok": False, "error": f"{ch}_not_running", "channel": ch}

    attachments = []
    unresolved: list[str] = []
    tid_thread = str(thread_id or "").strip()
    if path_list:
        try:
            from pathlib import Path as _P

            from app.channels.manager import _resolve_attachments, _resolve_one_attachment

            local_paths = [p for p in path_list if not _is_remote_media_url(p)]
            remote_urls = [p for p in path_list if _is_remote_media_url(p)]
            attachments = _resolve_attachments(tid_thread, local_paths) if tid_thread else []
            resolved_names = {a.filename.lower() for a in attachments}
            for p in local_paths:
                if _P(str(p).replace(chr(92), "/")).name.lower() in resolved_names:
                    continue
                att = _resolve_one_attachment(tid_thread or "", p)
                if att is not None:
                    attachments.append(att)
                    resolved_names.add(att.filename.lower())
                else:
                    unresolved.append(p)
            for url in remote_urls:
                att = _materialize_remote_attachment(url)
                if att is not None:
                    attachments.append(att)
                else:
                    unresolved.append(url)
        except Exception as exc:
            logger.warning("push_to_chosen_target: resolve attachments failed: %s", exc, exc_info=True)
            unresolved = list(path_list)

    if not body and attachments:
        body = "📎 " + "、".join(a.filename for a in attachments)

    # Feishu open_id / union_id prefer dedicated markdown helper (receive_id_type).
    if ch == "feishu" and (tid.startswith("ou_") or tid.startswith("on_")) and not attachments:
        receive_id_type = "open_id" if tid.startswith("ou_") else "union_id"

        async def _send_feishu() -> tuple[bool, str]:
            await service.feishu_push_markdown(
                tid, body or "", receive_id_type=receive_id_type, account_id=acct
            )
            return True, "ok"

        ok, err = await _push_with_retry(f"feishu/{acct or 'primary'}", _send_feishu)
        out: dict[str, Any] = {
            "ok": bool(ok),
            "channel": ch,
            "chat_id": tid,
            "account_id": acct,
            "text_len": len(body or ""),
            "attachments": [],
            "unresolved_paths": unresolved,
            "route": "chosen",
        }
        if not ok:
            out["error"] = err
        return out

    msg = OutboundMessage(
        channel_name=ch,
        chat_id=tid,
        thread_id=tid_thread,
        text=body or "",
        artifacts=[str(a.virtual_path or a.actual_path) for a in attachments],
        attachments=list(attachments),
        is_final=True,
        metadata={
            "kind": "platform_channel_send_chosen",
            "triggered_by": "platform",
            "account_id": acct,
            "agent_code": str(agent_code or "").strip(),
        },
        account_id=acct,
    )

    async def _send() -> tuple[bool, str]:
        out = await service.bus.publish_outbound(msg)
        if isinstance(out, dict) and not out.get("ok", True):
            return False, str(out.get("error") or out.get("delivery") or "send_failed")
        return True, "ok"

    ok, err = await _push_with_retry(f"{ch}/{acct or 'primary'}", _send)
    result: dict[str, Any] = {
        "ok": bool(ok),
        "channel": ch,
        "chat_id": tid,
        "account_id": acct,
        "text_len": len(body or ""),
        "attachments": [a.filename for a in attachments],
        "unresolved_paths": unresolved,
        "route": "chosen",
    }
    if not ok:
        result["error"] = err
    return result


async def push_markdown_result(
    *,
    channel: str,
    target_id: str,
    title: str,
    markdown_body: str,
) -> tuple[bool, str]:
    ch = str(channel or "").strip().lower()
    tid = str(target_id or "").strip()
    body = (markdown_body or "").strip()
    if not ch or not tid or not body:
        return False, "missing_channel_target_or_body"
    t = (title or "任务结果").strip() or "任务结果"
    text = (f"**{t}**\n\n{body}").strip()[:_MAX_MARKDOWN]

    if ch == "feishu":
        from app.channels.service import get_channel_service

        service = get_channel_service()
        if service is None:
            return False, "channel_service_unavailable"
        receive_id_type = "chat_id"
        if tid.startswith("ou_"):
            receive_id_type = "open_id"
        elif tid.startswith("on_"):
            receive_id_type = "union_id"

        async def _send_feishu() -> tuple[bool, str]:
            await service.feishu_push_markdown(tid, text, receive_id_type=receive_id_type)
            return True, "ok"

        return await _push_with_retry("feishu", _send_feishu)

    from app.channels.message_bus import OutboundMessage
    from app.channels.service import get_channel_service

    service = get_channel_service()
    if service is None or service.bus is None:
        return False, "channel_service_unavailable"
    status = service.get_status()
    ch_status = (status.get("channels") or {}).get(ch) or {}
    if not ch_status.get("running"):
        return False, f"{ch}_not_running"

    msg = OutboundMessage(
        channel_name=ch,
        chat_id=tid,
        thread_id="",
        text=text,
        is_final=True,
    )

    async def _send_bus() -> tuple[bool, str]:
        out = await service.bus.publish_outbound(msg)
        if isinstance(out, dict) and not out.get("ok", True):
            return False, str(out.get("error") or out.get("delivery") or "send_failed")
        return True, "ok"

    return await _push_with_retry(ch, _send_bus)


async def push_automation_run_terminal(task: dict[str, Any] | None) -> tuple[bool, str]:
    """P0-2: fan a workflow terminal state out to the automation's IM push target.

    ``task`` is the main-task row at terminal time; the automation binding
    (``automation_id``) and push config live on the automation record. No-op
    unless the automation exists and has push enabled — panel-triggered runs
    are watched live and must not spam IM channels.
    """
    import asyncio as _asyncio

    from evoflow.persistence import automation_repositories as auto_repo

    t = task if isinstance(task, dict) else {}
    automation_id = str(t.get("automation_id") or "").strip()
    if not automation_id:
        return False, "no_automation_binding"
    try:
        automation = await _asyncio.to_thread(auto_repo.load_automation, automation_id)
    except Exception as e:
        logger.warning("terminal push: load automation %s failed: %s", automation_id, e)
        return False, "automation_load_failed"
    if not isinstance(automation, dict) or not bool(automation.get("feishu_push_enabled")):
        return False, "push_disabled"
    target = resolve_push_target(
        push_enabled=True,
        push_channel=str(automation.get("push_channel") or ""),
        push_target_id=str(automation.get("push_target_id") or ""),
    )
    if not target:
        return False, "no_push_target"
    channel, target_id = target
    st = str(t.get("status") or "").strip().lower()
    if st in {"completed", "done", "success"}:
        outcome = "成功"
    elif st in {"failed", "error"}:
        outcome = "失败"
    else:
        outcome = st or "已结束"
    name = str(t.get("automation_name") or automation.get("name") or "自动化")
    summary = str(t.get("result_summary") or t.get("error_text") or "").strip()[:800]
    body = f"工作流{outcome}\n- 任务：{name}\n- 运行 ID：`{str(t.get('source_run_id') or '—')}`"
    if summary:
        body += f"\n\n{summary}"
    return await push_markdown_result(
        channel=channel,
        target_id=target_id,
        title=f"{name}｜{outcome}",
        markdown_body=body,
    )
