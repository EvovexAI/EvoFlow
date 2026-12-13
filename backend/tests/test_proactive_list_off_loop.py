"""Approvals/roles list serialization must not sync-hit SQLite on the asyncio loop."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_list_approvals_enriches_inside_to_thread() -> None:
    from evoflow.proactive import router as proactive_router

    captured: dict[str, object] = {}

    def fake_to_thread(fn, *args, **kwargs):  # noqa: ANN001
        captured["fn"] = fn
        captured["args"] = args
        return fn(*args, **kwargs)

    with patch.object(proactive_router.asyncio, "to_thread", side_effect=fake_to_thread):
        with patch.object(
            proactive_router,
            "_list_approvals_payload",
            return_value={"approvals": [], "count": 0},
        ) as payload:
            out = await proactive_router.list_approvals(status="pending", limit=50)

    assert out == {"approvals": [], "count": 0}
    assert captured.get("fn") is payload
    assert captured.get("args") == ("pending", 50)


@pytest.mark.asyncio
async def test_list_roles_serializes_inside_to_thread() -> None:
    from evoflow.proactive import router as proactive_router

    captured: dict[str, object] = {}

    def fake_to_thread(fn, *args, **kwargs):  # noqa: ANN001
        captured["fn"] = fn
        return fn(*args, **kwargs)

    with patch.object(proactive_router.asyncio, "to_thread", side_effect=fake_to_thread):
        with patch.object(
            proactive_router,
            "_list_roles_payload",
            return_value={"roles": [], "count": 0},
        ) as payload:
            out = await proactive_router.list_roles(status=None)

    assert out == {"roles": [], "count": 0}
    assert captured.get("fn") is payload


def test_list_approvals_payload_calls_enrich() -> None:
    from evoflow.proactive import router as proactive_router

    appr = MagicMock()
    appr.id = "a1"
    appr.initiative_id = "i1"
    appr.role_agent_code = "dev"
    appr.channel = "desktop"
    appr.feishu_message_id = ""
    appr.status = MagicMock(value="pending")
    appr.decided_by = ""
    appr.decided_at = None
    appr.decision_comment = ""
    appr.rejection_reason = ""
    appr.escalation_level = 0
    appr.created_at = ""
    appr.updated_at = ""
    appr.task_id = ""

    with patch.object(
        proactive_router.ProactiveRepository,
        "list_approvals",
        return_value=[appr],
    ):
        with patch.object(
            proactive_router,
            "_approval_to_dict",
            return_value={"id": "a1", "enriched": True},
        ) as enrich:
            out = proactive_router._list_approvals_payload("pending", 10)

    enrich.assert_called_once()
    assert enrich.call_args.kwargs.get("enrich") is True
    assert out["count"] == 1
    assert out["approvals"][0]["id"] == "a1"
