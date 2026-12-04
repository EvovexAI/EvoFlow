"""Follow-mode sessions must resolve context window via the live model ladder.

When ``model_name`` is unset (跟随岗位/智能体/主模型), compaction + ``<context_usage>``
used to fall through to DEFAULT 256k while the header ring used the catalog
window for Xing / primary (512K) — tip and UI disagreed.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from evoflow.agents.middlewares.context_compaction_middleware import _model_name_from_runtime


class _Runtime:
    def __init__(self, context: dict) -> None:
        self.context = context


def test_follow_mode_uses_resolve_run_model_not_none():
    rt = _Runtime(
        {
            "session_key": "proactive:aigc-remaker:chat:x",
            "agent_name": "aigc-remaker",
            "thread_id": "tid-1",
            # intentionally no model_name — follow mode
        }
    )
    with (
        patch(
            "evoflow.persistence.session_repositories.get_model_name_for_thread",
            return_value=None,
        ),
        patch(
            "evoflow.persistence.session_repositories.get_model_name_for_session_key",
            return_value=None,
        ),
        patch(
            "evoflow.proactive.chat_session.apply_role_model_to_run_cfg",
            lambda cfg: None,
        ),
        patch(
            "evoflow.models.resolver.resolve_run_model",
            return_value="Xing4.1-Preview",
        ) as resolve,
    ):
        assert _model_name_from_runtime(rt) == "Xing4.1-Preview"
        resolve.assert_called_once()
        kwargs = resolve.call_args.kwargs
        assert kwargs.get("agent_code") == "aigc-remaker"
        assert kwargs.get("require_configured") is False


def test_role_work_model_fills_before_resolve():
    rt = _Runtime(
        {
            "session_key": "proactive:fullstack-dev:chat:x",
            "proactive_agent_code": "fullstack-dev",
        }
    )

    def _apply(cfg):
        cfg["model_name"] = "kimi-from-role"

    with (
        patch(
            "evoflow.persistence.session_repositories.get_model_name_for_thread",
            return_value=None,
        ),
        patch(
            "evoflow.persistence.session_repositories.get_model_name_for_session_key",
            return_value=None,
        ),
        patch(
            "evoflow.proactive.chat_session.apply_role_model_to_run_cfg",
            side_effect=_apply,
        ),
        patch(
            "evoflow.models.resolver.resolve_run_model",
            side_effect=lambda **kw: str((kw.get("cfg") or {}).get("model_name") or ""),
        ),
    ):
        assert _model_name_from_runtime(rt) == "kimi-from-role"


def test_explicit_context_model_name_wins():
    rt = _Runtime({"model_name": "coding-glm-5.3-flash", "agent_name": "main"})
    with patch(
        "evoflow.models.resolver.resolve_run_model",
        side_effect=AssertionError("must not fall through when pin present"),
    ):
        assert _model_name_from_runtime(rt) == "coding-glm-5.3-flash"


def test_hint_window_matches_resolved_model(monkeypatch):
    """``<context_usage>`` denominator must use the follow-mode model window."""
    from langchain_core.messages import ToolMessage
    from langgraph.prebuilt.tool_node import ToolCallRequest

    from evoflow.agents.middlewares.context_usage_hint_middleware import (
        ContextUsageHintMiddleware,
    )

    monkeypatch.setattr(
        "evoflow.agents.middlewares.context_compaction_middleware._model_name_from_runtime",
        lambda runtime: "Xing4.1-Preview",
    )
    monkeypatch.setattr(
        "evoflow.utils.model_context_length.resolve_model_context_length",
        lambda name, **k: 524_288 if name == "Xing4.1-Preview" else 256_000,
    )

    from evoflow.agents.context_compaction_core import compaction_token_snapshot as real

    monkeypatch.setattr(
        "evoflow.agents.context_compaction_core.compaction_token_snapshot",
        lambda msgs, context_length=0: {
            **real(msgs, context_length=context_length),
            "pct_of_context": 40.0,
            "gate_tokens": 200_000,
            "message_count": 10,
        },
    )

    msgs = [SimpleNamespace()]  # unused — snapshot mocked
    from langchain_core.messages import AIMessage, HumanMessage

    msgs = [HumanMessage(content="q"), AIMessage(content="a")]
    req = ToolCallRequest(
        tool_call={"name": "read", "id": "tc-1", "args": {}},
        tool=None,
        state={"messages": msgs},
        runtime=_Runtime({"session_key": "proactive:aigc-remaker:chat:x"}),
    )
    mw = ContextUsageHintMiddleware()

    def handler(_request):
        return ToolMessage(content="ok", tool_call_id="tc-1", name="read")

    out = mw.wrap_tool_call(req, handler)
    body = str(out.content or "")
    assert "<context_usage>" in body
    assert "524288" in body.replace(",", "")
    assert "256000" not in body.replace(",", "")
