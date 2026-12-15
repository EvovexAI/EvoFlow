"""Weixin (iLink) proactive push: /api/channels/weixin/push + channel send path.

The bot can only push to a peer whose ``context_token`` is cached from that
peer's last inbound message — iLink has no "broadcast anytime" capability.
These tests pin: routing to the right per-account instance, token reuse,
stale-token recovery, and honest failure reporting.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.channels.weixin import WeixinChannel


@pytest.fixture(autouse=True)
def _fast_push_retry(monkeypatch):
    """Keep the suite fast: real backoff is (2s, 6s) per failed push.

    Delivery policy itself is unchanged — this only removes the wall-clock cost
    of exercising failure paths.
    """
    from app.channels import service as _svc

    monkeypatch.setattr(_svc, "_PUSH_RETRY_DELAYS_S", ())


def _make_channel(*, token: str = "bot-token", account_id: str = "acc@im.bot", cached_token: str | None = "ctx-1"):
    ch = WeixinChannel.__new__(WeixinChannel)
    ch._session = object()  # non-None ⇒ "connected"
    ch._token = token
    ch._account_id = account_id
    ch._base_url = "https://ilink.example"
    ch._token_store = SimpleNamespace(
        get=lambda _acc, _cid: cached_token,
    )
    return ch


@pytest.mark.asyncio
async def test_send_proactive_text_uses_cached_context_token(monkeypatch):
    from app.channels import weixin as mod

    calls: list[dict] = []

    async def _fake_post(session, *, base_url, endpoint, payload, token, timeout_ms):
        calls.append(payload)
        return {"ret": 0, "errcode": 0}

    monkeypatch.setattr(mod, "_api_post", _fake_post)
    monkeypatch.setattr(mod, "MAX_SEND_RETRIES", 1)

    ch = _make_channel()
    out = await ch.send_proactive_text("friend@im.wechat", "你好")

    assert out["ok"] is True
    assert out["had_context_token"] is True
    assert out["sent_chunks"] == 1
    sent = calls[0]["msg"]
    assert sent["to_user_id"] == "friend@im.wechat"
    assert sent["context_token"] == "ctx-1"


@pytest.mark.asyncio
async def test_send_proactive_text_recovers_from_stale_token(monkeypatch):
    """A -14 (session expired) token must be dropped and retried, not fatal."""
    from app.channels import weixin as mod

    seen_tokens: list[str | None] = []

    async def _fake_post(session, *, base_url, endpoint, payload, token, timeout_ms):
        ctx = payload["msg"].get("context_token")
        seen_tokens.append(ctx)
        if ctx:
            return {"ret": -14, "errcode": -14, "errmsg": "session expired"}
        return {"ret": 0, "errcode": 0}

    monkeypatch.setattr(mod, "_api_post", _fake_post)
    monkeypatch.setattr(mod, "MAX_SEND_RETRIES", 3)

    ch = _make_channel(cached_token="stale")
    out = await ch.send_proactive_text("friend@im.wechat", "你好")

    assert out["ok"] is True
    assert seen_tokens == ["stale", None]


@pytest.mark.asyncio
async def test_send_proactive_text_without_token_reports_hint(monkeypatch):
    """No cached token ⇒ iLink rejects, and the caller must get a reason."""
    from app.channels import weixin as mod

    async def _fake_post(session, *, base_url, endpoint, payload, token, timeout_ms):
        return {"ret": -14, "errcode": -14, "errmsg": "no session"}

    monkeypatch.setattr(mod, "_api_post", _fake_post)
    monkeypatch.setattr(mod, "MAX_SEND_RETRIES", 1)

    ch = _make_channel(cached_token=None)
    out = await ch.send_proactive_text("stranger@im.wechat", "你好")

    assert out["ok"] is False
    assert out["had_context_token"] is False
    assert "context_token" in out["hint"]


@pytest.mark.asyncio
async def test_channel_service_routes_to_per_account_instance(monkeypatch):
    """Multi-account: the send must go to weixin:<account_id>, not the primary slot."""
    from app.channels import service as svc

    calls: list[str] = []

    async def _send(chat_id, text):
        calls.append(chat_id)
        return {"ok": True, "chat_id": chat_id, "account_id": "acc2@im.bot"}

    inst = SimpleNamespace(is_running=True, send_proactive_text=_send)
    service = svc.ChannelService.__new__(svc.ChannelService)
    service._channels = {"weixin": SimpleNamespace(is_running=True, send_proactive_text=_send), "weixin:acc2@im.bot": inst}

    out = await service.weixin_push_text("friend@im.wechat", "hi", account_id="acc2@im.bot")

    assert out["ok"] is True
    assert calls == ["friend@im.wechat"]


@pytest.mark.asyncio
async def test_channel_service_rejects_unknown_account():
    from app.channels import service as svc

    service = svc.ChannelService.__new__(svc.ChannelService)
    service._channels = {"weixin": SimpleNamespace(is_running=True, send_proactive_text=AsyncMock())}

    with pytest.raises(RuntimeError, match="not running"):
        await service.weixin_push_text("friend@im.wechat", "hi", account_id="acc2@im.bot")


def test_weixin_push_route_registered():
    """The route must exist so platform callers/cron can push without a session."""
    from app.gateway.routers import channels as mod

    paths = {getattr(r, "path", "") for r in mod.router.routes}
    assert "/api/channels/weixin/push" in paths


def test_action_registered_in_platform_catalog():
    """Agents discover the capability through platform catalog, not a hidden route."""
    from evoflow.admin import platform_actions as pa

    reg = pa._build_registry()
    assert "channels.weixin_push" in reg
    entry = reg["channels.weixin_push"]
    assert entry.domain == "channels"


def test_handler_requires_chat_id_and_text():
    from evoflow.admin import platform_handlers as H
    from evoflow.admin.errors import ValidationError

    with pytest.raises(ValidationError, match="chat_id"):
        H.channels_weixin_push({"text": "hi"})
    with pytest.raises(ValidationError, match="text"):
        H.channels_weixin_push({"chat_id": "friend@im.wechat"})


def test_handler_falls_back_to_gateway_http_when_no_service(monkeypatch):
    """Harness process holds no ChannelService ⇒ must hop to the Gateway route."""
    from evoflow.admin import platform_handlers as H

    monkeypatch.setattr("evoflow.runtime.ports.get_channel_service", lambda: None)
    seen: dict = {}

    def _http(method, path, *, json_body=None, timeout=None):
        seen["path"] = path
        seen["body"] = json_body
        return {"ok": True, "chat_id": "friend@im.wechat", "sent_chunks": 1}

    monkeypatch.setattr(H, "_gateway_channels_http", _http)

    out = H.channels_weixin_push(
        {"chat_id": "friend@im.wechat", "text": "跟进一下", "account_id": "acc@im.bot"}
    )

    assert out["ok"] is True
    # The weixin shortcut funnels through the channel-agnostic route so the
    # Gateway only needs one push endpoint to keep working.
    assert seen["path"] == "/push"
    assert seen["body"]["channel"] == "weixin"
    assert seen["body"]["account_id"] == "acc@im.bot"


# ── channel-agnostic push (channels.push) ──────────────────────────────────


@pytest.mark.asyncio
async def test_push_text_feishu_uses_proactive_card(monkeypatch):
    """Feishu is the one channel that can truly push cold — must not touch the bus."""
    from app.channels import service as svc

    calls: list[dict] = []

    async def _md(receive_id, text, *, receive_id_type="chat_id", account_id="", title="", triggered_by=""):
        calls.append({"rid": receive_id, "text": text, "rtype": receive_id_type, "title": title})

    feishu = SimpleNamespace(is_running=True, send_proactive_markdown=_md)
    service = svc.ChannelService.__new__(svc.ChannelService)
    service._channels = {"feishu": feishu}

    out = await service.push_text("feishu", "oc_chat", "方案已发", title="跟进")

    assert out["ok"] is True
    assert calls[0]["rtype"] == "chat_id"
    assert "跟进" in calls[0]["text"]


@pytest.mark.asyncio
async def test_push_text_feishu_open_id_picks_receive_id_type():
    from app.channels import service as svc

    calls: list[str] = []

    async def _md(receive_id, text, *, receive_id_type="chat_id", account_id="", title="", triggered_by=""):
        calls.append(receive_id_type)

    feishu = SimpleNamespace(is_running=True, send_proactive_markdown=_md)
    service = svc.ChannelService.__new__(svc.ChannelService)
    service._channels = {"feishu": feishu}

    await service.push_text("feishu", "ou_abc", "hi")
    assert calls == ["open_id"]


@pytest.mark.asyncio
async def test_push_text_reports_bus_failure_instead_of_success():
    """The whole point: a channel that cannot deliver must not answer ok=True."""
    from app.channels import service as svc

    class _Bus:
        async def publish_outbound(self, msg):
            return {"ok": False, "delivery": "no_callback", "error": "no outbound callback registered"}

    service = svc.ChannelService.__new__(svc.ChannelService)
    service.bus = _Bus()
    service._channels = {"dingtalk": SimpleNamespace(is_running=True)}

    out = await service.push_text("dingtalk", "cid_x", "hi")

    assert out["ok"] is False
    assert "no outbound callback" in out["error"]
    assert "session_webhook" in out["hint"]


@pytest.mark.asyncio
async def test_push_text_honours_bus_success():
    from app.channels import service as svc

    class _Bus:
        async def publish_outbound(self, msg):
            return {"ok": True, "delivery": "ok", "error": ""}

    service = svc.ChannelService.__new__(svc.ChannelService)
    service.bus = _Bus()
    service._channels = {"slack": SimpleNamespace(is_running=True)}

    out = await service.push_text("slack", "C123", "hi")
    assert out["ok"] is True


@pytest.mark.asyncio
async def test_push_text_rejects_unknown_channel_instance():
    from app.channels import service as svc

    service = svc.ChannelService.__new__(svc.ChannelService)
    service.bus = object()
    service._channels = {}

    with pytest.raises(RuntimeError, match="not running"):
        await service.push_text("telegram", "123", "hi")


def test_push_route_registered():
    from app.gateway.routers import channels as mod

    paths = {getattr(r, "path", "") for r in mod.router.routes}
    assert "/api/channels/push" in paths


def test_generic_action_registered():
    from evoflow.admin import platform_actions as pa

    reg = pa._build_registry()
    assert "channels.push" in reg
    assert reg["channels.push"].domain == "channels"


def test_weixin_shortcut_forces_weixin_channel():
    """The legacy action must keep working but never silently hit another channel."""
    from evoflow.admin import platform_handlers as H

    seen: dict = {}

    def _http(method, path, *, json_body=None, timeout=None):
        seen["path"] = path
        seen["body"] = json_body
        return {"success": True, "channel": "weixin"}

    original = H._gateway_channels_http
    H._gateway_channels_http = _http
    try:
        import evoflow.runtime.ports as ports

        real_get = ports.get_channel_service
        ports.get_channel_service = lambda: None
        try:
            out = H.channels_weixin_push({"chat_id": "peer@im.wechat", "text": "hi"})
        finally:
            ports.get_channel_service = real_get
    finally:
        H._gateway_channels_http = original

    assert seen["path"] == "/push"
    assert seen["body"]["channel"] == "weixin"
    assert out["ok"] is True

# --- regressions found by a real (non-mocked) gateway push -------------------
# A live push to a real peer returned ``ret=-2 errmsg=prepare failed`` and the
# handler spent 15s retrying it as rate limiting before failing with an empty
# hint. -2 is overloaded by iLink, so the errmsg must decide.


@pytest.mark.parametrize(
    "resp,expected",
    [
        ({"ret": -2, "errmsg": "rate limit exceeded"}, True),
        ({"ret": -2, "errmsg": "操作过于频繁"}, True),
        ({"ret": -2, "errmsg": "prepare failed"}, False),
        ({"ret": -2, "errcode": -2, "errmsg": "invalid peer"}, False),
        ({"ret": -2}, True),  # no message: keep the legacy retry
        ({"ret": 0}, False),
        (None, False),
    ],
)
def test_is_rate_limited_distinguishes_throttling_from_delivery_failure(resp, expected):
    assert WeixinChannel._is_rate_limited(resp) is expected


@pytest.mark.asyncio
async def test_prepare_failed_is_not_retried_five_times(monkeypatch):
    """A permanent failure must fail fast and say why, not burn 5 retries."""
    from app.channels import weixin as mod

    calls: list[dict] = []

    async def _fake_post(session, *, base_url, endpoint, payload, token, timeout_ms):
        calls.append(payload)
        return {"ret": -2, "errmsg": "prepare failed"}

    monkeypatch.setattr(mod, "_api_post", _fake_post)
    monkeypatch.setattr(mod, "MAX_SEND_RETRIES", 5)

    ch = _make_channel()
    out = await ch.send_proactive_text("friend@im.wechat", "hi")

    assert out["ok"] is False
    assert len(calls) == 1, "delivery failure must not be retried as throttling"
    assert "prepare failed" in out["error"]


@pytest.mark.asyncio
async def test_rejected_token_is_dropped_from_disk(monkeypatch):
    """-14 must evict the cached token, else every later push replays it."""
    from app.channels import weixin as mod

    dropped: list[tuple[str, str]] = []

    class _Store:
        def __init__(self):
            self._token = "stale"

        def get(self, _acc, _cid):
            return self._token

        def delete(self, acc, cid):
            dropped.append((acc, cid))
            self._token = None

    async def _fake_post(session, *, base_url, endpoint, payload, token, timeout_ms):
        if payload["msg"].get("context_token"):
            return {"ret": -14, "errmsg": "session expired"}
        return {"ret": 0}

    monkeypatch.setattr(mod, "_api_post", _fake_post)
    monkeypatch.setattr(mod, "MAX_SEND_RETRIES", 3)

    ch = _make_channel()
    ch._token_store = _Store()
    out = await ch.send_proactive_text("friend@im.wechat", "hi")

    assert out["ok"] is True
    assert dropped == [("acc@im.bot", "friend@im.wechat")]


@pytest.mark.asyncio
async def test_no_token_peer_gets_specific_hint(monkeypatch):
    """Failure hints must name the actual cause, not be blank."""
    from app.channels import weixin as mod

    async def _fake_post(session, *, base_url, endpoint, payload, token, timeout_ms):
        return {"ret": -2, "errmsg": "prepare failed"}

    monkeypatch.setattr(mod, "_api_post", _fake_post)

    no_token = _make_channel(cached_token=None)
    out = await no_token.send_proactive_text("stranger@im.wechat", "hi")
    assert out["ok"] is False
    assert "context_token" in out["hint"]

    async def _reject(session, *, base_url, endpoint, payload, token, timeout_ms):
        return {"ret": -2, "errmsg": "prepare failed"}

    monkeypatch.setattr(mod, "_api_post", _reject)
    stale = _make_channel(cached_token="ctx-1")
    out2 = await stale.send_proactive_text("friend@im.wechat", "hi")
    assert out2["ok"] is False
    assert out2["hint"], "a rejected token must produce an actionable hint"

@pytest.mark.asyncio
async def test_feishu_push_reports_bus_failure(monkeypatch):
    """Feishu branch must surface a rejected card, not answer ok=True.

    Live probe: ``POST /api/channels/push`` returned success with a chat the bot
    could not post into, because this branch discarded publish_outbound's result.
    """
    from app.channels.service import ChannelService

    class _Ch:
        is_running = True

        async def send_proactive_markdown(self, *a, **kw):
            return {"ok": False, "delivery": "callback_error", "error": "feishu 230001 invalid receive_id"}

    svc = ChannelService.__new__(ChannelService)
    svc._channels = {"feishu:sales-bot": _Ch()}
    svc._config = {}

    out = await svc.push_text(
        "feishu", "ou_abc", "hi", account_id="sales-bot", title="t"
    )
    assert out["ok"] is False
    assert "230001" in out["error"]
    assert out["hint"]


@pytest.mark.asyncio
async def test_feishu_push_stays_ok_when_bus_accepts(monkeypatch):
    from app.channels.service import ChannelService

    class _Ch:
        is_running = True

        async def send_proactive_markdown(self, *a, **kw):
            return {"ok": True, "delivery": "ok"}

    svc = ChannelService.__new__(ChannelService)
    svc._channels = {"feishu:sales-bot": _Ch()}
    svc._config = {}

    out = await svc.push_text("feishu", "ou_abc", "hi", account_id="sales-bot")
    assert out["ok"] is True

# --- push targets for weixin (live probe listed retired bots) ----------------


def test_list_push_targets_uses_running_weixin_accounts_only(monkeypatch):
    """Targets must come from the live channel, not a guessed on-disk path.

    A live ``/api/channels/push-targets`` listed peers of two retired bots
    (stale repo-level cache) while the account actually serving traffic was
    missing, because the running Gateway had no EVOFLOW_HOME to locate it.
    """
    from types import SimpleNamespace

    from app.gateway import channel_result_push as crp

    class _Store:
        def cached_peers(self, account_id):
            assert account_id == "live@im.bot"
            return ["friend@im.wechat"]

    class _Ch:
        _token_store = _Store()

    service = SimpleNamespace(
        running_accounts=lambda name: ["live@im.bot"] if name == "weixin" else [],
        get_account_channel=lambda name, aid="": _Ch() if aid == "live@im.bot" else None,
    )
    monkeypatch.setattr("app.channels.service.get_channel_service", lambda: service)

    targets = crp.list_push_targets(limit=10)
    wx = [t for t in targets if t["channel"] == "weixin"]
    assert [t["targetId"] for t in wx] == ["friend@im.wechat"]
    assert wx[0]["source"] == "weixin_token_store"


def test_cached_peers_reads_only_matching_account():
    from pathlib import Path

    from app.channels.weixin import _ContextTokenStore

    store = _ContextTokenStore(Path("."))
    store._cache = {
        "acc-a:peer-1": "t1",
        "acc-a:peer-2": "t2",
        "acc-b:peer-3": "t3",
    }
    assert store.cached_peers("acc-a") == ["peer-1", "peer-2"]
    assert store.cached_peers("acc-c") == []


@pytest.mark.asyncio
async def test_delete_evicts_and_persists(tmp_path):
    from app.channels.weixin import _ContextTokenStore

    store = _ContextTokenStore(tmp_path)
    store.set("acc", "peer", "tok")
    assert (tmp_path / "acc.context-tokens.json").exists()
    store.delete("acc", "peer")
    assert store.get("acc", "peer") is None
    assert "peer" not in (tmp_path / "acc.context-tokens.json").read_text(encoding="utf-8")


# ── entry-point merge regressions ──────────────────────────────────────────
# The merge folded /feishu/push, /weixin/push and channels.send_message's
# explicit route into ``push_text``. These pin the behaviours that the old
# separate implementations owned, so the merge cannot silently drop them.


@pytest.mark.asyncio
async def test_push_text_attachment_only_is_not_a_caller_error(tmp_path, monkeypatch):
    """A chart/PDF with no body is a legitimate push (old send path allowed it)."""
    from app.channels import manager as mgr_mod
    from app.channels import service as svc

    png = tmp_path / "chart.png"
    png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 64)

    att = SimpleNamespace(filename="chart.png", actual_path=str(png), virtual_path="")
    monkeypatch.setattr(mgr_mod, "_resolve_one_attachment", lambda _t, _p: att)
    monkeypatch.setattr(mgr_mod, "_resolve_attachments", lambda _t, _p: [])

    sent: list[object] = []

    class _Bus:
        async def publish_outbound(self, msg):
            sent.append(msg)
            return {"ok": True, "delivery": "ok"}

    service = svc.ChannelService.__new__(svc.ChannelService)
    service.bus = _Bus()
    service._channels = {"slack": SimpleNamespace(is_running=True)}

    out = await service.push_text("slack", "C123", "", paths=[str(png)])

    assert out["ok"] is True
    assert sent, "attachment-only push must still reach the bus"
    assert sent[0].text.startswith("📎")
    assert sent[0].attachments and sent[0].attachments[0].filename == "chart.png"


@pytest.mark.asyncio
async def test_push_text_refuses_to_send_empty_when_all_attachments_fail():
    """Unresolvable paths + no body must fail loudly, not send an empty message."""
    from app.channels import service as svc

    sent: list[object] = []

    class _Bus:
        async def publish_outbound(self, msg):
            sent.append(msg)
            return {"ok": True, "delivery": "ok"}

    service = svc.ChannelService.__new__(svc.ChannelService)
    service.bus = _Bus()
    service._channels = {"slack": SimpleNamespace(is_running=True)}

    out = await service.push_text("slack", "C123", "", paths=["/nope/missing.png"])

    assert out["ok"] is False
    assert out["error"] == "no_deliverable_payload"
    assert not sent, "nothing deliverable must not be published as a success"


@pytest.mark.asyncio
async def test_push_text_feishu_keeps_unnamed_bot_probe():
    """Legacy /feishu/push has no account_id; a Feishu id belongs to one bot."""
    from app.channels import service as svc

    hits: list[str] = []

    def _mk(account: str, ok: bool):
        async def _md(receive_id, text, *, receive_id_type="chat_id", account_id="", title="", triggered_by=""):
            hits.append(account)
            if not ok:
                raise RuntimeError("230002 bot is not in the chat")
            return {"ok": True, "delivery": "ok"}

        return SimpleNamespace(
            is_running=True,
            _instance_account_id=account,
            send_proactive_markdown=_md,
        )

    service = svc.ChannelService.__new__(svc.ChannelService)
    service._channels = {
        "feishu:wrong-bot": _mk("wrong-bot", ok=False),
        "feishu:right-bot": _mk("right-bot", ok=True),
    }

    out = await service.push_text("feishu", "ou_someone", "hi")

    assert out["ok"] is True
    assert hits == ["right-bot"], "first bot that owns the id wins; probe stops there"


@pytest.mark.asyncio
async def test_push_text_feishu_unnamed_probe_reports_failure_when_no_bot_owns_it():
    from app.channels import service as svc

    async def _md(*_a, **_k):
        raise RuntimeError("230002 bot is not in the chat")

    service = svc.ChannelService.__new__(svc.ChannelService)
    service._channels = {
        "feishu:a": SimpleNamespace(is_running=True, _instance_account_id="a", send_proactive_markdown=_md),
        "feishu:b": SimpleNamespace(is_running=True, _instance_account_id="b", send_proactive_markdown=_md),
    }

    out = await service.push_text("feishu", "ou_nobody", "hi")

    assert out["ok"] is False
    assert "230002" in out["error"]
    assert out["hint"]


@pytest.mark.asyncio
async def test_push_text_feishu_named_bot_never_switches_identity():
    """A named account that is offline is an error, not a silent re-route."""
    from app.channels import service as svc

    async def _md(*_a, **_k):
        raise AssertionError("must not send through another bot")

    service = svc.ChannelService.__new__(svc.ChannelService)
    service._channels = {"feishu:other": SimpleNamespace(is_running=True, send_proactive_markdown=_md)}

    with pytest.raises(RuntimeError):
        await service.push_text("feishu", "ou_someone", "hi", account_id="sales-bot")


@pytest.mark.asyncio
async def test_push_text_feishu_honours_explicit_receive_id_type():
    """Legacy /feishu/push declares receive_id_type; the id prefix cannot reveal it."""
    from app.channels import service as svc

    seen: list[str] = []

    async def _md(receive_id, text, *, receive_id_type="chat_id", account_id="", title="", triggered_by=""):
        seen.append(receive_id_type)
        return {"ok": True, "delivery": "ok"}

    service = svc.ChannelService.__new__(svc.ChannelService)
    service._channels = {"feishu": SimpleNamespace(is_running=True, send_proactive_markdown=_md)}

    await service.push_text(
        "feishu", "9434ab", "hi", extra_metadata={"receive_id_type": "user_id"}
    )
    assert seen == ["user_id"]
