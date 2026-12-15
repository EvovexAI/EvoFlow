"""Weixin **个人微信** channel — iLink HTTP 长轮询（与 Hermes ``gateway/platforms/weixin.py`` 一致）。

企微 **AI Bot**（WebSocket + ``WECOM_BOT_ID``/``SECRET``）是另一套协议，见 Hermes ``wecom.py``；本模块不是企微适配器。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import mimetypes
import os
import secrets
import struct
import time
import uuid
from pathlib import Path
from typing import Any

from app.channels.base import Channel
from app.channels.feishu_message_format import feishu_outbound_text
from app.channels.message_bus import InboundMessage, InboundMessageType, MessageBus, OutboundMessage, ResolvedAttachment
from app.channels.weixin_setup import ilink_connect_failed_try_ipv4, make_ilink_aiohttp_connector

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants (from hermes-agent iLink reference implementation)
# ---------------------------------------------------------------------------

ILINK_BASE_URL = "https://ilinkai.weixin.qq.com"
WEIXIN_CDN_BASE_URL = "https://novac2c.cdn.weixin.qq.com/c2c"
ILINK_APP_ID = "bot"
ILINK_APP_CLIENT_VERSION = (2 << 16) | (2 << 8) | 0
CHANNEL_VERSION = "2.2.0"

EP_GET_UPDATES = "ilink/bot/getupdates"
EP_SEND_MESSAGE = "ilink/bot/sendmessage"
EP_SEND_TYPING = "ilink/bot/sendtyping"
EP_GET_CONFIG = "ilink/bot/getconfig"
EP_GET_UPLOAD_URL = "ilink/bot/getuploadurl"

LONG_POLL_TIMEOUT_MS = 35_000
API_TIMEOUT_MS = 15_000
CONFIG_TIMEOUT_MS = 10_000

SESSION_EXPIRED_ERRCODE = -14
RATE_LIMIT_ERRCODE = -2
MAX_SEND_RETRIES = 5
MAX_CONSECUTIVE_FAILURES = 3
RETRY_DELAY_SECONDS = 2
BACKOFF_DELAY_SECONDS = 30
MESSAGE_DEDUP_TTL_SECONDS = 300

# Message item types
ITEM_TEXT = 1
ITEM_IMAGE = 2
ITEM_VOICE = 3
ITEM_FILE = 4
ITEM_VIDEO = 5

MSG_TYPE_USER = 1
MSG_TYPE_BOT = 2
MSG_STATE_FINISH = 2

TYPING_START = 1
TYPING_STOP = 2

TYPING_START = 1
TYPING_STOP = 2

# Media types for upload
MEDIA_IMAGE = 1
MEDIA_VIDEO = 2
MEDIA_FILE = 3
MEDIA_VOICE = 4


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _safe_id(value: str | None, keep: int = 8) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "?"
    return raw[:keep] if len(raw) > keep else raw


def _json_dumps(payload: dict[str, Any]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _random_wechat_uin() -> str:
    value = struct.unpack(">I", secrets.token_bytes(4))[0]
    return base64.b64encode(str(value).encode("utf-8")).decode("ascii")


def _ilink_headers(token: str | None, body: str) -> dict[str, str]:
    headers = {
        "Content-Type": "application/json",
        "AuthorizationType": "ilink_bot_token",
        "Content-Length": str(len(body.encode("utf-8"))),
        "X-WECHAT-UIN": _random_wechat_uin(),
        "iLink-App-Id": ILINK_APP_ID,
        "iLink-App-ClientVersion": str(ILINK_APP_CLIENT_VERSION),
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _pkcs7_pad(data: bytes, block_size: int = 16) -> bytes:
    pad_len = block_size - (len(data) % block_size)
    return data + bytes([pad_len] * pad_len)


def _aes128_ecb_encrypt(plaintext: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.backends import default_backend
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    cipher = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
    encryptor = cipher.encryptor()
    return encryptor.update(_pkcs7_pad(plaintext)) + encryptor.finalize()


def _aes128_ecb_decrypt(ciphertext: bytes, key: bytes) -> bytes:
    from cryptography.hazmat.backends import default_backend
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    cipher = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend())
    decryptor = cipher.decryptor()
    padded = decryptor.update(ciphertext) + decryptor.finalize()
    if not padded:
        return padded
    pad_len = padded[-1]
    if 1 <= pad_len <= 16 and padded.endswith(bytes([pad_len]) * pad_len):
        return padded[:-pad_len]
    return padded


def _aes_padded_size(size: int) -> int:
    return ((size + 1 + 15) // 16) * 16


def _parse_aes_key(aes_key_b64: str) -> bytes:
    decoded = base64.b64decode(aes_key_b64)
    if len(decoded) == 16:
        return decoded
    if len(decoded) == 32:
        text = decoded.decode("ascii", errors="ignore")
        if text and all(ch in "0123456789abcdefABCDEF" for ch in text):
            return bytes.fromhex(text)
    raise ValueError(f"unexpected aes_key format ({len(decoded)} decoded bytes)")


def _extract_text(item_list: list[dict[str, Any]]) -> str:
    """Extract text content from iLink message item_list."""
    for item in item_list:
        if item.get("type") == ITEM_TEXT:
            text = str((item.get("text_item") or {}).get("text") or "")
            # Handle quoted/ref messages
            ref = item.get("ref_msg") or {}
            ref_item = ref.get("message_item") or {}
            if ref_item:
                ref_text = _extract_text([ref_item])
                ref_title = ref.get("title") or ""
                if ref_title or ref_text:
                    parts = [p for p in [ref_title, ref_text] if p]
                    text = f"[引用: {' | '.join(parts)}]\n{text}".strip()
            return text
    # Voice with transcription
    for item in item_list:
        if item.get("type") == ITEM_VOICE:
            voice_text = str((item.get("voice_item") or {}).get("text") or "")
            if voice_text:
                return voice_text
    return ""


def _guess_chat_type(message: dict[str, Any], account_id: str) -> tuple[str, str]:
    """Determine if a message is DM or group, return (chat_type, chat_id)."""
    del account_id  # group detection relies on explicit room_id only
    room_id = str(message.get("room_id") or message.get("chat_room_id") or "").strip()
    if room_id:
        return "group", room_id
    return "dm", str(message.get("from_user_id") or "")


def _message_type_from_media(media_types: list[str], text: str) -> InboundMessageType:
    if media_types or text.startswith("/"):
        return InboundMessageType.COMMAND if text.startswith("/") else InboundMessageType.CHAT
    return InboundMessageType.CHAT


def _cdn_download_url(cdn_base_url: str, encrypted_query_param: str) -> str:
    from urllib.parse import quote

    return f"{cdn_base_url.rstrip('/')}/download?encrypted_query_param={quote(encrypted_query_param, safe='')}"


def _cdn_upload_url(cdn_base_url: str, upload_param: str, filekey: str) -> str:
    from urllib.parse import quote

    return f"{cdn_base_url.rstrip('/')}/upload?encrypted_query_param={quote(upload_param, safe='')}&filekey={quote(filekey, safe='')}"


async def _send_typing(
    session: Any,
    *,
    base_url: str,
    token: str,
    to_user_id: str,
    typing_ticket: str,
    status: int,
) -> None:
    await _api_post(
        session,
        base_url=base_url,
        endpoint=EP_SEND_TYPING,
        payload={
            "ilink_user_id": to_user_id,
            "typing_ticket": typing_ticket,
            "status": status,
        },
        token=token,
        timeout_ms=CONFIG_TIMEOUT_MS,
    )


# ---------------------------------------------------------------------------
# Deduplication
# ---------------------------------------------------------------------------


class _MessageDeduplicator:
    """Simple in-memory message deduplication with TTL."""

    def __init__(self, ttl_seconds: int = MESSAGE_DEDUP_TTL_SECONDS):
        self._ttl = ttl_seconds
        self._seen: dict[str, float] = {}

    def is_duplicate(self, key: str) -> bool:
        now = time.time()
        self._cleanup(now)
        if key in self._seen:
            return True
        self._seen[key] = now
        return False

    def _cleanup(self, now: float) -> None:
        cutoff = now - self._ttl
        expired = [k for k, v in self._seen.items() if v < cutoff]
        for k in expired:
            del self._seen[k]


# ---------------------------------------------------------------------------
# ContextTokenStore — disk-backed context_token cache
# ---------------------------------------------------------------------------


class _ContextTokenStore:
    """Disk-backed context_token cache per account+peer."""

    def __init__(self, data_dir: Path):
        self._data_dir = data_dir
        self._cache: dict[str, str] = {}

    def _path(self, account_id: str) -> Path:
        return self._data_dir / f"{account_id}.context-tokens.json"

    def _key(self, account_id: str, user_id: str) -> str:
        return f"{account_id}:{user_id}"

    def restore(self, account_id: str) -> None:
        path = self._path(account_id)
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            for user_id, token in data.items():
                if isinstance(token, str) and token:
                    self._cache[self._key(account_id, user_id)] = token
        except Exception:
            pass

    def get(self, account_id: str, user_id: str) -> str | None:
        return self._cache.get(self._key(account_id, user_id))

    def set(self, account_id: str, user_id: str, token: str) -> None:
        self._cache[self._key(account_id, user_id)] = token
        self._persist(account_id)

    def cached_peers(self, account_id: str) -> list[str]:
        """Peer ids with a cached token for ``account_id`` (proactive candidates)."""
        prefix = f"{account_id}:"
        return sorted(
            key[len(prefix):]
            for key in list(self._cache.keys())
            if key.startswith(prefix) and key[len(prefix):]
        )

    def delete(self, account_id: str, user_id: str) -> None:
        """Forget a token iLink has rejected, so later pushes do not replay it."""
        if self._cache.pop(self._key(account_id, user_id), None) is not None:
            self._persist(account_id)

    def _persist(self, account_id: str) -> None:
        prefix = f"{account_id}:"
        payload = {key[len(prefix) :]: value for key, value in self._cache.items() if key.startswith(prefix)}
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            path = self._path(account_id)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(path)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# TypingTicketCache
# ---------------------------------------------------------------------------


class _TypingTicketCache:
    """Short-lived typing ticket cache from getconfig."""

    def __init__(self, ttl_seconds: float = 600.0):
        self._ttl = ttl_seconds
        self._cache: dict[str, tuple[str, float]] = {}

    def get(self, user_id: str) -> str | None:
        entry = self._cache.get(user_id)
        if not entry:
            return None
        if time.time() - entry[1] >= self._ttl:
            self._cache.pop(user_id, None)
            return None
        return entry[0]

    def set(self, user_id: str, ticket: str) -> None:
        self._cache[user_id] = (ticket, time.time())


# ---------------------------------------------------------------------------
# API helpers
# ---------------------------------------------------------------------------


async def _api_post(
    session: Any,
    *,
    base_url: str,
    endpoint: str,
    payload: dict[str, Any],
    token: str | None,
    timeout_ms: int,
) -> dict[str, Any]:
    """HTTP POST to iLink API."""
    import aiohttp

    body = _json_dumps({**payload, "base_info": {"channel_version": CHANNEL_VERSION}})
    url = f"{base_url.rstrip('/')}/{endpoint}"
    timeout = aiohttp.ClientTimeout(total=timeout_ms / 1000)
    async with session.post(url, data=body, headers=_ilink_headers(token, body), timeout=timeout) as response:
        raw = await response.text()
        if not response.ok:
            raise RuntimeError(f"iLink POST {endpoint} HTTP {response.status}: {raw[:200]}")
        return json.loads(raw)


async def _api_get(
    session: Any,
    *,
    base_url: str,
    endpoint: str,
    timeout_ms: int,
) -> dict[str, Any]:
    """HTTP GET to iLink API."""
    import aiohttp

    url = f"{base_url.rstrip('/')}/{endpoint}"
    headers = {
        "iLink-App-Id": ILINK_APP_ID,
        "iLink-App-ClientVersion": str(ILINK_APP_CLIENT_VERSION),
    }
    timeout = aiohttp.ClientTimeout(total=timeout_ms / 1000)
    async with session.get(url, headers=headers, timeout=timeout) as response:
        raw = await response.text()
        if not response.ok:
            raise RuntimeError(f"iLink GET {endpoint} HTTP {response.status}: {raw[:200]}")
        return json.loads(raw)


# ---------------------------------------------------------------------------
# WeixinChannel
# ---------------------------------------------------------------------------


class WeixinChannel(Channel):
    """Weixin (personal WeChat) channel via Tencent iLink Bot API.

    Uses HTTP long-polling for inbound messages — no public IP or webhook needed.
    Media files are transferred through an AES-128-ECB encrypted CDN.

    Supports **multi-account binding** via ``account_id`` (same pattern as
    ``WecomChannel``): each WeChat iLink bot is one account, and every account
    talks to the same main agent unless its ``evoflow_bot_bindings`` row carries
    an ``agent_code`` (then the manager routes it to that employee).

    Configuration keys (in ``config.yaml`` under ``channels.weixin``):
        - ``account_id``: iLink Bot account ID (required, or auto-loaded from disk).
        - ``token``: iLink Bot token (required, or auto-loaded from disk).
        - ``base_url``: iLink API base URL (default: https://ilinkai.weixin.qq.com).
        - ``cdn_base_url``: CDN base URL (default: https://novac2c.cdn.weixin.qq.com/c2c).
        - Environment: optional ``EVOFLOW_ILINK_IPV4_ONLY=1`` to force IPv4-only aiohttp connector (default: dual-stack).
        - ``allowed_users``: (optional) Comma-separated user IDs. Empty = allow all.
        - ``group_policy``: Group handling — ``disabled`` (default), ``open``, ``allowlist``.
        - ``group_allowed_users``: (optional) Comma-separated group chat IDs.

    Credentials can be persisted automatically via ``weixin_setup.qr_login()``
    which saves them to ``{EVOFLOW_HOME}/weixin/accounts/<account_id>.json``.
    """

    MAX_MESSAGE_LENGTH = 2000

    def __init__(
        self,
        bus: MessageBus,
        config: dict[str, Any],
        *,
        account_id: str = "",
    ) -> None:
        super().__init__(name="weixin", bus=bus, config=config)
        self._thread: asyncio.Task | None = None
        self._session: Any = None  # aiohttp.ClientSession
        self._dedup = _MessageDeduplicator(ttl_seconds=MESSAGE_DEDUP_TTL_SECONDS)
        self._typing_cache = _TypingTicketCache()
        self._token_store: _ContextTokenStore | None = None
        self._recent_outbound_fingerprint: dict[str, tuple[str, float]] = {}
        self._temp_media_paths: set[str] = set()

        # Resolve credentials: ctor > config > env > persisted per-account file.
        # ``account_id == ""`` keeps the legacy single-binding behaviour (the
        # channel resolves its own account from config/env/first credential
        # file), so old callers passing only ``(bus, config)`` are unaffected.
        extra = config.get("extra", {}) if isinstance(config.get("extra"), dict) else {}
        self._account_id = str(
            account_id
            or extra.get("account_id")
            or config.get("account_id")
            or os.getenv("WEIXIN_ACCOUNT_ID", "")
        ).strip()
        self._token = str(extra.get("token") or config.get("token") or os.getenv("WEIXIN_TOKEN", "")).strip()
        self._base_url = str(extra.get("base_url") or config.get("base_url") or os.getenv("WEIXIN_BASE_URL", ILINK_BASE_URL)).strip().rstrip("/")
        self._cdn_base_url = str(extra.get("cdn_base_url") or config.get("cdn_base_url") or os.getenv("WEIXIN_CDN_BASE_URL", WEIXIN_CDN_BASE_URL)).strip().rstrip("/")

        # Access policies
        self._dm_policy = str(extra.get("dm_policy") or os.getenv("WEIXIN_DM_POLICY", "open")).strip().lower()
        self._group_policy = str(extra.get("group_policy") or os.getenv("WEIXIN_GROUP_POLICY", "disabled")).strip().lower()

        allow_from = extra.get("allow_from") or extra.get("allowed_users") or os.getenv("WEIXIN_ALLOWED_USERS", "")
        group_allow_from = extra.get("group_allow_from") or extra.get("group_allowed_users") or os.getenv("WEIXIN_GROUP_ALLOWED_USERS", "")
        self._allow_from = self._coerce_list(allow_from)
        self._group_allow_from = self._coerce_list(group_allow_from)

        # Try loading persisted credentials if not configured
        if self._account_id and not self._token:
            # Dedicated account instance: load ONLY this account's credential
            # file — first-wins would risk binding another account's token to
            # this slot once several accounts exist on disk.
            from app.channels.weixin_setup import load_weixin_credentials

            creds = load_weixin_credentials(self._account_id)
            if creds:
                self._token = str(creds.get("token") or "").strip()
                if not self._base_url or self._base_url == ILINK_BASE_URL:
                    self._base_url = str(creds.get("base_url") or "").strip().rstrip("/")
        elif not self._account_id:
            from app.channels.weixin_setup import _weixin_home, load_first_weixin_credentials

            creds = load_first_weixin_credentials()
            if creds:
                # Use the first account filename as account_id
                home = _weixin_home()
                for p in sorted(home.glob("*.json")):
                    self._account_id = p.stem
                    break
                if not self._token:
                    self._token = str(creds.get("token") or "").strip()
                if not self._base_url or self._base_url == ILINK_BASE_URL:
                    self._base_url = str(creds.get("base_url") or "").strip().rstrip("/")

        # Init token store
        data_dir = self._data_dir()
        self._token_store = _ContextTokenStore(data_dir)

    @staticmethod
    def _coerce_list(value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            return [item.strip() for item in value.split(",") if item.strip()]
        if isinstance(value, (list, tuple, set)):
            return [str(item).strip() for item in value if str(item).strip()]
        return [str(value).strip()] if str(value).strip() else []

    def _data_dir(self) -> Path:
        """Directory for weixin account data (credentials, context tokens, sync buffer)."""
        import os

        home = (os.getenv("EVOFLOW_HOME") or "").strip()
        if home:
            return Path(home) / "weixin" / "accounts"
        return Path(__file__).resolve().parent.parent.parent / ".evo-flow" / "weixin" / "accounts"

    def _is_dm_allowed(self, sender_id: str) -> bool:
        if self._dm_policy == "disabled":
            return False
        if self._dm_policy == "allowlist":
            return sender_id in self._allow_from
        return True

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        if self._running:
            return

        try:
            import aiohttp
        except ImportError:
            logger.error("aiohttp is not installed. Install it with: uv add aiohttp")
            return

        try:
            from cryptography.hazmat.primitives.ciphers import Cipher  # noqa: F401
        except ImportError:
            logger.error("cryptography is not installed. Install it with: uv add cryptography")
            return

        if not self._token:
            logger.error("Weixin channel requires a token. Run the QR login or set WEIXIN_TOKEN.")
            return
        if not self._account_id:
            logger.error("Weixin channel requires an account_id. Run the QR login or set WEIXIN_ACCOUNT_ID.")
            return

        self._session = aiohttp.ClientSession(trust_env=True, connector=make_ilink_aiohttp_connector())
        self._token_store.restore(self._account_id)
        self._running = True
        self.bus.subscribe_outbound(self._on_outbound, channel_name=self.name, account_id=self._account_id)

        # Start poll loop in the current event loop
        self._thread = asyncio.create_task(self._poll_loop(), name="weixin-poll")
        logger.info("[Weixin] Connected account=%s base=%s", _safe_id(self._account_id), self._base_url)

    async def stop(self) -> None:
        self._running = False
        self.bus.unsubscribe_outbound(channel_name=self.name, account_id=self._account_id)

        if self._thread:
            self._thread.cancel()
            try:
                await self._thread
            except asyncio.CancelledError:
                pass
            self._thread = None

        await self._cleanup_all_temp_paths()

        if self._session and not self._session.closed:
            await self._session.close()
        self._session = None
        logger.info("[Weixin] Disconnected")

    # -- polling loop ------------------------------------------------------

    async def _poll_loop(self) -> None:
        sync_buf = self._load_sync_buf()
        timeout_ms = LONG_POLL_TIMEOUT_MS
        consecutive_failures = 0

        while self._running:
            try:
                response = await self._get_updates(sync_buf, timeout_ms)
                # Server can suggest a different timeout
                suggested = response.get("longpolling_timeout_ms")
                if isinstance(suggested, int) and suggested > 0:
                    timeout_ms = suggested

                ret = response.get("ret", 0)
                errcode = response.get("errcode", 0)
                if ret not in (0, None) or errcode not in (0, None):
                    if ret == SESSION_EXPIRED_ERRCODE or errcode == SESSION_EXPIRED_ERRCODE:
                        logger.error("[Weixin] Session expired; pausing for 10 minutes")
                        await asyncio.sleep(600)
                        consecutive_failures = 0
                        continue
                    consecutive_failures += 1
                    logger.warning(
                        "[Weixin] getUpdates failed ret=%s errcode=%s errmsg=%s (%d/%d)",
                        ret,
                        errcode,
                        response.get("errmsg", ""),
                        consecutive_failures,
                        MAX_CONSECUTIVE_FAILURES,
                    )
                    await asyncio.sleep(BACKOFF_DELAY_SECONDS if consecutive_failures >= MAX_CONSECUTIVE_FAILURES else RETRY_DELAY_SECONDS)
                    if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                        consecutive_failures = 0
                    continue

                consecutive_failures = 0
                new_sync_buf = str(response.get("get_updates_buf") or "")
                if new_sync_buf:
                    sync_buf = new_sync_buf
                    self._save_sync_buf(sync_buf)

                for message in response.get("msgs") or []:
                    asyncio.create_task(self._process_message(message))
            except asyncio.CancelledError:
                break
            except Exception as exc:
                import aiohttp

                if self._session and self._running and ilink_connect_failed_try_ipv4(exc):
                    logger.warning("[Weixin] reconnecting iLink with IPv4-only after: %s", exc)
                    if not self._session.closed:
                        await self._session.close()
                    self._session = aiohttp.ClientSession(trust_env=True, connector=make_ilink_aiohttp_connector())
                    consecutive_failures = 0
                    continue
                consecutive_failures += 1
                logger.error("[Weixin] poll error (%d/%d): %s", consecutive_failures, MAX_CONSECUTIVE_FAILURES, exc)
                await asyncio.sleep(BACKOFF_DELAY_SECONDS if consecutive_failures >= MAX_CONSECUTIVE_FAILURES else RETRY_DELAY_SECONDS)
                if consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                    consecutive_failures = 0

    async def _get_updates(self, sync_buf: str, timeout_ms: int) -> dict[str, Any]:
        try:
            return await _api_post(
                self._session,
                base_url=self._base_url,
                endpoint=EP_GET_UPDATES,
                payload={"get_updates_buf": sync_buf},
                token=self._token,
                timeout_ms=timeout_ms,
            )
        except TimeoutError:
            return {"ret": 0, "msgs": [], "get_updates_buf": sync_buf}

    def _load_sync_buf(self) -> str:
        path = self._data_dir() / f"{self._account_id}.sync.json"
        if not path.exists():
            return ""
        try:
            return json.loads(path.read_text(encoding="utf-8")).get("get_updates_buf", "")
        except Exception:
            return ""

    def _save_sync_buf(self, sync_buf: str) -> None:
        path = self._data_dir() / f"{self._account_id}.sync.json"
        self._data_dir().mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"get_updates_buf": sync_buf}), encoding="utf-8")
        tmp.replace(path)

    # -- message processing ------------------------------------------------

    async def _process_message(self, message: dict[str, Any]) -> None:
        sender_id = str(message.get("from_user_id") or "").strip()
        if not sender_id or sender_id == self._account_id:
            return

        message_id = str(message.get("message_id") or "").strip()
        if message_id and self._dedup.is_duplicate(message_id):
            return

        item_list = message.get("item_list") or []
        text = _extract_text(item_list)

        chat_type, effective_chat_id = _guess_chat_type(message, self._account_id)

        # Group policy check
        if chat_type == "group":
            if self._group_policy == "disabled":
                return
            if self._group_policy == "allowlist" and effective_chat_id not in self._group_allow_from:
                return
        elif not self._is_dm_allowed(sender_id):
            return

        # Update context token
        context_token = str(message.get("context_token") or "").strip()
        if context_token and self._token_store:
            self._token_store.set(self._account_id, sender_id, context_token)

        # Fire-and-forget typing ticket fetch
        if context_token:
            asyncio.create_task(self._maybe_fetch_typing_ticket(sender_id, context_token))

        # Collect media files
        media_paths: list[str] = []
        media_types: list[str] = []
        for item in item_list:
            await self._collect_media(item, media_paths, media_types)
            ref_message = item.get("ref_msg") or {}
            ref_item = ref_message.get("message_item")
            if isinstance(ref_item, dict):
                await self._collect_media(ref_item, media_paths, media_types)

        if not text and not media_paths:
            return

        # Same shape as WeCom: Manager → context_files / V4 attachments /
        # ContextFilesMiddleware. Previously files=[] even when media=1, so
        # image turns looked empty (ops: no assets, agent never saw the image).
        media_descriptors = [
            self._build_file_descriptor(path, mime)
            for path, mime in zip(media_paths, media_types)
            if str(path or "").strip()
        ]

        # Must stamp account_id (same slot as subscribe_outbound) or Manager
        # publishes replies with account_id="" and Bus drops them while only
        # ``weixin:<bot_id>`` is registered — ops shows 「失败发送失败」.
        event = self._make_inbound(
            chat_id=effective_chat_id,
            user_id=sender_id,
            text=text,
            msg_type=_message_type_from_media(media_types, text),
            thread_ts=message_id or None,
            files=list(media_descriptors),
            metadata={
                "chat_type": chat_type,
                # Manager releases after the agent turn — do not unlink here.
                "_owned_temp_paths": [str(p) for p in media_paths if str(p or "").strip()],
            },
            account_id=self._account_id,
        )
        logger.info(
            "[Weixin] inbound from=%s chat_id=%s type=%s text_len=%d media=%d files=%d\n--- user ---\n%s\n---",
            _safe_id(sender_id),
            _safe_id(effective_chat_id),
            chat_type,
            len(text or ""),
            len(media_paths),
            len(media_descriptors),
            (text or "").strip() or "(empty)",
        )
        asyncio.create_task(self.send_typing(sender_id))
        await self.bus.publish_inbound(event)
        # Files are owned by the manager via metadata["_owned_temp_paths"].
        if not media_descriptors and media_paths:
            asyncio.create_task(self._cleanup_temp_paths(list(media_paths)))

    def _build_file_descriptor(self, path: str, mime: str) -> dict[str, Any]:
        """Normalize cached media into ``InboundMessage.files`` (WeCom-compatible)."""
        mime_n = str(mime or "application/octet-stream").split(";", 1)[0].strip()
        if mime_n.startswith("image/"):
            kind = "image"
        elif mime_n.startswith("video/"):
            kind = "video"
        elif mime_n.startswith("audio/"):
            kind = "audio"
        else:
            kind = "file"
        p = Path(path)
        size = 0
        try:
            size = int(p.stat().st_size)
        except OSError:
            size = 0
        return {
            "kind": kind,
            "path": str(path),
            "mime": mime_n or "application/octet-stream",
            "filename": p.name or "attachment",
            "size": size,
            "url": "",
            "account_id": self._account_id or "",
        }

    def release_owned_temp_paths(self, paths: list[str] | None) -> None:
        """Manager hook after the agent turn — same contract as WeCom/Feishu."""
        if not paths:
            return
        asyncio.create_task(self._cleanup_temp_paths(list(paths)))

    async def _collect_media(
        self,
        item: dict[str, Any],
        media_paths: list[str],
        media_types: list[str],
    ) -> None:
        """Download media from item and cache locally."""
        if not self._session:
            return
        item_type = item.get("type")
        try:
            if item_type == ITEM_IMAGE:
                path = await self._download_image(item)
                if path:
                    media_paths.append(path)
                    media_types.append("image/jpeg")
            elif item_type == ITEM_VIDEO:
                path = await self._download_video(item)
                if path:
                    media_paths.append(path)
                    media_types.append("video/mp4")
            elif item_type == ITEM_FILE:
                path, mime = await self._download_file(item)
                if path:
                    media_paths.append(path)
                    media_types.append(mime)
            elif item_type == ITEM_VOICE:
                path = await self._download_voice(item)
                if path:
                    media_paths.append(path)
                    media_types.append("audio/silk")
        except Exception as exc:
            logger.warning("[Weixin] media download failed: %s", exc)

    async def _download_media_bytes(
        self,
        encrypted_query_param: str | None,
        aes_key_b64: str | None,
        full_url: str | None,
    ) -> bytes:
        """Download and optionally decrypt media from WeChat CDN."""
        import aiohttp

        if encrypted_query_param:
            url = _cdn_download_url(self._cdn_base_url, encrypted_query_param)
            timeout = aiohttp.ClientTimeout(total=60)
            async with self._session.get(url, timeout=timeout) as resp:
                resp.raise_for_status()
                raw = await resp.read()
        elif full_url:
            timeout = aiohttp.ClientTimeout(total=60)
            async with self._session.get(full_url, timeout=timeout) as resp:
                resp.raise_for_status()
                raw = await resp.read()
        else:
            raise RuntimeError("media item had neither encrypt_query_param nor full_url")

        if aes_key_b64:
            raw = _aes128_ecb_decrypt(raw, _parse_aes_key(aes_key_b64))
        return raw

    def _cache_bytes(self, data: bytes, suffix: str) -> str:
        """Write bytes under ``{EVOFLOW_HOME}/channel-messages/weixin/{YYYY}/{MM}/``."""
        from app.channels.inbound_media_store import write_inbound_media_bytes

        ext = str(suffix or ".bin").strip() or ".bin"
        if not ext.startswith("."):
            ext = f".{ext}"
        filename = f"weixin-media{ext}"
        path = write_inbound_media_bytes(
            data,
            channel="weixin",
            filename=filename,
        )
        self._temp_media_paths.add(path)
        return path

    async def _cleanup_temp_paths(self, paths: list[str]) -> None:
        from app.channels.inbound_media_store import is_under_channel_messages

        for path in paths:
            self._temp_media_paths.discard(path)
            if is_under_channel_messages(path):
                continue
            try:
                os.unlink(path)  # async-block-ok: 单个临时文件 unlink，微秒级
            except OSError as exc:
                logger.debug("[Weixin] failed to remove temp media %s: %s", path, exc)

    async def _cleanup_all_temp_paths(self) -> None:
        paths = list(self._temp_media_paths)
        self._temp_media_paths.clear()
        await self._cleanup_temp_paths(paths)

    async def _download_image(self, item: dict[str, Any]) -> str | None:
        media = (item.get("image_item") or {}).get("media") or {}
        aes_key = (item.get("image_item") or {}).get("aeskey")
        aes_key_b64 = None
        if aes_key:
            try:
                aes_key_b64 = base64.b64encode(bytes.fromhex(str(aes_key))).decode("ascii")
            except Exception:
                aes_key_b64 = media.get("aes_key")
        data = await self._download_media_bytes(
            encrypted_query_param=media.get("encrypt_query_param"),
            aes_key_b64=aes_key_b64,
            full_url=media.get("full_url"),
        )
        return self._cache_bytes(data, ".jpg")

    async def _download_video(self, item: dict[str, Any]) -> str | None:
        media = (item.get("video_item") or {}).get("media") or {}
        data = await self._download_media_bytes(
            encrypted_query_param=media.get("encrypt_query_param"),
            aes_key_b64=media.get("aes_key"),
            full_url=media.get("full_url"),
        )
        return self._cache_bytes(data, ".mp4")

    async def _download_file(self, item: dict[str, Any]) -> tuple[str | None, str]:
        file_item = item.get("file_item") or {}
        media = file_item.get("media") or {}
        filename = str(file_item.get("file_name") or "document.bin")
        mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        data = await self._download_media_bytes(
            encrypted_query_param=media.get("encrypt_query_param"),
            aes_key_b64=media.get("aes_key"),
            full_url=media.get("full_url"),
        )
        return self._cache_bytes(data, f".{filename.rsplit('.', 1)[-1] if '.' in filename else 'bin'}"), mime

    async def _download_voice(self, item: dict[str, Any]) -> str | None:
        voice_item = item.get("voice_item") or {}
        if voice_item.get("text"):
            return None  # Has transcription, handled as text
        media = voice_item.get("media") or {}
        data = await self._download_media_bytes(
            encrypted_query_param=media.get("encrypt_query_param"),
            aes_key_b64=media.get("aes_key"),
            full_url=media.get("full_url"),
        )
        return self._cache_bytes(data, ".silk")

    async def _maybe_fetch_typing_ticket(self, user_id: str, context_token: str) -> None:
        if not self._session or self._typing_cache.get(user_id):
            return
        try:
            response = await _api_post(
                self._session,
                base_url=self._base_url,
                endpoint=EP_GET_CONFIG,
                payload={"ilink_user_id": user_id, "context_token": context_token},
                token=self._token,
                timeout_ms=CONFIG_TIMEOUT_MS,
            )
            ticket = str(response.get("typing_ticket") or "")
            if ticket:
                self._typing_cache.set(user_id, ticket)
        except Exception:
            pass

    async def send_typing(self, chat_id: str) -> None:
        if not self._session or not self._token:
            return
        typing_ticket = self._typing_cache.get(chat_id)
        if not typing_ticket:
            return
        try:
            await _send_typing(
                self._session,
                base_url=self._base_url,
                token=self._token,
                to_user_id=chat_id,
                typing_ticket=typing_ticket,
                status=TYPING_START,
            )
        except Exception as exc:
            logger.debug("[Weixin] typing start failed for %s: %s", _safe_id(chat_id), exc)

    @staticmethod
    def _is_rate_limited(resp: dict[str, Any] | None) -> bool:
        """Whether a ``ret=-2`` really means "slow down" and is worth retrying.

        iLink overloads ``-2``: real throttling (``errmsg`` mentions rate/freq/
        频繁) and plain delivery failures both report it. Retrying "prepare
        failed" five times burned 15s per push while never succeeding, so the
        error text decides. Empty ``errmsg`` keeps the legacy retry behaviour.
        """
        if not resp:
            return False
        ret = resp.get("ret")
        errcode = resp.get("errcode")
        if ret != RATE_LIMIT_ERRCODE and errcode != RATE_LIMIT_ERRCODE:
            return False
        errmsg = str(resp.get("errmsg") or resp.get("msg") or "").lower()
        if not errmsg.strip():
            return True
        return any(
            kw in errmsg
            for kw in ("rate", "freq", "limit", "too many", "busy", "throttle", "频繁", "稍后", "过快")
        )

    @staticmethod
    def _api_response_ok(resp: dict[str, Any] | None) -> bool:
        if not resp:
            return False
        ret = resp.get("ret")
        errcode = resp.get("errcode")
        if (ret is not None and ret != 0) or (errcode is not None and errcode != 0):
            return False
        return True

    # -- outbound messaging ------------------------------------------------

    async def send_proactive_text(self, chat_id: str, text: str) -> dict[str, Any]:
        """Send a text DM without an inbound message to inherit a thread from.

        Reuses the same iLink ``sendmessage`` payload as :meth:`send`, but skips
        the thread-scoped duplicate fingerprint (there is no thread to key on)
        and returns a structured result instead of raising, so callers can
        report *why* a push failed. ``context_token`` comes from the per-account
        on-disk cache filled by the peer's last inbound message.
        """
        if not self._session or not self._token:
            raise RuntimeError("Weixin channel not connected")

        cid = str(chat_id or "").strip()
        body = str(text or "").strip()
        if not cid or not body:
            raise RuntimeError("chat_id and text are required")

        chunks = self._split_text(body)
        if not chunks:
            return {"ok": False, "chat_id": cid, "error": "empty_text"}

        context_token = self._token_store.get(self._account_id, cid) if self._token_store else None
        had_token = bool(context_token)
        client_id = f"evoflow-weixin-proactive-{uuid.uuid4().hex}"

        sent_chunks = 0
        last_error = ""
        idx = 0
        while idx < len(chunks):
            chunk = chunks[idx]
            sent_ok = False
            for _attempt in range(MAX_SEND_RETRIES):
                try:
                    resp = await _api_post(
                        self._session,
                        base_url=self._base_url,
                        endpoint=EP_SEND_MESSAGE,
                        payload={
                            "msg": {
                                "from_user_id": "",
                                "to_user_id": cid,
                                "client_id": f"{client_id}-{idx}",
                                "message_type": MSG_TYPE_BOT,
                                "message_state": MSG_STATE_FINISH,
                                "item_list": [{"type": ITEM_TEXT, "text_item": {"text": chunk}}],
                                **({"context_token": context_token} if context_token else {}),
                            }
                        },
                        token=self._token,
                        timeout_ms=API_TIMEOUT_MS,
                    )
                    if self._api_response_ok(resp):
                        sent_ok = True
                        break
                    ret = (resp or {}).get("ret")
                    errcode = (resp or {}).get("errcode")
                    last_error = f"ret={ret} errcode={errcode} errmsg={(resp or {}).get('errmsg') or (resp or {}).get('msg') or ''}".strip()
                    is_expired = ret == SESSION_EXPIRED_ERRCODE or errcode == SESSION_EXPIRED_ERRCODE
                    if is_expired:
                        # A stale token poisons every retry; drop it and try fresh.
                        if context_token:
                            context_token = None
                            try:
                                self._token_store.delete(self._account_id, cid)
                            except Exception:
                                logger.debug("[Weixin] dropping stale token failed", exc_info=True)
                            logger.warning(
                                "[Weixin] proactive send: stale context_token for %s, retrying without token",
                                _safe_id(cid),
                            )
                            continue
                        last_error = last_error or "session_expired"
                        break
                    if self._is_rate_limited(resp):
                        await asyncio.sleep(3)
                        continue
                    break
                except Exception as exc:
                    last_error = str(exc)[:200]
                    logger.warning("[Weixin] proactive send chunk failed: %s", exc)
                    break
            if sent_ok:
                sent_chunks += 1
                if idx < len(chunks) - 1:
                    await asyncio.sleep(0.3)
            idx += 1

        ok = sent_chunks > 0
        out: dict[str, Any] = {
            "ok": ok,
            "chat_id": cid,
            "account_id": self._account_id,
            "sent_chunks": sent_chunks,
            "total_chunks": len(chunks),
            "had_context_token": had_token,
        }
        if not ok:
            out["error"] = last_error or "send_failed"
            # Most common real-world cause: the peer never messaged this bot
            # (or their token aged out), so iLink has no session to deliver into.
            err_low = out["error"].lower()
            if not had_token:
                out["hint"] = (
                    "该 peer 从未给这个 bot 发过消息，iLink 没有可用的 context_token，"
                    "主动下发无法送达 —— 需要对方先发一条消息。"
                )
            elif any(k in err_low for k in ("session", "expired", "prepare failed", "-14")):
                out["hint"] = (
                    "缓存的 context_token 已被 iLink 拒绝（通常已过期），已从缓存删除；"
                    "需要对方重新发一条消息换取新 token 后再推送。"
                )
            else:
                out["hint"] = (
                    "iLink 拒绝了本次下发；确认 bot 在线、peer 有效，稍后重试，"
                    "必要时让对方先发一条消息刷新 context_token。"
                )
        return out

    async def send(self, msg: OutboundMessage) -> None:
        if not self._session or not self._token:
            raise RuntimeError("Weixin channel not connected")

        # Weixin only supports complete messages (no Feishu-style card patch stream).
        if not msg.is_final:
            return

        text = feishu_outbound_text(msg.text or "")
        chunks = self._split_text(text)
        # Attachment-only outbound: base Channel sends text then files; empty
        # text is OK and must not block send_file.
        if not chunks:
            return

        logger.info(
            "[Weixin] outbound chat_id=%s thread_id=%s text_len=%d chunks=%d\n--- assistant ---\n%s\n---",
            _safe_id(msg.chat_id),
            msg.thread_id,
            len(text),
            len(chunks),
            text.strip() or "(empty)",
        )
        now = time.monotonic()
        text_hash = hashlib.sha256(text.encode()).hexdigest()[:16]
        fp_key = f"{msg.chat_id}:{msg.thread_id}:{text_hash}"
        last = self._recent_outbound_fingerprint.get(fp_key)
        if last and (now - last[1]) < 8.0:
            logger.info("[Weixin] skip duplicate outbound: chat_id=%s thread_id=%s", _safe_id(msg.chat_id), msg.thread_id)
            return
        self._recent_outbound_fingerprint[fp_key] = (text_hash, now)

        context_token = self._token_store.get(self._account_id, msg.chat_id) if self._token_store else None
        client_id = f"evoflow-weixin-{uuid.uuid4().hex}"

        sent_chunks = 0
        idx = 0
        while idx < len(chunks):
            chunk = chunks[idx]
            sent_ok = False
            for _attempt in range(MAX_SEND_RETRIES):
                try:
                    resp = await _api_post(
                        self._session,
                        base_url=self._base_url,
                        endpoint=EP_SEND_MESSAGE,
                        payload={
                            "msg": {
                                "from_user_id": "",
                                "to_user_id": msg.chat_id,
                                "client_id": f"{client_id}-{idx}",
                                "message_type": MSG_TYPE_BOT,
                                "message_state": MSG_STATE_FINISH,
                                "item_list": [{"type": ITEM_TEXT, "text_item": {"text": chunk}}],
                                **({"context_token": context_token} if context_token else {}),
                            }
                        },
                        token=self._token,
                        timeout_ms=API_TIMEOUT_MS,
                    )
                    if self._api_response_ok(resp):
                        sent_ok = True
                        break
                    ret = resp.get("ret") if resp else None
                    errcode = resp.get("errcode") if resp else None
                    is_expired = ret == SESSION_EXPIRED_ERRCODE or errcode == SESSION_EXPIRED_ERRCODE
                    if is_expired and context_token:
                        context_token = None
                        logger.warning(
                            "[Weixin] session expired for %s; retrying without token",
                            _safe_id(msg.chat_id),
                        )
                        continue
                    if self._is_rate_limited(resp):
                        await asyncio.sleep(3)
                        continue
                    errmsg = (resp or {}).get("errmsg") or (resp or {}).get("msg") or "unknown error"
                    logger.warning("[Weixin] send error: ret=%s errcode=%s errmsg=%s", ret, errcode, errmsg)
                    break
                except Exception as exc:
                    logger.warning("[Weixin] send chunk failed: %s", exc)
                    break
            else:
                logger.warning("[Weixin] chunk %d dropped after %d retries", idx, MAX_SEND_RETRIES)
            if sent_ok:
                sent_chunks += 1
                if idx < len(chunks) - 1:
                    await asyncio.sleep(0.3)
            idx += 1

        # Raise so MessageBus audits failure and base Channel skips attachments
        # (partial text+file deliveries are worse than a clean retry).
        if sent_chunks == 0:
            raise RuntimeError(
                f"Weixin text send failed chat={_safe_id(msg.chat_id)} chunks={len(chunks)}"
            )

    async def send_file(self, msg: OutboundMessage, attachment: ResolvedAttachment) -> bool:
        """Send an image/file via encrypted CDN upload + iLink sendmessage."""
        if not self._session or not self._token:
            return False

        try:
            # 媒体文件整读不下事件循环
            plaintext = await asyncio.to_thread(attachment.actual_path.read_bytes)
            mime = str(attachment.mime_type or "").strip().lower() or "application/octet-stream"

            # Determine media type
            if mime.startswith("image/"):
                media_type = MEDIA_IMAGE
            elif mime.startswith("video/"):
                media_type = MEDIA_VIDEO
            else:
                media_type = MEDIA_FILE

            filekey = secrets.token_hex(16)
            aes_key = secrets.token_bytes(16)
            rawsize = len(plaintext)
            rawfilemd5 = hashlib.md5(plaintext).hexdigest()

            upload_resp = await _api_post(
                self._session,
                base_url=self._base_url,
                endpoint=EP_GET_UPLOAD_URL,
                payload={
                    "filekey": filekey,
                    "media_type": media_type,
                    "to_user_id": msg.chat_id,
                    "rawsize": rawsize,
                    "rawfilemd5": rawfilemd5,
                    "filesize": _aes_padded_size(rawsize),
                    "aeskey": aes_key.hex(),
                    "no_need_thumb": True,
                },
                token=self._token,
                timeout_ms=API_TIMEOUT_MS,
            )
            if not self._api_response_ok(upload_resp):
                errmsg = upload_resp.get("errmsg") or upload_resp.get("msg") or "getuploadurl failed"
                logger.warning(
                    "[Weixin] getUploadUrl error: ret=%s errcode=%s errmsg=%s",
                    upload_resp.get("ret"),
                    upload_resp.get("errcode"),
                    errmsg,
                )
                return False

            upload_param = str(upload_resp.get("upload_param") or "")
            upload_full_url = str(upload_resp.get("upload_full_url") or "")

            if upload_full_url:
                upload_url = upload_full_url
            elif upload_param:
                upload_url = _cdn_upload_url(self._cdn_base_url, upload_param, filekey)
            else:
                logger.warning("[Weixin] getUploadUrl returned no upload URL")
                return False

            ciphertext = _aes128_ecb_encrypt(plaintext, aes_key)

            # Upload ciphertext to CDN
            import aiohttp

            timeout = aiohttp.ClientTimeout(total=120)
            async with self._session.post(
                upload_url,
                data=ciphertext,
                headers={"Content-Type": "application/octet-stream"},
                timeout=timeout,
            ) as resp:
                if resp.status != 200:
                    raw = await resp.text()
                    raise RuntimeError(f"CDN upload HTTP {resp.status}: {raw[:200]}")
                encrypted_param = resp.headers.get("x-encrypted-param")
                if not encrypted_param:
                    raise RuntimeError("CDN upload missing x-encrypted-param header")
                await resp.read()

            # Build media item and send
            context_token = self._token_store.get(self._account_id, msg.chat_id) if self._token_store else None
            client_id = f"evoflow-weixin-{uuid.uuid4().hex}"

            # iLink API expects aes_key as base64(hex_string)
            aes_key_for_api = base64.b64encode(aes_key.hex().encode("ascii")).decode("ascii")

            if mime.startswith("image/"):
                media_item = {
                    "type": ITEM_IMAGE,
                    "image_item": {
                        "media": {
                            "encrypt_query_param": encrypted_param,
                            "aes_key": aes_key_for_api,
                            "encrypt_type": 1,
                        },
                        "mid_size": len(ciphertext),
                    },
                }
            elif mime.startswith("video/"):
                media_item = {
                    "type": ITEM_VIDEO,
                    "video_item": {
                        "media": {
                            "encrypt_query_param": encrypted_param,
                            "aes_key": aes_key_for_api,
                            "encrypt_type": 1,
                        },
                    },
                }
            else:
                media_item = {
                    "type": ITEM_FILE,
                    "file_item": {
                        "media": {
                            "encrypt_query_param": encrypted_param,
                            "aes_key": aes_key_for_api,
                            "encrypt_type": 1,
                        },
                        "file_name": attachment.filename,
                        "len": str(rawsize),
                    },
                }

            send_ok = False
            for _attempt in range(MAX_SEND_RETRIES):
                resp = await _api_post(
                    self._session,
                    base_url=self._base_url,
                    endpoint=EP_SEND_MESSAGE,
                    payload={
                        "msg": {
                            "from_user_id": "",
                            "to_user_id": msg.chat_id,
                            "client_id": client_id,
                            "message_type": MSG_TYPE_BOT,
                            "message_state": MSG_STATE_FINISH,
                            "item_list": [media_item],
                            **({"context_token": context_token} if context_token else {}),
                        }
                    },
                    token=self._token,
                    timeout_ms=API_TIMEOUT_MS,
                )
                if self._api_response_ok(resp):
                    send_ok = True
                    break
                ret = resp.get("ret")
                errcode = resp.get("errcode")
                is_expired = ret == SESSION_EXPIRED_ERRCODE or errcode == SESSION_EXPIRED_ERRCODE
                if is_expired and context_token:
                    context_token = None
                    logger.warning(
                        "[Weixin] session expired while sending file to %s; retrying without token",
                        _safe_id(msg.chat_id),
                    )
                    continue
                if self._is_rate_limited(resp):
                    await asyncio.sleep(3)
                    continue
                errmsg = resp.get("errmsg") or resp.get("msg") or "unknown error"
                logger.warning(
                    "[Weixin] file send error: file=%s ret=%s errcode=%s errmsg=%s",
                    attachment.filename,
                    ret,
                    errcode,
                    errmsg,
                )
                break

            if not send_ok:
                return False
            logger.info(
                "[Weixin] file sent: %s kind=%s to chat=%s",
                attachment.filename,
                "image" if mime.startswith("image/") else ("video" if mime.startswith("video/") else "file"),
                _safe_id(msg.chat_id),
            )
            return True
        except Exception:
            logger.exception("[Weixin] failed to send file: %s", attachment.filename)
            return False

    def _split_text(self, content: str) -> list[str]:
        """Split content into messages respecting MAX_MESSAGE_LENGTH."""
        if not content:
            return []
        if len(content) <= self.MAX_MESSAGE_LENGTH:
            return [content]

        chunks: list[str] = []
        current = ""
        for line in content.splitlines():
            candidate = f"{current}\n{line}" if current else line
            if len(candidate) <= self.MAX_MESSAGE_LENGTH:
                current = candidate
            else:
                if current:
                    chunks.append(current)
                    current = ""
                # Long single line — hard split
                while len(line) > self.MAX_MESSAGE_LENGTH:
                    chunks.append(line[: self.MAX_MESSAGE_LENGTH])
                    line = line[self.MAX_MESSAGE_LENGTH :]
                if line:
                    current = line
        if current:
            chunks.append(current)
        return [c for c in chunks if c]
