#!/usr/bin/env python3
"""Diagnose collab chat_send notify / auto_resume trails.

Usage (from backend/):
  python packages/harness/scripts/collab_chat_diag.py
  python packages/harness/scripts/collab_chat_diag.py --call ccc_xxx
  python packages/harness/scripts/collab_chat_diag.py --agent aigc-prompt-reverser --limit 10

Looks for stranded resumes: status=resumed + resume_woke but no wake row in
initiator transcript and no resume_persisted / resume_turn_started events.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any


def _row(r: Any) -> dict[str, Any]:
    if r is None:
        return {}
    if isinstance(r, dict):
        return r
    try:
        return dict(r)
    except Exception:
        return {}


def _retry_call(cid: str) -> int:
    import time

    from evoflow.collab.chat_callback import _maybe_resume_initiator, get_call_with_trail
    from evoflow.persistence import collab_chat_call_repositories as repo
    from evoflow.persistence.db import get_db
    from evoflow.persistence.schema import ensure_app_schema
    from evoflow.persistence.session_runtime_repository import delete_inject_receipt
    from evoflow.subagents import detached_poll_scheduler as dps
    from evoflow.tools.zcode_port import notify_continuation as nc
    from evoflow.tools.zcode_port.notify_continuation import _dedup_discard

    ensure_app_schema(get_db())
    call = repo.get_call(cid)
    if not call:
        print(f"call not found: {cid}")
        return 1
    init_sk = str(call.get("initiator_session_key") or "").strip()
    mid = f"collab-receipt-turn:{cid}"
    if init_sk:
        try:
            delete_inject_receipt(init_sk, "task_notification_turn", mid)
        except Exception as exc:
            print(f"release claim warn: {exc}")
    _dedup_discard(mid)
    # Also drop merged batch mid from a prior strand if present.
    for r in get_db().execute(
        """
        SELECT source_ref FROM evoflow_session_inject_receipts
        WHERE session_key = ? AND source_kind = 'task_notification_turn'
          AND (source_ref = ? OR source_ref LIKE 'task-notification-batch:%')
        """,
        (init_sk, mid),
    ).fetchall():
        ref = str(r[0] or "")
        try:
            delete_inject_receipt(init_sk, "task_notification_turn", ref)
        except Exception:
            pass
        _dedup_discard(ref)

    repo.patch_call(cid, status="awaiting_resume")
    repo.append_call_event(
        cid,
        "resume_manual_retry",
        detail={"message_id": mid, "initiator_session_key": init_sk},
        actor="diag",
    )
    ok = _maybe_resume_initiator(repo.get_call(cid) or call)
    if not ok:
        trail = get_call_with_trail(cid) or {}
        print(json.dumps({"ok": False, "status": trail.get("status"), "call_id": cid}, ensure_ascii=False))
        return 2

    # CLI would otherwise exit before the 2.5s batch timer + detached turn.
    with nc._BATCH_LOCK:
        pending_tids = list(nc._PENDING.keys())
    for tid in pending_tids:
        nc._flush_thread_batch(tid)

    deadline = time.time() + 45.0
    persisted = False
    turn_noted = False
    while time.time() < deadline:
        # Wait detached coroutines (persist + worker start).
        with dps._lock:  # noqa: SLF001
            busy = bool(dps._tasks)  # noqa: SLF001
        trail = get_call_with_trail(cid) or {}
        kinds = [str(e.get("kind") or "") for e in trail.get("events") or []]
        persisted = "resume_persisted" in kinds
        turn_noted = any(
            k in kinds
            for k in ("resume_turn_started", "resume_turn_enqueued", "resume_turn_failed", "resume_persist_failed")
        )
        if (persisted or turn_noted) and not busy:
            break
        time.sleep(0.4)

    trail = get_call_with_trail(cid) or {}
    kinds = [str(e.get("kind") or "") for e in trail.get("events") or []]
    if "resume_turn_started" in kinds or "resume_turn_enqueued" in kinds:
        repo.patch_call(cid, status="resumed")
        status = "resumed"
        ok_final = True
    elif "resume_persisted" in kinds and "resume_turn_failed" in kinds:
        # SSOT wake row landed; LangGraph unreachable from this process (common for CLI).
        # Desktop gateway with the same fix will drive the turn; mark resume_failed for retry.
        status = "resume_failed"
        ok_final = True  # persist path verified
    elif "resume_persist_failed" in kinds or "resume_turn_failed" in kinds:
        status = str(trail.get("status") or "resume_failed")
        ok_final = False
    elif "resume_persisted" in kinds:
        repo.patch_call(cid, status="resumed")
        status = "resumed"
        ok_final = True
    else:
        status = str(trail.get("status") or "awaiting_resume")
        ok_final = False

    wake_n = 0
    if init_sk:
        wake_n = int(
            get_db()
            .execute(
                """
                SELECT COUNT(*) FROM evoflow_chat_messages
                WHERE session_key = ? AND role = 'user'
                  AND (tool_name = 'task-notification' OR content_json LIKE '%<task-notification>%')
                  AND created_at >= ?
                """,
                (init_sk, str(call.get("finished_at") or call.get("created_at") or "")),
            )
            .fetchone()[0]
            or 0
        )

    print(
        json.dumps(
            {
                "ok": ok_final,
                "queued": ok,
                "status": status,
                "call_id": cid,
                "wake_msgs": wake_n,
                "event_tail": kinds[-8:],
            },
            ensure_ascii=False,
        )
    )
    return 0 if ok_final else 2


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--call", default="", help="call_id (ccc_…)")
    parser.add_argument("--agent", default="", help="initiator or target agent_code")
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--json", action="store_true")
    parser.add_argument(
        "--retry-call",
        default="",
        help="release inject claim + re-queue auto_resume for one stranded call_id",
    )
    args = parser.parse_args()

    if args.retry_call:
        return _retry_call(str(args.retry_call).strip())

    from evoflow.persistence.db import get_db
    from evoflow.persistence.schema import ensure_app_schema

    ensure_app_schema(get_db())
    db = get_db()

    if args.call:
        rows = db.execute(
            "SELECT * FROM evoflow_collab_chat_calls WHERE call_id = ?",
            (str(args.call).strip(),),
        ).fetchall()
    elif args.agent:
        code = str(args.agent).strip()
        rows = db.execute(
            """
            SELECT * FROM evoflow_collab_chat_calls
            WHERE initiator_agent = ? OR target_agent = ?
            ORDER BY created_at DESC LIMIT ?
            """,
            (code, code, max(1, int(args.limit))),
        ).fetchall()
    else:
        rows = db.execute(
            """
            SELECT * FROM evoflow_collab_chat_calls
            ORDER BY created_at DESC LIMIT ?
            """,
            (max(1, int(args.limit)),),
        ).fetchall()

    out: list[dict[str, Any]] = []
    for raw in rows:
        call = _row(raw)
        cid = str(call.get("call_id") or "")
        evs = [
            _row(e)
            for e in db.execute(
                """
                SELECT at, kind, detail_json, actor
                FROM evoflow_collab_chat_call_events
                WHERE call_id = ? ORDER BY id
                """,
                (cid,),
            ).fetchall()
        ]
        kinds = [str(e.get("kind") or "") for e in evs]
        init_sk = str(call.get("initiator_session_key") or "").strip()
        wake_msgs = 0
        if init_sk:
            wake_msgs = int(
                db.execute(
                    """
                    SELECT COUNT(*) FROM evoflow_chat_messages
                    WHERE session_key = ?
                      AND role = 'user'
                      AND (
                        tool_name IN ('task-notification', 'subagent-notification')
                        OR content_json LIKE '%<task-notification>%'
                        OR content_json LIKE '%' || ? || '%'
                      )
                      AND created_at >= ?
                    """,
                    (
                        init_sk,
                        cid,
                        str(call.get("finished_at") or call.get("created_at") or ""),
                    ),
                ).fetchone()[0]
                or 0
            )
        stranded = (
            str(call.get("status") or "") in {"resumed", "resume_failed"}
            and bool(call.get("resume_woke_at"))
            and wake_msgs == 0
            and "resume_persisted" not in kinds
            and "resume_turn_started" not in kinds
        )
        item = {
            "call_id": cid,
            "status": call.get("status"),
            "target_agent": call.get("target_agent"),
            "initiator_agent": call.get("initiator_agent"),
            "initiator_session_key": init_sk,
            "notify_on_complete": bool(call.get("notify_on_complete")),
            "auto_resume": bool(call.get("auto_resume")),
            "created_at": call.get("created_at"),
            "finished_at": call.get("finished_at"),
            "resume_woke_at": call.get("resume_woke_at"),
            "event_kinds": kinds,
            "wake_msgs_after_finish": wake_msgs,
            "stranded": stranded,
            "summary_preview": str(call.get("summary") or "")[:160],
            "events": evs if args.call else None,
        }
        if not args.call:
            item.pop("events", None)
        out.append(item)

    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    if not out:
        print("no collab_chat_calls matched")
        return 1
    stranded_n = sum(1 for x in out if x.get("stranded"))
    print(f"calls={len(out)} stranded={stranded_n}")
    for item in out:
        flag = " STRANDED" if item.get("stranded") else ""
        print(
            f"- {item['call_id']} status={item['status']} "
            f"{item['initiator_agent']} → {item['target_agent']}{flag}"
        )
        print(
            f"  notify={item['notify_on_complete']} auto_resume={item['auto_resume']} "
            f"wake_msgs={item['wake_msgs_after_finish']}"
        )
        print(f"  events: {' → '.join(item['event_kinds']) or '(none)'}")
        if item.get("stranded"):
            print(
                "  hint: resume queued but wake row/turn missing — check "
                "[collab_chat_callback]/[task-notification] logs; "
                "after fix, re-send or retry from resume_failed"
            )
        if args.call and item.get("events"):
            for e in item["events"]:
                print(f"    [{e.get('at')}] {e.get('kind')} {e.get('detail_json')}")
    return 0 if stranded_n == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
