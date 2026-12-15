"""list_push_targets must surface WeChat peers from the disk-backed token store.

Without this, agents never see weixin targets and ``channels.push`` to weixin
is unusable from the tool surface even though the channel is running.

The scan asks the *running* ChannelService which weixin accounts are live and
reads each account's ``_token_store``; it does not guess a directory, because
the gateway process often has no ``EVOFLOW_HOME`` set.
"""

from __future__ import annotations

from types import SimpleNamespace

from app.gateway import channel_result_push as crp


class _Store:
    def __init__(self, peers_by_account):
        self._peers = peers_by_account

    def cached_peers(self, account_id):
        return list(self._peers.get(account_id, []))


class _Service:
    def __init__(self, peers_by_account):
        self._store = _Store(peers_by_account)
        self._accounts = {f"weixin:{a}": True for a in peers_by_account}

    def running_accounts(self, name):
        if name != "weixin":
            return []
        return sorted(k.split(":", 1)[1] for k in self._accounts)

    def get_account_channel(self, name, account_id=""):
        if name != "weixin" or not account_id:
            return None
        if account_id not in {k.split(":", 1)[1] for k in self._accounts}:
            return None
        return SimpleNamespace(is_running=True, _token_store=self._store)


def _patch_service(monkeypatch, peers_by_account):
    import app.channels.service as svc_mod

    monkeypatch.setattr(svc_mod, "get_channel_service", lambda: _Service(peers_by_account))


def test_weixin_peers_appear_in_push_targets(monkeypatch):
    peer = "o9cq80yuGQX3qZ-A1S1BPM7fCnRA@im.wechat"
    _patch_service(monkeypatch, {"a20c5a2a3092@im.bot": [peer]})

    targets = crp.list_push_targets(limit=50)
    wx = [t for t in targets if t.get("channel") == "weixin"]
    assert wx, "weixin peers from the token store must be listed"
    item = next(t for t in wx if t["targetId"] == peer)
    assert item["source"] == "weixin_token_store"
    assert "微信" in item["label"]


def test_token_store_with_multiple_peers_all_listed(monkeypatch):
    peers = [
        "o9cq80yuGQX3qZ-A1S1BPM7fCnRA@im.wechat",
        "o9cq8003-Nvc6UDRMlbDNI_sFuPE@im.wechat",
    ]
    _patch_service(monkeypatch, {"a20c5a2a3092@im.bot": peers})

    targets = crp.list_push_targets(limit=50)
    ids = {t["targetId"] for t in targets if t.get("channel") == "weixin"}
    assert set(peers) <= ids


def test_no_weixin_account_running_yields_no_weixin_targets(monkeypatch):
    _patch_service(monkeypatch, {})
    targets = crp.list_push_targets(limit=50)
    assert not [t for t in targets if t.get("channel") == "weixin"]
