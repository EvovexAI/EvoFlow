"""``ChannelService.get_account_channel`` must find multi-account bot instances.

Multi-account channels register instances only under ``"<name>:<account_id>"``
and never a bare ``"<name>"`` slot. Proactive push used to look up the bare name,
so ``POST /api/channels/push`` answered "Channel weixin is not running" while the
bot was demonstrably online (``/api/channels`` listed ``bound_accounts``) — a
false negative that made every proactive send look impossible.

Resolution rules pinned here:
- explicit ``account_id`` → that exact slot, nothing else;
- no ``account_id`` → bare slot, then the channel-wide configured account, then
  the single running account;
- several running accounts + no account named → ``None`` (never guess a bot).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.channels.service import (
    ChannelAccountAmbiguous,
    ChannelAccountNotRunning,
    ChannelService,
)


def _svc(*keys: str, config: dict[str, Any] | None = None) -> ChannelService:
    svc = ChannelService(channels_config=config or {})
    for key in keys:
        svc._channels[key] = SimpleNamespace(is_running=True)
    return svc


def test_single_running_account_is_found_without_account_id():
    svc = _svc("weixin:a20c@im.bot")
    ch = svc.get_account_channel("weixin")
    assert ch is not None
    assert ch.is_running


def test_explicit_account_id_picks_that_slot():
    svc = _svc("weixin:acc-a", "weixin:acc-b")
    assert svc.get_account_channel("weixin", "acc-b") is svc._channels["weixin:acc-b"]
    assert svc.get_account_channel("weixin", "acc-missing") is None


def test_ambiguous_multi_account_refuses_to_guess():
    svc = _svc("feishu:salaries", "feishu:marketing")
    assert svc.get_account_channel("feishu") is None
    assert svc.running_accounts("feishu") == ["marketing", "salaries"]


def test_configured_default_account_wins_over_ambiguity():
    svc = _svc(
        "weixin:acc-a",
        "weixin:acc-b",
        config={"weixin": {"enabled": True, "account_id": "acc-b"}},
    )
    assert svc.get_account_channel("weixin") is svc._channels["weixin:acc-b"]


def test_stopped_account_is_not_returned():
    svc = _svc("wework:acc-a")
    svc._channels["wework:acc-a"] = SimpleNamespace(is_running=False)
    assert svc.get_account_channel("wework", "acc-a") is None
    assert svc.get_account_channel("wework") is None


def test_bare_slot_still_works_for_single_instance_channels():
    svc = _svc("telegram")
    assert svc.get_account_channel("telegram") is svc._channels["telegram"]
    assert svc.running_accounts("telegram") == []


def test_unavailable_message_lists_running_accounts():
    svc = _svc("feishu:salaries", "feishu:marketing")
    # Named account that is not running: caller error, and the text must tell
    # the caller which accounts do exist.
    err = svc._unavailable_error("feishu", "nope")
    assert isinstance(err, ChannelAccountNotRunning)
    msg = str(err)
    assert "not running" in msg
    assert "salaries" in msg and "marketing" in msg


def test_unnamed_multi_account_is_ambiguous_not_outage():
    """A healthy multi-bot channel must not be reported as "not running"."""
    svc = _svc("feishu:salaries", "feishu:marketing")
    err = svc._unavailable_error("feishu")
    assert isinstance(err, ChannelAccountAmbiguous)
    assert err.running == ["marketing", "salaries"]
    msg = str(err)
    assert "account_id" in msg and "salaries" in msg and "marketing" in msg


def test_single_running_account_unavailable_is_plain_outage():
    """No account named and one bot online but unreachable -> outage error."""
    svc = _svc(config={"weixin": {}})
    err = svc._unavailable_error("weixin")
    assert not isinstance(err, ChannelAccountAmbiguous)
    assert not isinstance(err, ChannelAccountNotRunning)
    assert "not running" in str(err)


def test_named_missing_account_is_caller_error():
    svc = _svc("weixin:acctA")
    err = svc._unavailable_error("weixin", "acctB")
    assert isinstance(err, ChannelAccountNotRunning)
    assert "acctA" in str(err)


def _feishu_svc(*account_ids: str, reject: tuple[str, ...] = ()) -> ChannelService:
    svc = ChannelService(channels_config={})

    class _Ch:
        is_running = True

        def __init__(self, aid: str) -> None:
            self.aid = aid
            self.sent: list[tuple[str, str]] = []

        async def send_proactive_markdown(
            self, receive_id, text, *, receive_id_type="chat_id", account_id="", **kw
        ):
            # Must stamp the slot this instance subscribed, else the bus has no
            # route for ``account=-`` and every dedicated-instance send fails.
            if str(account_id or "") != self.aid:
                raise RuntimeError(
                    f"Feishu outbound slot not registered (channel=feishu, account={account_id or '-'})"
                )
            if self.aid in reject:
                raise RuntimeError(f"Feishu message.create failed: bot {self.aid} cannot reach {receive_id}")
            self.sent.append((receive_id, receive_id_type))

    for aid in account_ids:
        svc._channels[f"feishu:{aid}"] = _Ch(aid)
    return svc


async def test_feishu_push_markdown_without_account_probes_until_one_works():
    """Multi-bot install: caller only knows the id, so the right bot must be found."""
    svc = _feishu_svc("aaa", "bbb", "ccc", reject=("aaa", "bbb"))

    await svc.feishu_push_markdown("ou_x", "hi", receive_id_type="open_id")

    sent_by = {aid: ch.sent for aid, ch in svc._channels.items()}
    assert sent_by["feishu:aaa"] == []
    assert sent_by["feishu:bbb"] == []
    assert sent_by["feishu:ccc"] == [("ou_x", "open_id")]


async def test_feishu_probe_prefers_learned_automation_account(monkeypatch):
    """Learned bot owns the default chat — try it first, not alphabetical spam."""
    monkeypatch.setattr(
        "app.channels.feishu_automation_learned_chat.read_learned_feishu_automation_account_id",
        lambda: "sales-bot",
    )
    # Alphabetical would hit aigc-remaker first; learned must go first and succeed.
    svc = _feishu_svc("aigc-remaker", "news-analyst", "sales-bot")

    await svc.feishu_push_markdown("oc_af07", "weekly", receive_id_type="chat_id")

    assert svc._channels["feishu:aigc-remaker"].sent == []
    assert svc._channels["feishu:news-analyst"].sent == []
    assert svc._channels["feishu:sales-bot"].sent == [("oc_af07", "chat_id")]


async def test_feishu_push_markdown_reports_when_no_bot_can_deliver():
    svc = _feishu_svc("aaa", "bbb", reject=("aaa", "bbb"))

    try:
        await svc.feishu_push_markdown("ou_y", "hi")
    except RuntimeError as e:
        msg = str(e)
        assert "No running Feishu account could deliver" in msg
        assert "aaa" in msg and "bbb" in msg
    else:  # pragma: no cover
        raise AssertionError("silent success would hide a real delivery failure")


async def test_feishu_push_markdown_with_explicit_account_does_not_probe():
    svc = _feishu_svc("aaa", "bbb")

    await svc.feishu_push_markdown("oc_1", "hi", account_id="bbb")

    assert svc._channels["feishu:aaa"].sent == []
    assert svc._channels["feishu:bbb"].sent == [("oc_1", "chat_id")]


def _feishu_svc_soft(*account_ids: str, fail_ok_false: tuple[str, ...] = ()) -> ChannelService:
    """Feishu bots whose send **returns** ``{"ok": False}`` instead of raising.

    ``FeishuChannel.send_proactive_markdown`` funnels through the message bus,
    and the bus reports an API rejection as a return value, not an exception.
    A probe loop that only guards with ``try/except`` therefore treats the first
    (wrong) bot's failure as success: the reminder is audited as ``error`` while
    the automation reports ``push: ok``, and the correct bot is never tried.
    """
    svc = ChannelService(channels_config={})

    class _Ch:
        is_running = True

        def __init__(self, aid: str) -> None:
            self.aid = aid
            self.sent: list[str] = []

        async def send_proactive_markdown(
            self, receive_id, text, *, receive_id_type="chat_id", account_id="", **kw
        ):
            if self.aid in fail_ok_false:
                return {
                    "ok": False,
                    "delivery": "callback_error",
                    "error": "Feishu message.create failed: code=99992361, msg=open_id cross app",
                }
            self.sent.append(receive_id)
            return {"ok": True, "delivery": "ok", "error": ""}

    for aid in account_ids:
        svc._channels[f"feishu:{aid}"] = _Ch(aid)
    return svc


async def test_probe_continues_past_a_bot_that_returns_ok_false():
    """ok=False must count as failure so the next bot still gets a turn."""
    svc = _feishu_svc_soft("aaa", "bbb", fail_ok_false=("aaa",))

    await svc.feishu_push_markdown("ou_x", "hi", receive_id_type="open_id")

    assert svc._channels["feishu:aaa"].sent == []
    assert svc._channels["feishu:bbb"].sent == ["ou_x"]


async def test_probe_raises_when_every_bot_returns_ok_false():
    svc = _feishu_svc_soft("aaa", "bbb", fail_ok_false=("aaa", "bbb"))

    try:
        await svc.feishu_push_markdown("ou_y", "hi", receive_id_type="open_id")
    except RuntimeError as e:
        assert "No running Feishu account could deliver" in str(e)
        assert "open_id cross app" in str(e)
    else:  # pragma: no cover
        raise AssertionError("ok=False must not be reported as a delivered push")


async def test_explicit_account_reports_ok_false_as_failure():
    svc = _feishu_svc_soft("aaa", "bbb", fail_ok_false=("bbb",))

    try:
        await svc.feishu_push_markdown("oc_1", "hi", account_id="bbb")
    except RuntimeError as e:
        assert "open_id cross app" in str(e)
    else:  # pragma: no cover
        raise AssertionError("explicit-account send must not swallow ok=False")
