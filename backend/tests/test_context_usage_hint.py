"""上下文占用自省提示（context_usage_hint）回归。

钉三条：低占用不挂、高占用挂到 ToolMessage 末尾、同文/同批不重复。
且**禁止**再以 SystemMessage 注入（会打穿 prompt cache）。
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolCallRequest

from evoflow.agents.middlewares import context_usage_hint_middleware as hint_mod
from evoflow.agents.middlewares.context_usage_hint_middleware import (
    _HINT_NAME,
    ContextUsageHintMiddleware,
)


class _FakeRuntime:
    def __init__(self, session_key: str = "agent:main:hint") -> None:
        self.context = {
            "session_key": session_key,
            "thread_id": "tid-hint",
            "model_name": "test-model",
        }


class _FakeRuntimeWithAgent:
    def __init__(self, agent_code: str) -> None:
        self.context = {
            "session_key": f"agent:{agent_code}:hint",
            "thread_id": f"tid-{agent_code}",
            "model_name": "test-model",
            "agent_name": agent_code,
        }


def _big_transcript(rounds: int = 60):
    msgs = []
    for i in range(rounds):
        msgs.append(HumanMessage(content=f"第{i}轮提问：" + "细节描述。" * 200))
        msgs.append(AIMessage(content=f"第{i}轮回答：" + "处理结果。" * 200))
    return msgs


def _small_transcript():
    return [HumanMessage(content="你好"), AIMessage(content="在。")]


def _tool_request(messages, runtime, *, tool_name: str = "read") -> ToolCallRequest:
    return ToolCallRequest(
        tool_call={"name": tool_name, "id": "tc-1", "args": {}},
        tool=None,
        state={"messages": messages},
        runtime=runtime,
    )


def _run_wrap(mw, messages, runtime, *, tool_body: str = "ok tool result"):
    req = _tool_request(messages, runtime)

    def handler(_request):
        return ToolMessage(content=tool_body, tool_call_id="tc-1", name="read")

    return mw.wrap_tool_call(req, handler)


def _hint_from_tool(out) -> str:
    if not isinstance(out, ToolMessage):
        return ""
    text = str(out.content or "")
    if "<context_usage>" not in text:
        return ""
    return text


@pytest.fixture
def patch_window(monkeypatch):
    def _set(window: int):
        monkeypatch.setattr(
            "evoflow.utils.model_context_length.resolve_model_context_length",
            lambda *a, **k: window,
        )

    return _set


def test_low_usage_does_not_inject(patch_window):
    patch_window(256_000)
    mw = ContextUsageHintMiddleware()
    out = _run_wrap(mw, _small_transcript(), _FakeRuntime())
    assert "<context_usage>" not in str(out.content or "")


def test_high_usage_injects_with_real_numbers(patch_window):
    patch_window(8_000)
    mw = ContextUsageHintMiddleware()
    out = _run_wrap(mw, _big_transcript(10), _FakeRuntime())
    body = _hint_from_tool(out)
    assert body
    assert "sessions.compact" in body
    assert "summary" in body
    assert "%" in body
    assert "tokens" in body
    assert "8000" in body or "8,000" in body
    assert "ok tool result" in str(out.content)


def test_same_hint_not_duplicated(patch_window):
    patch_window(40_000)
    mw = ContextUsageHintMiddleware()
    msgs = _big_transcript(10)
    first = _run_wrap(mw, msgs, _FakeRuntime())
    assert _hint_from_tool(first)

    # 同批已挂过：再包一条不应重复
    msgs2 = [*msgs, first]
    second = _run_wrap(mw, msgs2, _FakeRuntime(), tool_body="second tool")
    assert "<context_usage>" not in str(second.content or "")


def test_hint_refreshes_when_usage_jumps(patch_window, monkeypatch):
    patch_window(1_000_000)
    mw = ContextUsageHintMiddleware()
    msgs = _big_transcript(3)

    from evoflow.agents.context_compaction_core import compaction_token_snapshot as real

    def _snap_with(pct):
        def _f(m, context_length=0):
            return {**real(m, context_length=context_length), "pct_of_context": pct}

        return _f

    monkeypatch.setattr(
        "evoflow.agents.context_compaction_core.compaction_token_snapshot",
        _snap_with(40.0),
    )
    first = _run_wrap(mw, msgs, _FakeRuntime())
    assert _hint_from_tool(first)

    # 跨轮：上一条已在历史，占用只涨 3 点 → 不刷新
    monkeypatch.setattr(
        "evoflow.agents.context_compaction_core.compaction_token_snapshot",
        _snap_with(43.0),
    )
    mid = _run_wrap(mw, [*msgs, first], _FakeRuntime(), tool_body="mid")
    assert "<context_usage>" not in str(mid.content or "")

    # 涨到 61% → 刷新（新一轮批次，历史里只有旧 hint）
    # 先造一条「上轮」tool 带旧 hint，再开新 AI tool_calls 批
    prior = ToolMessage(content=str(first.content), tool_call_id="old", name="read")
    new_ai = AIMessage(
        content="",
        tool_calls=[{"name": "read", "id": "tc-2", "args": {}}],
    )
    monkeypatch.setattr(
        "evoflow.agents.context_compaction_core.compaction_token_snapshot",
        _snap_with(61.0),
    )
    out = _run_wrap(mw, [*msgs, prior, new_ai], _FakeRuntime(), tool_body="new")
    assert _hint_from_tool(out)


def test_threshold_boundary(patch_window, monkeypatch):
    patch_window(1_000_000)
    mw = ContextUsageHintMiddleware()
    from evoflow.agents.context_compaction_core import compaction_token_snapshot as real

    monkeypatch.setattr(
        "evoflow.agents.context_compaction_core.compaction_token_snapshot",
        lambda msgs, context_length=0: {
            **real(msgs, context_length=context_length),
            "pct_of_context": 34.9,
        },
    )
    out = _run_wrap(mw, _big_transcript(3), _FakeRuntime())
    assert "<context_usage>" not in str(out.content or "")

    monkeypatch.setattr(
        "evoflow.agents.context_compaction_core.compaction_token_snapshot",
        lambda msgs, context_length=0: {
            **real(msgs, context_length=context_length),
            "pct_of_context": 35.1,
        },
    )
    out2 = _run_wrap(mw, _big_transcript(3), _FakeRuntime())
    assert _hint_from_tool(out2)


def test_hint_never_breaks_main_flow(monkeypatch):
    monkeypatch.setattr(
        "evoflow.utils.model_context_length.resolve_model_context_length",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    mw = ContextUsageHintMiddleware()
    out = _run_wrap(mw, _big_transcript(2), _FakeRuntime())
    assert isinstance(out, ToolMessage)
    assert "<context_usage>" not in str(out.content or "")


def test_hint_name_constant_still_hidden_for_legacy_system():
    from evoflow.agents.message_analysis_utils import is_synthetic_user_message

    assert is_synthetic_user_message(SystemMessage(name=_HINT_NAME, content="x")) is True


def test_hint_is_not_system_message(patch_window):
    patch_window(8_000)
    mw = ContextUsageHintMiddleware()
    out = _run_wrap(mw, _big_transcript(10), _FakeRuntime())
    assert isinstance(out, ToolMessage)
    assert not isinstance(out, SystemMessage)


def _snap_pct(monkeypatch, pct: float):
    from evoflow.agents.context_compaction_core import compaction_token_snapshot as real

    monkeypatch.setattr(
        "evoflow.agents.context_compaction_core.compaction_token_snapshot",
        lambda msgs, context_length=0: {
            **real(msgs, context_length=context_length),
            "pct_of_context": pct,
        },
    )


@pytest.mark.parametrize(
    "pct,expect_kw,forbid_kw",
    [
        (40.0, "可以压但不急", "该压了"),
        (65.0, "建议压", "可以压但不急"),
        (88.0, "该压了", "可以压但不急"),
    ],
)
def test_hint_tiers_match_usage(patch_window, monkeypatch, pct, expect_kw, forbid_kw):
    patch_window(1_000_000)
    _snap_pct(monkeypatch, pct)
    mw = ContextUsageHintMiddleware()
    body = _hint_from_tool(_run_wrap(mw, _big_transcript(3), _FakeRuntime()))
    assert body
    assert expect_kw in body
    assert forbid_kw not in body


def test_hint_high_usage_explains_consequence(patch_window, monkeypatch):
    patch_window(1_000_000)
    _snap_pct(monkeypatch, 90.0)
    body = _hint_from_tool(
        _run_wrap(ContextUsageHintMiddleware(), _big_transcript(3), _FakeRuntime())
    )
    assert "另一个压缩模型" in body or "自动压缩" in body


def test_high_usage_forces_reinject_despite_dedup(patch_window, monkeypatch):
    patch_window(1_000_000)
    mw = ContextUsageHintMiddleware()
    msgs = _big_transcript(3)

    _snap_pct(monkeypatch, 86.0)
    first = _run_wrap(mw, msgs, _FakeRuntime())
    assert _hint_from_tool(first)

    prior = ToolMessage(content=str(first.content), tool_call_id="old", name="read")
    new_ai = AIMessage(
        content="",
        tool_calls=[{"name": "read", "id": "tc-2", "args": {}}],
    )
    _snap_pct(monkeypatch, 89.0)
    again = _run_wrap(mw, [*msgs, prior, new_ai], _FakeRuntime(), tool_body="again")
    assert _hint_from_tool(again)


def _inject_with_agent(monkeypatch, patch_window, agent_code: str) -> str:
    patch_window(20_000)
    monkeypatch.setattr(
        hint_mod, "_resolve_self_compact", lambda runtime: (False, "platform_not_mounted")
    )
    out = _run_wrap(
        ContextUsageHintMiddleware(),
        _big_transcript(3),
        _FakeRuntimeWithAgent(agent_code),
    )
    body = _hint_from_tool(out)
    assert body
    return body


def test_hint_without_platform_capability_does_not_point_at_unavailable_tool(
    patch_window, monkeypatch
):
    body = _inject_with_agent(monkeypatch, patch_window, "tech-director")
    assert 'platform(action="sessions.compact"' not in body
    assert "没有压缩入口" in body
    assert "90%" in body


def test_hint_with_platform_capability_keeps_actionable_recipe(patch_window, monkeypatch):
    patch_window(20_000)
    monkeypatch.setattr(hint_mod, "_resolve_self_compact", lambda runtime: (True, ""))
    out = _run_wrap(
        ContextUsageHintMiddleware(),
        _big_transcript(3),
        _FakeRuntimeWithAgent("self-evolution-bot"),
    )
    body = _hint_from_tool(out)
    assert 'platform(action="sessions.compact"' in body
    assert "没有压缩入口" not in body


def test_self_compact_probe_reads_real_role_config():
    from evoflow.agents.middlewares.context_usage_hint_middleware import _resolve_self_compact

    def _probe(code: str):
        return _resolve_self_compact(_FakeRuntimeWithAgent(code))

    # 本岗（进化助手）应能自助压缩；其它岗位视本机配置，只断言结构。
    assert _probe("self-evolution-bot")[0] is True
    td_ok, td_reason = _probe("tech-director")
    assert isinstance(td_ok, bool)
    assert isinstance(td_reason, str)
