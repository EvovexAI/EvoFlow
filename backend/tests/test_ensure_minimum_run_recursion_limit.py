"""Gateway floor for lead_agent config.recursion_limit (middleware super-step budget)."""

from __future__ import annotations

from evoflow.langgraph_run_config import ensure_minimum_run_recursion_limit


def test_bumps_below_floor():
    body = {
        "assistant_id": "lead_agent",
        "config": {"recursion_limit": 60, "configurable": {"agent_name": "sales-bot"}},
    }
    out, meta = ensure_minimum_run_recursion_limit(body, floor=500)
    assert meta["changed"] is True
    assert meta["before"] == 60
    assert meta["after"] == 500
    assert meta["reason"] == "below_floor"
    assert out["config"]["recursion_limit"] == 500
    assert out["config"]["configurable"]["agent_name"] == "sales-bot"
    # Original body untouched
    assert body["config"]["recursion_limit"] == 60


def test_fills_missing_limit():
    body = {"assistant_id": "lead_agent", "config": {"configurable": {}}}
    out, meta = ensure_minimum_run_recursion_limit(body, floor=500)
    assert meta["changed"] is True
    assert meta["before"] is None
    assert meta["reason"] == "missing"
    assert out["config"]["recursion_limit"] == 500


def test_ok_when_already_above_floor():
    body = {"assistant_id": "lead_agent", "config": {"recursion_limit": 100_000}}
    out, meta = ensure_minimum_run_recursion_limit(body, floor=500)
    assert meta["changed"] is False
    assert meta["reason"] == "ok"
    assert out is body
    assert out["config"]["recursion_limit"] == 100_000


def test_skips_non_lead_assistant():
    body = {"assistant_id": "other_graph", "config": {"recursion_limit": 25}}
    out, meta = ensure_minimum_run_recursion_limit(body, floor=500)
    assert meta["changed"] is False
    assert meta["reason"] == "non_lead"
    assert out is body
    assert out["config"]["recursion_limit"] == 25
