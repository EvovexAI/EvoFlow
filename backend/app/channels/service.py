"""ChannelService — manages the lifecycle of all IM channels."""

from __future__ import annotations

import asyncio
import copy
import logging
import os
from typing import Any

from app.channels.manager import DEFAULT_GATEWAY_URL, DEFAULT_LANGGRAPH_URL, ChannelManager, PER_EMPLOYEE_ACCOUNT_CHANNELS
from app.channels.message_bus import MessageBus
from app.channels.store import ChannelStore

logger = logging.getLogger(__name__)

# Channel name → import path for lazy loading
_CHANNEL_REGISTRY: dict[str, str] = {
    "feishu": "app.channels.feishu:FeishuChannel",
    "weixin": "app.channels.weixin:WeixinChannel",
    "wecom": "app.channels.wecom:WecomChannel",
    "dingtalk": "app.channels.dingtalk:DingtalkChannel",
    "slack": "app.channels.slack:SlackChannel",
    "telegram": "app.channels.telegram:TelegramChannel",
}

_CHANNELS_LANGGRAPH_URL_ENV = "EVOFLOW_CHANNELS_LANGGRAPH_URL"
_CHANNELS_GATEWAY_URL_ENV = "EVOFLOW_CHANNELS_GATEWAY_URL"


def _channel_has_primary_credentials(name: str, config: dict[str, Any]) -> bool:
    """Per-channel credential check (returns False ⇒ service should skip starting the instance)."""
    if not isinstance(config, dict):
        return False
    extra = config.get("extra") if isinstance(config.get("extra"), dict) else {}
    if name == "wecom":
        bot_id = str(extra.get("bot_id") or config.get("bot_id") or os.getenv("WECOM_BOT_ID", "")).strip()
        secret = str(extra.get("secret") or config.get("secret") or os.getenv("WECOM_SECRET", "")).strip()
        return bool(bot_id and secret)
    if name == "feishu":
        app_id = str(config.get("app_id") or "").strip()
        app_secret = str(config.get("app_secret") or "").strip()
        return bool(app_id and app_secret)
    if name == "weixin":
        return bool(str(config.get("bot_token") or config.get("token") or "").strip())
    if name == "dingtalk":
        return bool(str(config.get("client_id") or config.get("app_key") or "").strip())
    if name == "slack":
        return bool(str(config.get("bot_token") or "").strip())
    if name == "telegram":
        return bool(str(config.get("bot_token") or "").strip())
    return True


def _merge_account_config(name: str, base_config: dict[str, Any], account_cfg: dict[str, Any]) -> dict[str, Any]:
    """Merge a per-account config block on top of the channel-wide config.

    Account-level keys win; the merged block is what the channel instance sees
    as its top-level config. For WeCom, ``bot_id`` / ``secret`` come from the
    account block; everything else (groups, dm_policy, etc.) is inherited.
    """
    import copy as _copy

    merged = _copy.deepcopy(base_config) if isinstance(base_config, dict) else {}
    if not isinstance(account_cfg, dict):
        return merged
    for key, value in account_cfg.items():
        if key in {"bot_id", "secret", "websocket_url", "app_id", "app_secret", "bot_token", "token", "client_id", "app_key"}:
            # Top-level credentials: copy straight across (channel reads config.get("bot_id") etc.).
            merged[key] = value
        else:
            # Other keys go under ``extra`` so the channel can pull them via
            # ``config.get("extra") or {}`` (matches wecom/feishu convention).
            extra = merged.get("extra")
            if not isinstance(extra, dict):
                extra = {}
                merged["extra"] = extra
            extra[key] = value
    return merged

def _raise_on_failed_outcome(outcome: Any, receive_id: str) -> None:
    """Turn a ``{"ok": False}`` delivery outcome into an exception.

    ``FeishuChannel.send_proactive_markdown`` publishes through the message bus
    and returns the bus outcome dict. The bus records the failure in the audit
    log but does not raise, so a caller that only guards with ``try/except``
    silently reports success for a message that never left the machine — and
    the multi-bot probe loop stops at the first (wrong) bot.
    """
    if not isinstance(outcome, dict):
        return
    if outcome.get("ok", True):
        return
    reason = str(outcome.get("error") or outcome.get("delivery") or "send_failed")
    raise RuntimeError(f"Feishu delivery to {receive_id} failed: {reason}")


def resolve_channels_config_from_app() -> dict[str, Any]:
    """Load the ``channels`` subtree from :class:`AppConfig` (YAML extras, attribute, or dump)."""
    from evoflow.config.app_config import get_app_config

    cfg = get_app_config()
    ch = getattr(cfg, "channels", None)
    if isinstance(ch, dict):
        return copy.deepcopy(ch)
    extra = cfg.model_extra or {}
    nested = extra.get("channels")
    if isinstance(nested, dict):
        return copy.deepcopy(nested)
    dumped = cfg.model_dump(mode="json")
    nested = dumped.get("channels")
    if isinstance(nested, dict):
        return copy.deepcopy(nested)
    return {}


def registry_channel_status(*, service_running: bool = False) -> dict[str, Any]:
    """Default channel list when the service is unavailable (UI should still show Feishu/Weixin cards)."""
    channels_status = {name: {"enabled": False, "running": False} for name in _CHANNEL_REGISTRY}
    return {"service_running": service_running, "channels": channels_status}


def _resolve_service_url(
    config: dict[str, Any],
    config_key: str,
    env_key: str,
    default: str,
    *,
    fallback_env_key: str | None = None,
) -> str:
    """Prefer process env over ``config.yaml`` so dev scripts (ports, isolated stack) win.

    ``restart-dev-stack`` sets ``EVOFLOW_CHANNELS_*`` and ``EVOFLOW_LANGGRAPH_URL`` / ``EVOFLOW_GATEWAY_URL``;
    a checked-in ``channels.langgraph_url: http://localhost:2024`` must not override those.
    """
    primary = (os.getenv(env_key, "") or "").strip()
    fallback = (os.getenv(fallback_env_key, "") or "").strip() if fallback_env_key else ""
    env_value = primary or fallback
    chosen_env = env_key if primary else (fallback_env_key or env_key)
    file_value = config.pop(config_key, None)
    if env_value:
        out = env_value.rstrip("/")
        if isinstance(file_value, str) and file_value.strip():
            fv = file_value.strip().rstrip("/")
            if fv != out:
                logger.info(
                    "Channels %s: using %s=%r (overrides config value %r)",
                    config_key,
                    chosen_env,
                    out,
                    file_value,
                )
        return out
    if isinstance(file_value, str) and file_value.strip():
        return file_value.strip().rstrip("/")
    return default.rstrip("/")


class ChannelAccountAmbiguous(RuntimeError):
    """Raised when a multi-account channel is asked to push without naming a bot.

    The channel *is* running — several bots are — so this is a caller mistake,
    not an outage. Reporting it as "not running" made agents believe the channel
    was offline and give up instead of retrying with an ``account_id``.
    """

    def __init__(self, name: str, running: list[str]) -> None:
        self.channel = name
        self.running = list(running)
        super().__init__(
            f"Channel {name} has {len(self.running)} running accounts "
            f"({', '.join(self.running)}); pass account_id to choose one"
        )


