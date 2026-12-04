"""embed_client 两截超时预算：加载期给足冷加载余量，编码期按批量给。

背景（现网 kb_59142d9a1a12450f955415dc9c69b88b，2026-12-03）：
bash 直接 spawn embed worker 本机 7s 出向量；网关内 spawn 在约 10 个 python
进程争 CPU 时冷加载 >120s，被固定 120s 看门狗误杀 → embeddedChunks=0、
vectorized=false、vectorDegraded=30。修复：从未应答（加载期）给足预算，
已应答（编码期）按批量给。

本测试不加载真实 torch/模型：只钉住预算行为 + 接线（watchdog 真的被启动、
计时器真的拿到 effective_timeout），与 test_win32_local_embed_gate 同一
「测接线」口径。
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from evoflow.knowledge.embedding import embed_client as ec

_FAKE_N = 1  # _run 调用前写入：假进程按此数量回向量


def _fake_popen():
    return SimpleNamespace(
        pid=12345,
        stdin=SimpleNamespace(write=lambda *_a, **_k: None, flush=lambda: None),
        stdout=SimpleNamespace(
            readline=lambda: (
                '{"ok":true,"vectors":'
                + json.dumps([[0.1, 0.2]] * _FAKE_N)
                + '}\n'
            ).encode()
        ),
        poll=lambda: None,
        kill=lambda: None,
    )


@pytest.fixture(autouse=True)
def _clean_globals(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(ec, "_proc", None)
    monkeypatch.setattr(ec, "_requests_served", 0)
    monkeypatch.setattr(ec, "_spawn", _fake_popen)
    global _FAKE_N
    _FAKE_N = 1
    yield
    monkeypatch.setattr(ec, "_proc", None)
    monkeypatch.setattr(ec, "_requests_served", 0)
    _FAKE_N = 1


def _run(texts, timeout_s=120.0, monkeypatch=None):
    """跑一次 embed_texts_via_worker，返回 (vectors, watchdog_timeout)。"""
    captured: dict[str, float] = {}
    real_timer = threading.Timer

    def _capture(interval, fn, args=()):
        captured["timeout"] = float(interval)
        t = real_timer(interval, fn, args)
        t.start = lambda: None  # 测试里不真启动，避免看门狗误杀假进程
        return t

    monkeypatch.setattr(ec.threading, "Timer", _capture)
    global _FAKE_N
    _FAKE_N = len(texts)
    vectors = ec.embed_texts_via_worker(
        texts, model_id="BAAI/bge-small-zh-v1.5", timeout_s=timeout_s
    )
    return vectors, captured.get("timeout")


def test_first_request_gets_load_budget(monkeypatch):
    """从未应答（加载期）：即使 timeout_s=120，也必须拿到 ≥600s 冷加载预算。"""
    vectors, t = _run(["a", "b"], monkeypatch=monkeypatch)
    assert vectors == [[0.1, 0.2], [0.1, 0.2]]
    assert t is not None and t >= 600.0


def test_load_budget_env_override(monkeypatch):
    """加载期预算可用 EVOFLOW_EMBED_WORKER_LOAD_TIMEOUT_SEC 缩小（可调口）。"""
    monkeypatch.setenv("EVOFLOW_EMBED_WORKER_LOAD_TIMEOUT_SEC", "90")
    vectors, t = _run(["a"], monkeypatch=monkeypatch)
    assert vectors == [[0.1, 0.2]]
    assert t is not None and 90.0 <= t < 600.0


def test_served_request_gets_batch_budget(monkeypatch):
    """已应答过的 worker（编码期）：预算按批量走，1.2s/条 + 60s 底。"""
    ec._requests_served = 1  # 模拟已应答过（模型已加载）
    vectors, t = _run(["a"] * 50, timeout_s=120.0, monkeypatch=monkeypatch)
    assert vectors == [[0.1, 0.2]] * 50
    assert t is not None and abs(t - (60.0 + 1.2 * 50)) < 1e-6


def test_watchdog_still_started_in_load_phase(monkeypatch):
    """接线判据：加载期也必须真的启动看门狗（否则 worker 真挂死时无界阻塞回归）。"""
    started: list[bool] = []
    real_timer = threading.Timer

    def _capture(interval, fn, args=()):
        t = real_timer(interval, fn, args)

        def _start():
            started.append(True)

        t.start = _start
        return t

    monkeypatch.setattr(ec.threading, "Timer", _capture)
    ec.embed_texts_via_worker(["a"], model_id="m", timeout_s=120.0)
    assert started == [True]


def test_zero_timeout_disables_watchdog_without_unbound_error(monkeypatch):
    """timeout_s=0：看门狗不启动，readline 正常返回，不得 UnboundLocalError。"""
    vectors, t = _run(["a"], timeout_s=0.0, monkeypatch=monkeypatch)
    assert vectors == [[0.1, 0.2]]
    assert t is None
