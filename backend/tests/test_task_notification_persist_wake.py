"""Wake <task-notification> must persist for hydrate while staying UI-hidden."""

from __future__ import annotations

import pytest


@pytest.fixture()
def _schema_ready(tmp_path, monkeypatch):
    db_path = tmp_path / "wake_notif.db"
    monkeypatch.setenv("EVOFLOW_DB_PATH", str(db_path))
    from evoflow.persistence.db import get_db, reset_db_for_tests
    from evoflow.persistence.schema import ensure_app_schema

    reset_db_for_tests()
    ensure_app_schema(get_db())
    yield
    reset_db_for_tests()


def test_append_persists_task_notification_hidden_from_display(_schema_ready):
    from evoflow.persistence import chat_message_repositories as repo
    from evoflow.persistence.db import get_db

    sk = "proactive:emp-a:chat:1"
    get_db().execute(
        "INSERT INTO evoflow_chat_sessions (session_key, thread_id, title, created_at, updated_at, is_deleted) "
        "VALUES (?,?,?,?,?,0)",
        (sk, "tid-1", "t", "2026-12-03T00:00:00+08:00", "2026-12-03T00:00:00+08:00"),
    )
    get_db().commit()

    body = (
        "<task-notification>\n"
        "<task-id>ccc_abc123</task-id>\n"
        "<kind>collab_chat_receipt</kind>\n"
        "<title>协作完成 · remaker</title>\n"
        "<status>completed</status>\n"
        "<summary>对方已结束</summary>\n"
        "</task-notification>"
    )
    mid = "task-notification-batch:deadbeef"
    row = repo.append_message(
        sk,
        role="user",
        content=body,
        message_id=mid,
        tool_name="task-notification",
        thread_id="tid-1",
    )
    assert row is not None, "wake notification must persist for hydrate"
    assert row.get("message_id") == mid

    raw = repo.list_messages(sk, limit=10)
    assert any(str(r.get("message_id") or "") == mid for r in raw)

    visible = repo.list_messages_for_display(sk, limit=10)
    assert all(
        not str((r.get("payload") or {}).get("content") or r.get("content") or "").lstrip().startswith(
            "<task-notification>"
        )
        for r in visible
    ), "must stay hidden from display path"


def test_note_resume_turn_outcome_marks_resume_failed(_schema_ready):
    from evoflow.collab.chat_callback import (
        get_call_with_trail,
        note_resume_turn_outcome,
        register_collab_chat_call,
    )
    from evoflow.persistence import collab_chat_call_repositories as repo

    doc = register_collab_chat_call(
        target_agent="emp-b",
        target_session_key="proactive:emp-b:chat:1",
        initiator_agent="emp-a",
        initiator_session_key="proactive:emp-a:chat:1",
    )
    cid = doc["call_id"]
    repo.patch_call(cid, status="resumed", resume_woke_at="2026-12-03T13:00:00+08:00")
    note_resume_turn_outcome(
        cid,
        ok=False,
        phase="persist_failed",
        detail={"message_id": "task-notification-batch:x"},
    )
    trail = get_call_with_trail(cid)
    assert trail and trail["status"] == "resume_failed"
    kinds = [e.get("kind") for e in trail.get("events") or []]
    assert "resume_persist_failed" in kinds