class ChannelAccountNotRunning(RuntimeError):
    """Raised when the caller names an ``account_id`` that is not running.

    Caller error (400), not an outage: the other bots of that channel may be
    perfectly healthy, and retrying the same bot will never work.
    """

    def __init__(self, name: str, account_id: str, running: list[str]) -> None:
        self.channel = name
        self.account_id = account_id
        self.running = list(running)
        extra = f"; running: {', '.join(self.running)}" if self.running else ""
        super().__init__(f"Channel {name} account {account_id} is not running{extra}")


_MAX_PUSH_MARKDOWN = 7800
"""Ceiling inherited from the retired sender (``channel_result_push``)."""

_PUSH_RETRY_DELAYS_S: tuple[float, ...] = (2.0, 6.0)
"""Transient IM failures must not sink a push: retry twice with backoff.

Moved here with the entry-point merge — the deprecated sender
(``gateway.channel_result_push.push_to_chosen_target``) owned this policy, and
leaving it behind would have made the single implementation deliver worse than
the duplicate it replaced.
"""


async def _publish_with_retry(
    label: str, send, *, delays: tuple[float, ...] | None = None
) -> dict[str, Any]:
    """Run ``send`` until it reports success; return the last outcome.

    ``send`` is a zero-arg coroutine function returning the bus outcome dict.
    Exceptions are turned into an ``ok=False`` outcome rather than propagating: a
    dropped IM socket is a delivery failure, not a caller error.
    """
    import asyncio

    # Resolve at call time (not as a default arg) so tests can disable the wait.
    waits = _PUSH_RETRY_DELAYS_S if delays is None else delays
    last: dict[str, Any] = {"ok": False, "error": "send_failed"}
    for attempt in range(len(waits) + 1):
        if attempt:
            await asyncio.sleep(waits[attempt - 1])
        try:
            out = await send()
            last = out if isinstance(out, dict) else {"ok": True}
        except Exception as exc:
            logger.warning("push %s attempt %d failed: %s", label, attempt + 1, exc)
            last = {"ok": False, "error": str(exc)[:200]}
            continue
        if last.get("ok", True):
            return last
    return last


