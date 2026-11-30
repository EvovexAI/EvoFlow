"""Short-TTL cache for ``_derive_tool_fields_for_mode`` (issue #120)."""

from __future__ import annotations

import time

import pytest


def test_cached_derive_hits_uncached_once(monkeypatch):
    from evoflow.persistence import session_tool_binding_repositories as repo

    monkeypatch.setattr(repo, "_DERIVE_FIELDS_CACHE_TTL_S", 2.0)
    repo.invalidate_derive_tool_fields_cache()

    calls: list[tuple[str, str]] = []

    def _fake_derive(session_key: str, mode: str) -> dict[str, list[str]]:
        calls.append((session_key, mode))
        return {
            "bound_tools": ["bash"],
            "loaded_deferred": [],
            "pending_activation": [],
            "effective_tools": ["bash"],
            "active_tools": ["bash"],
            "pending_tools": [],
        }

    monkeypatch.setattr(repo, "_derive_tool_fields_for_mode", _fake_derive)

    a = repo._cached_derive_tool_fields_for_mode("agent:worker:1", "agent")
    b = repo._cached_derive_tool_fields_for_mode("agent:worker:1", "agent")
    assert a["active_tools"] == ["bash"]
    assert b["active_tools"] == ["bash"]
    assert len(calls) == 1

    # Caller mutation must not poison the cache.
    a["active_tools"].append("poison")
    c = repo._cached_derive_tool_fields_for_mode("agent:worker:1", "agent")
    assert c["active_tools"] == ["bash"]
    assert len(calls) == 1


def test_cached_derive_invalidates_on_session(monkeypatch):
    from evoflow.persistence import session_tool_binding_repositories as repo

    monkeypatch.setattr(repo, "_DERIVE_FIELDS_CACHE_TTL_S", 30.0)
    repo.invalidate_derive_tool_fields_cache()

    calls = {"n": 0}

    def _fake_derive(session_key: str, mode: str) -> dict[str, list[str]]:
        calls["n"] += 1
        return {
            "bound_tools": [f"t{calls['n']}"],
            "loaded_deferred": [],
            "pending_activation": [],
            "effective_tools": [f"t{calls['n']}"],
            "active_tools": [f"t{calls['n']}"],
            "pending_tools": [],
        }

    monkeypatch.setattr(repo, "_derive_tool_fields_for_mode", _fake_derive)

    assert repo._cached_derive_tool_fields_for_mode("sk-a", "agent")["active_tools"] == ["t1"]
    repo.invalidate_derive_tool_fields_cache("sk-a")
    assert repo._cached_derive_tool_fields_for_mode("sk-a", "agent")["active_tools"] == ["t2"]
    assert calls["n"] == 2


def test_cached_derive_ttl_zero_disables(monkeypatch):
    from evoflow.persistence import session_tool_binding_repositories as repo

    monkeypatch.setattr(repo, "_DERIVE_FIELDS_CACHE_TTL_S", 0.0)
    repo.invalidate_derive_tool_fields_cache()
    calls = {"n": 0}

    def _fake_derive(session_key: str, mode: str) -> dict[str, list[str]]:
        calls["n"] += 1
        return {
            "bound_tools": [],
            "loaded_deferred": [],
            "pending_activation": [],
            "effective_tools": [],
            "active_tools": [],
            "pending_tools": [],
        }

    monkeypatch.setattr(repo, "_derive_tool_fields_for_mode", _fake_derive)
    repo._cached_derive_tool_fields_for_mode("sk", "agent")
    repo._cached_derive_tool_fields_for_mode("sk", "agent")
    assert calls["n"] == 2


def test_cached_derive_expires(monkeypatch):
    from evoflow.persistence import session_tool_binding_repositories as repo

    monkeypatch.setattr(repo, "_DERIVE_FIELDS_CACHE_TTL_S", 0.05)
    repo.invalidate_derive_tool_fields_cache()
    calls = {"n": 0}

    def _fake_derive(session_key: str, mode: str) -> dict[str, list[str]]:
        calls["n"] += 1
        return {
            "bound_tools": [],
            "loaded_deferred": [],
            "pending_activation": [],
            "effective_tools": [],
            "active_tools": [str(calls["n"])],
            "pending_tools": [],
        }

    monkeypatch.setattr(repo, "_derive_tool_fields_for_mode", _fake_derive)
    assert repo._cached_derive_tool_fields_for_mode("sk", "agent")["active_tools"] == ["1"]
    time.sleep(0.08)
    assert repo._cached_derive_tool_fields_for_mode("sk", "agent")["active_tools"] == ["2"]
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_execution_state_timeout_preserves_running_via_fallback(monkeypatch):
    """Timeout + cheap fallback must not claim idle when run is still running."""
    from evoflow.session_execution import queries as q

    async def _hang(_sk: str):
        await __import__("asyncio").sleep(10)
        return {}

    monkeypatch.setattr(q, "_EXECUTION_STATE_TIMEOUT_S", 0.05)
    monkeypatch.setattr(q, "_build_session_execution_state_inner", _hang)

    def _read(sk: str):
        return {
            "thread_id": "tid-1",
            "run_status": "running",
            "current_run_id": "run-1",
            "current_turn_started_at": "2026-11-30T01:00:00+00:00",
            "current_turn_ended_at": None,
        }

    async def _run_db(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    monkeypatch.setattr(q, "_run_db", _run_db)
    monkeypatch.setattr(q, "_read_chat_session_run_row", _read)

    out = await q.build_session_execution_state("agent:worker:x")
    assert out["degraded"] is True
    assert out["reason"] == "timeout"
    assert out["executing"] is True
    assert out["runStatus"] == "running"
    assert out["threadId"] == "tid-1"
    assert out["runId"] == "run-1"