class ChannelService:
    """Manages the lifecycle of all configured IM channels.

    Reads configuration from ``config.yaml`` under the ``channels`` key,
    instantiates enabled channels, and starts the ChannelManager dispatcher.
    """

    def __init__(self, channels_config: dict[str, Any] | None = None) -> None:
        self.bus = MessageBus()
        self.store = ChannelStore()
        config = dict(channels_config or {})
        langgraph_url = _resolve_service_url(
            config,
            "langgraph_url",
            _CHANNELS_LANGGRAPH_URL_ENV,
            DEFAULT_LANGGRAPH_URL,
            fallback_env_key="EVOFLOW_LANGGRAPH_URL",
        )
        gateway_url = _resolve_service_url(
            config,
            "gateway_url",
            _CHANNELS_GATEWAY_URL_ENV,
            DEFAULT_GATEWAY_URL,
            fallback_env_key="EVOFLOW_GATEWAY_URL",
        )
        default_session = config.pop("session", None)
        channel_sessions = {name: channel_config.get("session") for name, channel_config in config.items() if isinstance(channel_config, dict)}
        # IM fan-out: many employee bots chat in parallel. Default 64; override with
        # EVOFLOW_CHANNELS_MAX_CONCURRENCY (clamp 1..512). Per-chat locks still serialize
        # the same conversation; this only caps distinct chats running together.
        max_concurrency = 64
        raw_conc = str(os.environ.get("EVOFLOW_CHANNELS_MAX_CONCURRENCY") or "").strip()
        if raw_conc.isdigit():
            max_concurrency = max(1, min(int(raw_conc), 512))
        self.manager = ChannelManager(
            bus=self.bus,
            store=self.store,
            langgraph_url=langgraph_url,
            gateway_url=gateway_url,
            max_concurrency=max_concurrency,
            default_session=default_session if isinstance(default_session, dict) else None,
            channel_sessions=channel_sessions,
        )
        logger.info("ChannelService: IM → LangGraph %s, channels gateway callbacks %s", langgraph_url, gateway_url)
        self._channels: dict[str, Any] = {}  # name -> Channel instance
        self._config = config
        self._running = False

    def _merged_channels_section(self) -> dict[str, Any]:
        """Build full ``channels`` subtree for YAML: service state + non-channel keys (urls, session)."""
        from evoflow.config.app_config import get_app_config

        cfg = get_app_config()
        merged = copy.deepcopy(cfg.model_dump(mode="json").get("channels") or {})
        for name, entry in self._config.items():
            if isinstance(entry, dict):
                merged[name] = copy.deepcopy(entry)
        return merged

    def _persist_channels_db(self) -> bool:
        """Write merged ``channels`` to SQLite and refresh in-memory :class:`AppConfig`."""
        try:
            from evoflow.config.app_config import update_channels_section_and_save

            update_channels_section_and_save(self._merged_channels_section())
            return True
        except Exception:
            logger.exception("Failed to persist channels to SQLite")
            return False

    @classmethod
    def from_app_config(cls) -> ChannelService:
        """Create a ChannelService from the application config."""
        channels_config = resolve_channels_config_from_app()
        return cls(channels_config=channels_config)

    async def start(self) -> None:
        """Start the manager and all enabled channels (channels start in background)."""
        if self._running:
            return

        await self.manager.start()

        # 初始化飞书流式桥接器（用于子任务输出）
        try:
            from app.channels.feishu_stream_bridge import init_feishu_stream_bridge

            init_feishu_stream_bridge(self.bus)
            logger.info("Feishu stream bridge initialized")
        except Exception:
            logger.warning("Failed to initialize feishu stream bridge", exc_info=True)

        # 所有渠道以异步后台任务启动，不阻塞 Gateway lifespan。
        # 某些渠道（如飞书 WebSocket）可能因网络超时/指数退避耗时数分钟，
        # await 会延迟 Gateway 就绪，影响桌面客户端首次请求体验。
        self._background_tasks: list[asyncio.Task[None]] = []
        for name, channel_config in self._config.items():
            if not isinstance(channel_config, dict):
                continue
            if not channel_config.get("enabled", False):
                logger.info("Channel %s is disabled, skipping", name)
                continue

            task = asyncio.create_task(
                self._background_start_channel(name, channel_config),
                name=f"channel-start-{name}",
            )
            self._background_tasks.append(task)
            logger.info("Channel %s starting in background", name)

        self._running = True
        logger.info(
            "ChannelService started (%d background channel tasks)",
            len(self._background_tasks),
        )

    async def _background_start_channel(self, name: str, config: dict[str, Any]) -> None:
        """Start a single channel as a background task, logging errors without propagating."""
        try:
            await self._start_channel(name, config)
        except Exception:
            logger.exception("Background channel %s failed to start", name)

    async def stop(self) -> None:
        """Stop all channels and the manager."""
        # Wait for background start tasks to finish (timeout per task)
        for task in getattr(self, "_background_tasks", []):
            if not task.done():
                try:
                    await asyncio.wait_for(task, timeout=10.0)
                except TimeoutError:
                    logger.warning("Background channel start task %s timed out", task.get_name())
                except Exception:
                    pass
        for name, channel in list(self._channels.items()):
            try:
                await channel.stop()
                logger.info("Channel %s stopped", name)
            except Exception:
                logger.exception("Error stopping channel %s", name)
        self._channels.clear()

        await self.manager.stop()
        self._running = False
        logger.info("ChannelService stopped")

    async def _stop_channel_family(self, name: str) -> None:
        """Stop primary ``name`` and all dedicated ``name:<account_id>`` instances."""
        keys = [
            key
            for key in list(self._channels)
            if key == name or key.startswith(f"{name}:")
        ]
        for key in keys:
            try:
                await self._channels[key].stop()
            except Exception:
                logger.exception("Error stopping channel %s", key)
            self._channels.pop(key, None)

    async def stop_account_instance(self, platform: str, account_id: str) -> bool:
        """Stop one dedicated ``platform:account_id`` WS (employee bot zombie)."""
        name = str(platform or "").strip()
        aid = str(account_id or "").strip()
        if not name or not aid:
            return False
        key = f"{name}:{aid}"
        ch = self._channels.get(key)
        if ch is None:
            return False
        try:
            await ch.stop()
        except Exception:
            logger.exception("Error stopping channel instance %s", key)
        self._channels.pop(key, None)
        # Drop from in-memory accounts so get/bound_accounts cannot re-list it
        # before the next persist/restart.
        cfg = self._config.get(name)
        if isinstance(cfg, dict):
            accounts = cfg.get("accounts")
            if isinstance(accounts, dict) and aid in accounts:
                accounts = dict(accounts)
                accounts.pop(aid, None)
                cfg = dict(cfg)
                cfg["accounts"] = accounts
                self._config[name] = cfg
        logger.info("Channel instance stopped: %s", key)
        return True

    def schedule_stop_account_instance(self, platform: str, account_id: str) -> None:
        """Fire-and-forget stop from sync delete paths (employees.delete)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        loop.create_task(
            self.stop_account_instance(platform, account_id),
            name=f"stop-channel:{platform}:{account_id}",
        )

    async def restart_channel(self, name: str) -> bool:
        """Restart a specific channel. Returns True if successful."""
        await self._stop_channel_family(name)

        config = self._config.get(name)
        if not config or not isinstance(config, dict):
            logger.warning("No config for channel %s", name)
            return False

        return await self._start_channel(name, config)

    async def set_channel_enabled(self, name: str, enabled: bool) -> bool:
        """Enable or disable a specific channel. Returns True if successful."""
        config = self._config.get(name)
        if not config or not isinstance(config, dict):
            logger.warning("No config for channel %s", name)
            return False

        # Update config
        config["enabled"] = enabled
        self._config[name] = config

        if not self._persist_channels_db():
            return False

        # If channel is currently running, restart it with new enabled state
        family_running = any(
            key == name or key.startswith(f"{name}:") for key in self._channels
        )
        if enabled and not family_running:
            return await self._start_channel(name, config)
        elif not enabled and family_running:
            try:
                await self._stop_channel_family(name)
            except Exception:
                logger.exception("Error stopping channel %s", name)
                return False

        return True

    def get_channel_config(self, name: str) -> tuple[dict[str, Any] | None, bool, bool]:
        """Get the configuration of a specific channel. Returns (config, enabled, running)."""
        config = self._config.get(name)
        if not config:
            return None, False, False

        enabled = isinstance(config, dict) and config.get("enabled", False)
        running = name in self._channels and self._channels[name].is_running
        return config, enabled, running

    async def update_channel_config(self, name: str, new_config: dict[str, Any]) -> bool:
        """Update the configuration of a specific channel. Returns True if successful."""
        config = self._config.get(name)

        # If channel doesn't exist in config, create a new entry
        if not config or not isinstance(config, dict):
            logger.info("Channel %s not found in config, creating new entry", name)
            config = {"enabled": False}
            self._config[name] = config

        # Update config
        config.update(new_config)
        self._config[name] = config

        if not self._persist_channels_db():
            return False

        # Persist first, restart off the request path. Awaiting stop+start of
        # Feishu (multi-account WS rebuild) held the Gateway event loop ~20s
        # (stream_block_suspect on PUT /api/channels/feishu/config) and froze
        # the whole UI while chats were open.
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(
                self._restart_channel_family_bg(name, dict(config)),
                name=f"channel-restart:{name}",
            )
        except RuntimeError:
            # No running loop (sync/tests): fall back to inline restart.
            await self._restart_channel_family_bg(name, dict(config))
        return True

    async def _restart_channel_family_bg(self, name: str, config: dict[str, Any]) -> None:
        try:
            await self._stop_channel_family(name)
            if config.get("enabled", False):
                ok = await self._start_channel(name, config)
                if not ok:
                    logger.warning("channel restart start returned False name=%s", name)
        except Exception:
            logger.exception("channel restart failed name=%s", name)

    @staticmethod
    def _account_bot_id(platform: str, acc: dict[str, Any]) -> str:
        if not isinstance(acc, dict):
            return ""
        if platform == "feishu":
            return str(acc.get("app_id") or acc.get("bot_id") or "").strip()
        if platform == "weixin":
            # weixin slots are keyed by the iLink account_id; both spellings occur
            # (table rows use bot_id, legacy JSON uses account_id).
            return str(acc.get("bot_id") or acc.get("account_id") or "").strip()
        return str(acc.get("bot_id") or acc.get("app_id") or "").strip()

    @staticmethod
    def _account_bot_secret(platform: str, acc: dict[str, Any]) -> str:
        if not isinstance(acc, dict):
            return ""
        if platform == "feishu":
            return str(acc.get("app_secret") or acc.get("secret") or "").strip()
        if platform == "weixin":
            return str(acc.get("token") or acc.get("bot_token") or acc.get("secret") or "").strip()
        return str(acc.get("secret") or acc.get("app_secret") or "").strip()

    def _dedupe_accounts_by_bot_id(
        self,
        platform: str,
        accounts: list[tuple[str, dict[str, Any]]],
    ) -> list[tuple[str, dict[str, Any]]]:
        """Keep a single channel instance per bot/app id (prefer role that owns it)."""
        if len(accounts) <= 1:
            return accounts
        owners: dict[str, str] = {}
        if platform == "feishu":
            try:
                from evoflow.proactive.feishu_binding import find_agent_code_for_feishu_app_id

                for _code, acc in accounts:
                    bid = self._account_bot_id(platform, acc)
                    if not bid or bid in owners:
                        continue
                    owner = str(find_agent_code_for_feishu_app_id(bid) or "").strip()
                    if owner:
                        owners[bid] = owner
            except Exception:
                logger.debug("[ChannelService] feishu owner map for dedupe failed", exc_info=True)

        chosen: dict[str, tuple[str, dict[str, Any]]] = {}
        passthrough: list[tuple[str, dict[str, Any]]] = []
        for code, acc in accounts:
            bid = self._account_bot_id(platform, acc)
            if not bid:
                passthrough.append((code, acc))
                continue
            prefer = str(owners.get(bid) or "").strip()
            if bid not in chosen:
                chosen[bid] = (code, acc)
                continue
            prev_code, _prev_acc = chosen[bid]
            if prefer and code == prefer and prev_code != prefer:
                logger.warning(
                    "[ChannelService] %s: drop duplicate bot_id=%s account=%s (keep owner=%s)",
                    platform,
                    bid,
                    prev_code,
                    code,
                )
                chosen[bid] = (code, acc)
            else:
                logger.warning(
                    "[ChannelService] %s: drop duplicate bot_id=%s account=%s (keep=%s)",
                    platform,
                    bid,
                    code,
                    prev_code,
                )
        return list(chosen.values()) + passthrough

    @staticmethod
    def _employee_role_exists(agent_code: str) -> bool:
        """True when ``agent_code`` is still a proactive employee role."""
        code = str(agent_code or "").strip()
        if not code:
            return False
        try:
            from evoflow.proactive.repositories import ProactiveRepository

            return ProactiveRepository.get_role(code) is not None
        except Exception:
            logger.debug(
                "[ChannelService] role existence check failed code=%s",
                code,
                exc_info=True,
            )
            # Fail open only for unexpected infra errors — prefer not to drop
            # live bots if the proactive DB is momentarily unavailable.
            return True

    def _absorb_weixin_flat_account(self, config: dict[str, Any]) -> None:
        """One-time migration: weixin flat credentials → ``evoflow_bot_bindings`` row.

        Pre-multi-account installs stored the single binding as flat keys
        (``account_id`` / ``token`` / ``base_url``) at ``channels.weixin`` top
        level. Absorb them as the first account (empty ``agent_code`` = 主智能体,
        preserving the existing routing). Idempotent: skipped when the bot_id
        already has a binding row.
        """
        try:
            if not isinstance(config, dict):
                return
            bid = str(config.get("account_id") or "").strip()
            token = str(config.get("token") or config.get("bot_token") or "").strip()
            if not bid or not token:
                return
            from evoflow.persistence.config_repositories import get_bot_binding, upsert_bot_binding

            if get_bot_binding("weixin", bid) is not None:
                return
            base_url = str(config.get("base_url") or "").strip()
            upsert_bot_binding(
                platform="weixin",
                bot_id=bid,
                agent_code="",
                bot_secret=token,
                workspace_root="",
                session_config=({"base_url": base_url} if base_url else {}),
                enabled=True,
                bound_at="",
            )
            logger.info(
                "[ChannelService] weixin: absorbed legacy flat binding account=%s into evoflow_bot_bindings",
                bid,
            )
        except Exception:
            logger.exception("[ChannelService] weixin: failed to absorb legacy flat binding")

    def _migrate_legacy_accounts_to_table(self, platform: str, legacy_accounts: dict[str, Any]) -> None:
        """One-time migration: copy legacy JSON accounts → evoflow_bot_bindings table.

        Never re-upsert bindings for deleted employees. Deduping only by
        ``bot_id`` used to resurrect zombies after ``employees.delete`` cleared
        the table but stale ``config.accounts`` (or memory) still held the slot
        (2026-11-08 / 2026-11-10 product-support).
        """
        if not legacy_accounts:
            return
        try:
            from evoflow.persistence.config_repositories import upsert_bot_binding, list_bot_bindings

            existing_rows = list_bot_bindings(platform, enabled_only=False)
            existing_bot_ids = {r["bot_id"] for r in existing_rows}
            existing_codes = {
                str(r.get("agent_code") or "").strip()
                for r in existing_rows
                if str(r.get("agent_code") or "").strip()
            }
            count = 0
            skipped_orphan = 0
            for agent_code, acc in legacy_accounts.items():
                if not isinstance(acc, dict):
                    continue
                code = str(agent_code or "").strip()
                if platform == "weixin":
                    # weixin accounts are keyed by iLink account_id; the employee
                    # code (may be empty = 主智能体) rides inside the entry.
                    code = str(acc.get("agent_code") or "").strip()
                bid = self._account_bot_id(platform, acc)
                secret = self._account_bot_secret(platform, acc)
                if not bid or bid in existing_bot_ids:
                    continue
                if code and code in existing_codes:
                    continue
                if code and not self._employee_role_exists(code):
                    skipped_orphan += 1
                    logger.info(
                        "[ChannelService] skip legacy migrate for deleted role platform=%s agent=%s bot_id=%s",
                        platform,
                        code,
                        bid,
                    )
                    continue
                upsert_bot_binding(
                    platform=platform,
                    bot_id=bid,
                    agent_code=code,
                    bot_secret=secret,
                    workspace_root="",
                    session_config=acc.get("session") or {},
                    enabled=bool(acc.get("enabled", True)),
                    bound_at="",
                )
                existing_bot_ids.add(bid)
                if code:
                    existing_codes.add(code)
                count += 1
            if count or skipped_orphan:
                logger.info(
                    "[ChannelService] migrated %d legacy %s account(s) to evoflow_bot_bindings (skipped_orphan=%d)",
                    count,
                    platform,
                    skipped_orphan,
                )
        except Exception:
            logger.exception("[ChannelService] failed to migrate legacy accounts for %s", platform)

    async def _start_channel(self, name: str, config: dict[str, Any]) -> bool:
        """Instantiate and start a single channel.

        Channels that support ``config.accounts`` (per-employee bots) are
        expanded into one channel instance per account. Each instance receives
        its own ``account_id`` so inbound messages can be routed to the
        employee agent. The primary bot (``account_id == ""``) is always
        started when ``bot_id``/``secret`` (or channel equivalent) is
        populated, even if accounts are also defined.

        New per-employee channels (wecom, feishu) read accounts from
        ``evoflow_bot_bindings`` first; legacy JSON in config is used as a
        fallback and migrated on first read.
        """
        import_path = _CHANNEL_REGISTRY.get(name)
        if not import_path:
            logger.warning("Unknown channel type: %s", name)
            return False

        try:
            from evoflow.reflection import resolve_class

            channel_cls = resolve_class(import_path, base_class=None)
        except Exception:
            logger.exception("Failed to import channel class for %s", name)
            return False

        accounts: list[tuple[str, dict[str, Any]]] = []

        # New path: load from evoflow_bot_bindings (flat table), then merge any
        # leftover legacy config.accounts that the table does not cover yet.
        # (Table-only load used to drop config.accounts when ecommerce was bound
        # but douyin-analyst still lived only in JSON — inbound tagged emp-…
        # while no feishu:emp instance registered outbound.)
        if name in PER_EMPLOYEE_ACCOUNT_CHANNELS:
            from evoflow.persistence.config_repositories import list_bot_bindings

            if name == "weixin":
                # weixin stores its legacy single binding as flat keys
                # (account_id/token/base_url) at the channel top level. Absorb it
                # as the first account so the generic table path starts one
                # ``weixin:<account_id>`` instance. There is deliberately NO
                # separate primary instance for weixin — every iLink bot has a
                # non-empty account_id, and starting both would double-poll the
                # same token.
                self._absorb_weixin_flat_account(config)
            table_bindings = list_bot_bindings(name)
            seen_codes: set[str] = set()
            seen_bot_ids: set[str] = set()
            if table_bindings:
                for row in table_bindings:
                    code = str(row.get("agent_code") or "").strip()
                    bid = str(row.get("bot_id") or "").strip()
                    if name == "weixin":
                        # Slot key = iLink account_id: many rows may share the
                        # empty agent_code (= 主智能体), so agent_code cannot be
                        # the slot key here (unlike feishu/wecom).
                        accounts.append((bid, {
                            "bot_id": row["bot_id"],
                            "account_id": row["bot_id"],
                            "token": row["bot_secret"],
                            "base_url": str((row.get("session_config") or {}).get("base_url") or ""),
                            "agent_code": code,
                            "enabled": row["enabled"],
                            "session": row.get("session_config") or {},
                        }))
                    else:
                        accounts.append((code, {
                            "bot_id": row["bot_id"],
                            "secret": row["bot_secret"],
                            "app_id": row["bot_id"] if name == "feishu" else "",
                            "app_secret": row["bot_secret"] if name == "feishu" else "",
                            "enabled": row["enabled"],
                            "session": row.get("session_config") or {},
                        }))
                    if code:
                        seen_codes.add(code)
                    if bid:
                        seen_bot_ids.add(bid)
                logger.info(
                    "[ChannelService] %s: loaded %d bot binding(s) from evoflow_bot_bindings",
                    name, len(accounts),
                )
            accounts_cfg = config.get("accounts") if isinstance(config, dict) else None
            if isinstance(accounts_cfg, dict):
                merged_legacy = 0
                dropped_orphan = 0
                scrubbed_accounts = dict(accounts_cfg)
                for aid, entry in list(accounts_cfg.items()):
                    aid_str = str(aid or "").strip()
                    if not aid_str or not isinstance(entry, dict):
                        continue
                    # Drop JSON slots for employees that no longer exist so
                    # restart cannot rehydrate zombies into bot_bindings.
                    # weixin slots are iLink account ids, not employee codes —
                    # the role-exists check would scrub every live binding.
                    if name != "weixin" and not self._employee_role_exists(aid_str):
                        scrubbed_accounts.pop(aid_str, None)
                        dropped_orphan += 1
                        continue
                    bid = self._account_bot_id(name, entry)
                    if aid_str in seen_codes or (bid and bid in seen_bot_ids):
                        continue
                    accounts.append((aid_str, entry))
                    seen_codes.add(aid_str)
                    if bid:
                        seen_bot_ids.add(bid)
                    merged_legacy += 1
                if dropped_orphan:
                    # Persist scrub so the next restart does not keep re-reading
                    # deleted employee slots from evoflow_channel_configs JSON.
                    try:
                        cfg_mut = dict(config)
                        cfg_mut["accounts"] = scrubbed_accounts
                        self._config[name] = cfg_mut
                        self._persist_channels_db()
                        logger.info(
                            "[ChannelService] %s: scrubbed %d orphan config.accounts (deleted roles)",
                            name,
                            dropped_orphan,
                        )
                    except Exception:
                        logger.exception(
                            "[ChannelService] %s: failed to persist orphan accounts scrub",
                            name,
                        )
                if merged_legacy:
                    logger.info(
                        "[ChannelService] %s: merged %d legacy config.accounts not in table",
                        name,
                        merged_legacy,
                    )
                # Migrate any legacy accounts still missing from the table.
                migrate_src = scrubbed_accounts if dropped_orphan else dict(accounts_cfg or {})
                if not table_bindings and accounts:
                    self._migrate_legacy_accounts_to_table(name, migrate_src)
                elif merged_legacy:
                    self._migrate_legacy_accounts_to_table(name, migrate_src)
            # One Feishu/WeCom bot_id may only drive one WS. Duplicate slots (wrong
            # QR bind left stale JSON / table rows) would load-balance events across
            # employees and look like 串台 with empty bot_id in ops.
            accounts = self._dedupe_accounts_by_bot_id(name, accounts)
            # Also start the primary bot if it has credentials. weixin never starts
            # a primary instance (its flat credentials were absorbed into the
            # account list above); only if absorption produced nothing do we fall
            # back to the legacy single-instance start.
            if _channel_has_primary_credentials(name, config) and (name != "weixin" or not accounts):
                await self._start_channel_instance(name, channel_cls, config, account_id="", instance_key=name)
            # An account claiming the channel-wide primary bot's own id must not
            # start a second instance on the same token (double long-poll / WS).
            # weixin is exempt: it has no primary instance — its flat legacy
            # keys describe the SAME account that was absorbed into ``accounts``.
            primary_bid = "" if name == "weixin" else self._account_bot_id(name, config)
            for aid, acc_cfg in accounts:
                merged_cfg = _merge_account_config(name, config, acc_cfg)
                acc_bid = self._account_bot_id(name, acc_cfg)
                # An account entry without its OWN bot id must never inherit the
                # channel-wide credentials: it would start a second instance on
                # the primary bot's token (double long-poll / double WS).
                if not _channel_has_primary_credentials(name, merged_cfg) or not acc_bid:
                    logger.warning("Account %s on channel %s has missing credentials, skipping", aid, name)
                    continue
                if primary_bid and acc_bid == primary_bid:
                    logger.warning(
                        "Account %s on channel %s shares the primary bot id (%s), skipping",
                        aid, name, primary_bid,
                    )
                    continue
                await self._start_channel_instance(name, channel_cls, merged_cfg, account_id=aid, instance_key=f"{name}:{aid}")
            return True

        # Legacy path for channels without per-employee accounts.
        accounts_cfg = config.get("accounts") if isinstance(config, dict) else None
        if isinstance(accounts_cfg, dict):
            for aid, entry in accounts_cfg.items():
                aid_str = str(aid or "").strip()
                if not aid_str or not isinstance(entry, dict):
                    continue
                accounts.append((aid_str, entry))

        if accounts:
            # Start primary (account_id == "") once if its own credentials are present.
            if _channel_has_primary_credentials(name, config):
                await self._start_channel_instance(name, channel_cls, config, account_id="", instance_key=name)
            # Start one instance per account.
            for aid, acc_cfg in accounts:
                merged_cfg = _merge_account_config(name, config, acc_cfg)
                # Same own-bot-id guard as the per-employee branch above — an
                # account entry without its own bot id must not inherit the
                # channel-wide credentials (double instance on one token).
                if not _channel_has_primary_credentials(name, merged_cfg) or not self._account_bot_id(name, acc_cfg):
                    logger.warning("Account %s on channel %s has missing credentials, skipping", aid, name)
                    continue
                await self._start_channel_instance(name, channel_cls, merged_cfg, account_id=aid, instance_key=f"{name}:{aid}")
            return True

        # Single-instance path (no accounts).
        return await self._start_channel_instance(name, channel_cls, config, account_id="", instance_key=name)

    async def _start_channel_instance(
        self,
        name: str,
        channel_cls: Any,
        config: dict[str, Any],
        *,
        account_id: str,
        instance_key: str,
    ) -> bool:
        try:
            channel = channel_cls(bus=self.bus, config=config, account_id=account_id) if account_id else channel_cls(bus=self.bus, config=config)
            channel.store = self.store
            if name == "feishu":
                channel._claude_code_chat_mode = self.manager._claude_code_chat_mode
            await channel.start()
            self._channels[instance_key] = channel
            logger.info("Channel %s started (account_id=%s)", instance_key, account_id or "-")
            return True
        except TypeError as exc:
            # Backwards compat: channel class doesn't accept ``account_id`` kwarg.
            if "account_id" not in str(exc):
                raise
            try:
                channel = channel_cls(bus=self.bus, config=config)
                channel.store = self.store
                if name == "feishu":
                    channel._claude_code_chat_mode = self.manager._claude_code_chat_mode
                await channel.start()
                self._channels[instance_key] = channel
                logger.info("Channel %s started (legacy, no account_id)", instance_key)
                return True
            except Exception:
                logger.exception("Failed to start channel %s", instance_key)
                return False
        except Exception:
            logger.exception("Failed to start channel %s", instance_key)
            return False

    def get_status(self) -> dict[str, Any]:
        """Return status information for all channels."""
        channels_status = {}
        for name in _CHANNEL_REGISTRY:
            config = self._config.get(name, {})
            enabled = isinstance(config, dict) and config.get("enabled", False)
            # Channel is "running" if the primary key or any per-account instance is running.
            running = (
                name in self._channels and self._channels[name].is_running
            ) or any(
                k.startswith(f"{name}:") and getattr(self._channels[k], "is_running", False)
                for k in self._channels
            )
            # Count bound instances (multi-account expansion).
            bound_running = [
                k[len(name) + 1 :]
                for k in self._channels
                if k.startswith(f"{name}:") and getattr(self._channels[k], "is_running", False)
            ]
            entry: dict[str, Any] = {"enabled": enabled, "running": running}
            if bound_running:
                entry["bound_accounts"] = sorted(bound_running)
            channels_status[name] = entry
        return {
            "service_running": self._running,
            "channels": channels_status,
        }

    async def feishu_push_markdown(
        self,
        receive_id: str,
        text: str,
        *,
        receive_id_type: str = "chat_id",
        account_id: str = "",
    ) -> None:
        """Send a proactive Feishu card message using the running Feishu channel.

        Resolves the bot through :meth:`get_account_channel` so multi-account
        setups work: the old code read the bare ``"feishu"`` slot, which never
        exists when each bot runs as ``feishu:<account_id>``.
        """
        channel = self.get_account_channel("feishu", account_id)
        if channel is None and not account_id:
            # Many bots online and the caller only knows the target id (chat_id /
            # open_id). A Feishu id belongs to exactly one bot, and a bot that
            # does not own it answers with an API error, so probe the running
            # accounts in order and keep the first success. Without this every
            # automation/goal result push dies on a multi-bot install.
            await self._feishu_push_markdown_any(text, receive_id, receive_id_type)
            return
        if channel is None or not getattr(channel, "is_running", False):
            raise self._unavailable_error("feishu", account_id)
        send = getattr(channel, "send_proactive_markdown", None)
        if send is None:
            raise RuntimeError("Feishu channel does not support proactive push")
        # Stamp the slot this instance actually subscribed (``feishu:<agent_code>``
        # for dedicated employee instances, ``""`` for the multiplexed primary).
        # Omitting it made every dedicated-instance send fail with
        # "Feishu outbound slot not registered (account=-)".
        outcome = await send(
            receive_id,
            text,
            receive_id_type=receive_id_type,
            account_id=str(getattr(channel, "_instance_account_id", "") or account_id or ""),
        )
        # ``send_proactive_markdown`` funnels through ``publish_outbound``, which
        # reports a failed Feishu API call as ``{"ok": False, "error": ...}``
        # instead of raising. Ignoring that return made every caller claim
        # success while nothing was delivered.
        _raise_on_failed_outcome(outcome, receive_id)

    def _feishu_probe_account_order(self) -> list[str]:
        """Running Feishu accounts with the learned automation bot first.

        Alphabetical probe (``aigc-…`` before ``sales-bot``) made ops look like
        the system was intentionally blasting the same card from every employee
        bot; the learned account owns the default automation chat and usually
        succeeds on the first try.
        """
        running = self.running_accounts("feishu")
        if not running:
            return []
        learned = ""
        try:
            from app.channels.feishu_automation_learned_chat import (
                read_learned_feishu_automation_account_id,
            )

            learned = str(read_learned_feishu_automation_account_id() or "").strip()
        except Exception:
            logger.debug("feishu probe: learned account unavailable", exc_info=True)
        if learned and learned in running:
            return [learned] + [a for a in running if a != learned]
        return list(running)

    async def _feishu_push_markdown_any(
        self, text: str, receive_id: str, receive_id_type: str
    ) -> None:
        """Try running Feishu bots until one can deliver to ``receive_id``.

        Probe misses are not written to the channel push log (``audit_failures=False``)
        so ops does not show a cascade of 「失败发送失败」 under every wrong bot.
        """
        running = self._feishu_probe_account_order()
        if not running:
            raise RuntimeError("Channel feishu is not running")
        errors: list[str] = []
        for aid in running:
            channel = self.get_account_channel("feishu", aid)
            send = getattr(channel, "send_proactive_markdown", None) if channel else None
            if send is None:
                continue
            try:
                outcome = await send(
                    receive_id,
                    text,
                    receive_id_type=receive_id_type,
                    account_id=str(getattr(channel, "_instance_account_id", "") or aid),
                    audit_failures=False,
                )
                _raise_on_failed_outcome(outcome, receive_id)
            except Exception as exc:  # wrong bot for this id (or transient)
                errors.append(f"{aid}: {exc}")
                continue
            logger.info("feishu proactive markdown delivered via account %s", aid)
            return
        raise RuntimeError(
            "No running Feishu account could deliver to "
            f"{receive_id}: " + ("; ".join(errors) if errors else "no accounts tried")
        )

    def running_accounts(self, name: str) -> list[str]:
        """Account ids currently running for ``name`` (``[]`` when only a bare slot)."""
        prefix = f"{name}:"
        return sorted(
            key[len(prefix):]
            for key, ch in self._channels.items()
            if key.startswith(prefix) and getattr(ch, "is_running", False)
        )

    def get_account_channel(self, name: str, account_id: str = "") -> Any | None:
        """Return the running channel instance to send through.

        Multi-account channels start one instance per account keyed
        ``"<name>:<account_id>"`` and register **no** bare ``<name>`` slot.
        Proactive sends must target the instance that owns the bot token — one
        bot = one iLink session — otherwise the context_token cache and the bot
        credential belong to different accounts.

        With no ``account_id`` (the common proactive case) resolution order is:
        bare slot → channel-wide configured ``account_id`` → the only running
        account. An ambiguous multi-account channel returns ``None`` on purpose:
        guessing a bot would send from the wrong identity, so the caller must
        name one (``running_accounts()`` lists them for the error message).
        """
        if not name:
            return None

        def _running(key: str) -> Any | None:
            ch = self._channels.get(key)
            return ch if ch is not None and getattr(ch, "is_running", False) else None

        if account_id:
            return _running(f"{name}:{account_id}")

        ch = _running(name)
        if ch is not None:
            return ch

        configured = getattr(self, "_config", {}).get(name, {})
        default_aid = ""
        if isinstance(configured, dict):
            default_aid = str(configured.get("account_id") or "").strip()
        if default_aid:
            ch = _running(f"{name}:{default_aid}")
            if ch is not None:
                return ch

        running = self.running_accounts(name)
        if len(running) == 1:
            return _running(f"{name}:{running[0]}")
        return None

    def _unavailable_error(self, name: str, account_id: str = "") -> RuntimeError:
        """Build the right error for a failed account/channel resolution.

        Distinguishes three very different situations so callers can react:

        * nothing running for the channel -> plain ``RuntimeError`` (real outage:
          retrying is pointless until the channel starts);
        * a named ``account_id`` that is not running -> plain ``RuntimeError``;
        * several accounts running but nobody named -> ``ChannelAccountAmbiguous``
          (the channel is healthy; the caller just has to pick a bot).
        """
        running = self.running_accounts(name)
        if account_id:
            return ChannelAccountNotRunning(name, account_id, running)
        if len(running) > 1:
            return ChannelAccountAmbiguous(name, running)
        return RuntimeError(f"Channel {name} is not running")

    def _describe_unavailable(self, name: str, account_id: str = "") -> str:
        """Error text that tells the caller *which* account slot to pass."""
        return str(self._unavailable_error(name, account_id))

    async def weixin_push_text(self, chat_id: str, text: str, *, account_id: str = "") -> dict[str, Any]:
        """Proactively send a text DM through a running WeChat (iLink) account.

        Unlike inbound replies this has no user message to inherit a
        ``context_token`` from, so delivery depends on the token cached from the
        peer's last message (persisted on disk per account). Callers must treat
        failure as a real outcome: iLink rejects sends to peers who never
        messaged the bot, or whose token has aged out.
        """
        cid = str(chat_id or "").strip()
        body = str(text or "").strip()
        if not cid:
            raise RuntimeError("chat_id is required")
        if not body:
            raise RuntimeError("text is required")

        channel = self.get_account_channel("weixin", account_id)
        if channel is None:
            raise self._unavailable_error("weixin", account_id)

        send = getattr(channel, "send_proactive_text", None)
        if send is None:
            raise RuntimeError("Weixin channel does not support proactive push")
        result = await send(cid, body)
        return result if isinstance(result, dict) else {"ok": True, "chat_id": cid}

    async def _push_text_feishu(
        self,
        cid: str,
        wire_text: str,
        *,
        title: str = "",
        account_id: str = "",
        extra_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Feishu text-only cold push: named bot if given, otherwise probe bots.

        Extracted from :meth:`push_text` so the unnamed-bot probe survives the
        entry-point merge — the legacy ``POST /api/channels/feishu/push`` body
        carries no ``account_id``, and dropping the probe would break every
        existing scheduler on a multi-bot install.
        """
        receive_id_type = str((extra_metadata or {}).get("receive_id_type") or "").strip()
        if not receive_id_type:
            receive_id_type = "chat_id"
            if cid.startswith("ou_"):
                receive_id_type = "open_id"
            elif cid.startswith("on_"):
                receive_id_type = "union_id"

        acct = str(account_id or "").strip()
        channel = self.get_account_channel("feishu", acct) if acct else self.get_account_channel("feishu", "")
        if channel is None or not getattr(channel, "is_running", False):
            if acct:
                # Caller named a bot: never silently switch identity.
                raise self._unavailable_error("feishu", acct)
            running = self.running_accounts("feishu")
            if len(running) <= 1:
                raise self._unavailable_error("feishu", "")
            # Several bots online and nobody named: a Feishu id belongs to exactly
            # one bot, so probe (legacy /feishu/push behaviour, kept on purpose).
            try:
                await self._feishu_push_markdown_any(wire_text, cid, receive_id_type)
            except RuntimeError as exc:
                return {
                    "ok": False,
                    "channel": "feishu",
                    "chat_id": cid,
                    "account_id": "",
                    "delivery": "",
                    "attachments": [],
                    "unresolved_paths": [],
                    "error": str(exc),
                    "hint": (
                        "飞书 API 拒绝或未送达（bot 未进群 / chat_id 无效 / 缺少 scope）；"
                        "用 channels.push_targets 核对目标，或确认 bot 已被拉进该会话。"
                    ),
                }
            return {
                "ok": True,
                "channel": "feishu",
                "chat_id": cid,
                "account_id": "",
                "delivery": "",
                "attachments": [],
                "unresolved_paths": [],
            }
        # publish_outbound hands back a real delivery outcome; ignoring it here
        # would re-introduce the blanket ``ok=True`` this change removes.
        outcome = await channel.send_proactive_markdown(
            cid,
            wire_text,
            receive_id_type=receive_id_type,
            account_id=acct or str(getattr(channel, "_instance_account_id", "") or ""),
            title=title,
            triggered_by="platform",
        )
        out: dict[str, Any] = {
            "ok": True,
            "channel": "feishu",
            "chat_id": cid,
            "account_id": acct,
            "delivery": "",
            "attachments": [],
            "unresolved_paths": [],
        }
        if isinstance(outcome, dict) and not outcome.get("ok", True):
            out["ok"] = False
            out["error"] = str(outcome.get("error") or "send_failed")
            out["delivery"] = str(outcome.get("delivery") or "")
            out["hint"] = (
                "飞书 API 拒绝或未送达（bot 未进群 / chat_id 无效 / 缺少 scope）；"
                "用 channels.push_targets 核对目标，或确认 bot 已被拉进该会话。"
            )
        return out

    async def push_text(
        self,
        name: str,
        chat_id: str,
        text: str,
        *,
        account_id: str = "",
        title: str = "",
        extra_metadata: dict[str, Any] | None = None,
        paths: list[str] | None = None,
        thread_id: str = "",
    ) -> dict[str, Any]:
        """Proactively deliver a text message to an explicit chat on *any* channel.

        Unified entry point for the six channels. Each channel keeps its own
        protocol reality, which the result reports honestly instead of hiding:

        - ``weixin``  — iLink needs a ``context_token`` from the peer's last
          inbound message; no token ⇒ unreachable peer (``hint`` explains it).
        - ``feishu``  — app credentials + chat/open_id; works cold, no inbound
          needed. Cards are the wire format.
        - ``wecom``   — AI-bot websocket may push DMs cold, but groups fall back
          to ``aibot_respond_msg`` which needs a recent inbound req_id.
        - ``dingtalk``— Stream Mode only hands out a ``session_webhook`` on
          inbound and it expires (~2h); cold push is impossible by protocol.
        - ``slack`` / ``telegram`` — bot tokens push cold; no session needed.

        Returns ``{"ok", "channel", "chat_id", "account_id", "error"?, "hint"?}``.
        Raises only for caller errors (unknown channel / missing args); delivery
        failures come back as ``ok=False`` so a caller can log and retry.
        """
        ch = str(name or "").strip().lower()
        cid = str(chat_id or "").strip()
        body = str(text or "").strip()
        if not ch:
            raise RuntimeError("channel name is required")
        if not cid:
            raise RuntimeError("chat_id is required")
        # Attachment-only pushes are legitimate (a chart, a PDF): the body is then
        # synthesised from the filenames below. Only a wholly empty payload is a
        # caller error.
        if not body and not [p for p in (paths or []) if str(p or "").strip()]:
            raise RuntimeError("text is required")

        title_s = str(title or "").strip()
        # Bold header only where markdown is actually rendered. Weixin is
        # plain text (iLink has no rich format), so a title there would reach
        # the user as literal asterisks.
        md_channels = {"feishu", "wecom", "dingtalk", "slack"}
        wire_text = f"**{title_s}**\n\n{body}" if title_s and ch in md_channels else body

        # Same ceiling the deprecated sender enforced: a runaway result body
        # must be truncated with a visible marker, not rejected by the API.
        if len(wire_text) > _MAX_PUSH_MARKDOWN:
            wire_text = wire_text[: _MAX_PUSH_MARKDOWN - 20] + "\n\n…（已截断）"

        # Attachments force the bus path (it owns upload + artifact materialising).
        path_list = [str(p).strip() for p in (paths or []) if str(p or "").strip()]

        # Feishu text-only keeps the card primitive *and* the "unnamed bot on a
        # multi-bot install" probe. The probe must stay: the legacy
        # POST /api/channels/feishu/push body has no ``account_id`` field at all,
        # and a Feishu id belongs to exactly one bot — refusing to guess there
        # would turn a working automation into a 409. Named callers still get a
        # hard error (no silent wrong-identity send).
        if ch == "feishu" and not path_list:
            return await self._push_text_feishu(
                cid, wire_text, title=title_s, account_id=account_id, extra_metadata=extra_metadata
            )

        channel = self.get_account_channel(ch, account_id)
        if channel is None:
            raise self._unavailable_error(ch, account_id)

        # Channels with a dedicated cold-push primitive keep their diagnostics.
        if ch == "weixin":
            result = await self.weixin_push_text(cid, wire_text, account_id=account_id)
            return {**({"channel": "weixin"} if "channel" not in result else {}), **result}

        from app.channels.message_bus import OutboundMessage

        # Attachment materialising mirrors push_to_chosen_target: resolve local
        # paths + remote URLs into real Attachment objects so the channel upload
        # path is the same one conversation replies use.
        attachments: list[Any] = []
        unresolved: list[str] = []
        if path_list:
            try:
                from pathlib import Path as _P

                from app.channels.manager import _resolve_attachments, _resolve_one_attachment

                tid_thread = str(thread_id or "").strip()
                remote = [p for p in path_list if "://" in p]
                local = [p for p in path_list if "://" not in p]
                if tid_thread:
                    attachments = _resolve_attachments(tid_thread, local)
                names = {a.filename.lower() for a in attachments}
                for p in local:
                    if _P(str(p).replace(chr(92), "/")).name.lower() in names:
                        continue
                    att = _resolve_one_attachment(tid_thread, p)
                    if att is not None:
                        attachments.append(att)
                        names.add(att.filename.lower())
                    else:
                        unresolved.append(p)
                for url in remote:
                    try:
                        from app.gateway.channel_result_push import _materialize_remote_attachment

                        att = _materialize_remote_attachment(url)
                    except Exception:
                        att = None
                    if att is not None:
                        attachments.append(att)
                    else:
                        unresolved.append(url)
            except Exception:
                logger.warning("push_text: resolve attachments failed", exc_info=True)
                unresolved = list(path_list)
            if not body and attachments:
                wire_text = "📎 " + "、".join(a.filename for a in attachments)
            elif not wire_text.strip() and not attachments:
                # Nothing deliverable: every path failed to resolve and there is
                # no body. Sending an empty message would look like a success in
                # every audit trail while the user receives nothing.
                return {
                    "ok": False,
                    "channel": ch,
                    "chat_id": cid,
                    "account_id": account_id,
                    "error": "no_deliverable_payload",
                    "hint": "附件全部无法解析（路径不存在/不可下载），且没有正文可发。",
                    "attachments": [],
                    "unresolved_paths": unresolved,
                }

        # Feishu DM ids (ou_/on_) are not chat ids: the bus path would send them
        # as receive_id_type=chat_id and Feishu rejects the card. Stamp the real
        # type so one implementation serves both chat and DM targets.
        meta_extra: dict[str, Any] = dict(extra_metadata or {})
        if ch == "feishu" and not meta_extra.get("receive_id_type"):
            if cid.startswith("ou_"):
                meta_extra["receive_id_type"] = "open_id"
            elif cid.startswith("on_"):
                meta_extra["receive_id_type"] = "union_id"

        msg = OutboundMessage(
            channel_name=ch,
            chat_id=cid,
            thread_id=str(thread_id or "").strip(),
            text=wire_text,
            attachments=attachments,
            is_final=True,
            account_id=account_id,
            metadata={
                "kind": "platform_proactive_push",
                "triggered_by": "platform",
                "account_id": account_id,
                "title": title_s,
                **meta_extra,
            },
        )

        # Transient IM failures were retried twice with backoff by the sender this
        # replaces; dropping that would make the merged entry *worse* at delivery
        # than the deprecated one, so the retry lives here now.
        outcome = await _publish_with_retry(
            f"{ch}/{account_id or 'primary'}", lambda: self.bus.publish_outbound(msg)
        )
        ok = bool(outcome.get("ok")) if isinstance(outcome, dict) else True
        out: dict[str, Any] = {
            "ok": ok,
            "channel": ch,
            "chat_id": cid,
            "account_id": account_id,
            "text_len": len(wire_text or ""),
            "attachments": [a.filename for a in attachments],
            "unresolved_paths": unresolved,
        }
        if not ok:
            out["error"] = str((outcome or {}).get("error") or "send_failed")
            out["delivery"] = str((outcome or {}).get("delivery") or "")
            if ch == "dingtalk":
                out["hint"] = (
                    "钉钉 Stream 机器人只有收到过进线消息才拿得到 session_webhook（约 2 小时过期）；"
                    "没有进线记录的会话无法主动推送，需用户先给机器人发一条消息。"
                )
            elif ch == "wecom":
                out["hint"] = (
                    "企微 AI 机器人走 WebSocket；单聊可冷推，群聊退化为 aibot_respond_msg 需要近期进线的 req_id。"
                    "若 channel 已断开需先在面板重启该渠道。"
                )
        return out


# -- singleton access -------------------------------------------------------

_channel_service: ChannelService | None = None


def get_channel_service() -> ChannelService | None:
    """Get the singleton ChannelService instance (if started)."""
    return _channel_service


async def start_channel_service() -> ChannelService:
    """Create and start the global ChannelService from app config."""
    global _channel_service
    if _channel_service is not None:
        return _channel_service
    _channel_service = ChannelService.from_app_config()
    await _channel_service.start()
    return _channel_service


async def stop_channel_service() -> None:
    """Stop the global ChannelService."""
    global _channel_service
    if _channel_service is not None:
        await _channel_service.stop()
        _channel_service = None
