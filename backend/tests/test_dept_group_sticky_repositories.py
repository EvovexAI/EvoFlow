"""部门群 sticky 代际指针与超阈 rollover。"""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path


class DeptGroupStickyRepoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls._db = str(Path(cls._tmp.name) / "sticky.db")
        cls._prev = os.environ.get("EVOFLOW_DB_PATH")
        os.environ["EVOFLOW_DB_PATH"] = cls._db

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            from evoflow.persistence.db import reset_db_for_tests

            reset_db_for_tests()
        except Exception:
            pass
        if cls._prev is None:
            os.environ.pop("EVOFLOW_DB_PATH", None)
        else:
            os.environ["EVOFLOW_DB_PATH"] = cls._prev
        cls._tmp.cleanup()

    def setUp(self) -> None:
        from evoflow.persistence.db import get_db, reset_db_for_tests

        reset_db_for_tests()
        get_db().execute("DELETE FROM evoflow_dept_group_sticky_pointer")
        get_db().commit()

    def test_parse_keys_gen0_and_rn(self) -> None:
        from evoflow.persistence import dept_group_sticky_repositories as sticky

        g0 = sticky.parse_dept_sticky_session_key("proactive:director:chat:dept-aigc")
        assert g0 is not None
        assert g0["agent_code"] == "director"
        assert g0["dept_id"] == "aigc"
        assert g0["generation"] == 0
        assert g0["logical_key"] == "proactive:director:chat:dept-aigc"

        g2 = sticky.parse_dept_sticky_session_key("proactive:director:chat:dept-aigc:r2")
        assert g2 is not None
        assert g2["generation"] == 2
        assert g2["logical_key"] == "proactive:director:chat:dept-aigc"
        assert (
            sticky.parse_dept_id_from_sticky_session_key("proactive:x:chat:dept-abc:r3")
            == "abc"
        )

    def test_key_builders(self) -> None:
        from evoflow.persistence import dept_group_sticky_repositories as sticky

        assert sticky.logical_sticky_session_key("aigc", "director") == (
            "proactive:director:chat:dept-aigc"
        )
        assert sticky.sticky_session_key_for_generation("aigc", "director", 0) == (
            "proactive:director:chat:dept-aigc"
        )
        assert sticky.sticky_session_key_for_generation("aigc", "director", 1) == (
            "proactive:director:chat:dept-aigc:r1"
        )

    def test_pointer_roundtrip(self) -> None:
        from evoflow.persistence import dept_group_sticky_repositories as sticky

        sk = sticky.logical_sticky_session_key("d1", "writer")
        sticky.set_pointer(
            dept_id="d1", agent_code="writer", active_session_key=sk, generation=0
        )
        ptr = sticky.get_pointer("d1", "writer")
        assert ptr is not None
        assert ptr["active_session_key"] == sk
        assert ptr["generation"] == 0
        assert sticky.resolve_active_sticky_session_key("d1", "writer") == sk

    def test_ensure_without_rollover_bootstraps_pointer(self) -> None:
        from evoflow.persistence import dept_group_sticky_repositories as sticky

        out = sticky.ensure_active_sticky(
            dept_id="d1", agent_code="coder", maybe_rollover=False
        )
        assert out["session_key"] == "proactive:coder:chat:dept-d1"
        assert out["generation"] == 0
        assert out["rolled_over"] is False
        ptr = sticky.get_pointer("d1", "coder")
        assert ptr is not None
        assert ptr["active_session_key"] == out["session_key"]

    def test_rollover_when_over_threshold(self) -> None:
        from evoflow.persistence import dept_group_sticky_repositories as sticky
        from evoflow.persistence.db import get_db

        did, code = "d9", "storyboard"
        base = sticky.logical_sticky_session_key(did, code)
        sticky.set_pointer(
            dept_id=did, agent_code=code, active_session_key=base, generation=0
        )
        conn = get_db()
        conn.execute(
            """
            INSERT OR REPLACE INTO evoflow_chat_sessions
                (session_key, title, created_at, updated_at, message_count,
                 is_deleted, context_json)
            VALUES (?, ?, 't', 't', ?, 0, ?)
            """,
            (
                base,
                "AIGC · 分镜",
                150,
                '{"dept_group_id":"d9","dept_group_im":true,'
                '"proactive_agent_code":"storyboard",'
                '"dept_group_timeline_session":"dept:d9:chat"}',
            ),
        )
        conn.commit()

        orig_busy = sticky._session_run_busy
        orig_seed = sticky._seed_summary_for_rollover
        sticky._session_run_busy = lambda _sk: False  # type: ignore[assignment]
        sticky._seed_summary_for_rollover = (  # type: ignore[assignment]
            lambda *_a, **_k: True
        )
        try:
            out = sticky.maybe_rollover_sticky(
                dept_id=did, agent_code=code, threshold=120
            )
        finally:
            sticky._session_run_busy = orig_busy  # type: ignore[assignment]
            sticky._seed_summary_for_rollover = orig_seed  # type: ignore[assignment]

        assert out["rolled_over"] is True
        assert out["generation"] == 1
        assert out["session_key"] == f"{base}:r1"
        assert sticky.resolve_active_sticky_session_key(did, code) == f"{base}:r1"

    def test_no_rollover_while_busy(self) -> None:
        from evoflow.persistence import dept_group_sticky_repositories as sticky
        from evoflow.persistence.db import get_db

        did, code = "d8", "director"
        base = sticky.logical_sticky_session_key(did, code)
        sticky.set_pointer(
            dept_id=did, agent_code=code, active_session_key=base, generation=0
        )
        conn = get_db()
        conn.execute(
            """
            INSERT OR REPLACE INTO evoflow_chat_sessions
                (session_key, title, created_at, updated_at, message_count, is_deleted)
            VALUES (?, 't', 't', 't', 200, 0)
            """,
            (base,),
        )
        conn.commit()
        orig_busy = sticky._session_run_busy
        sticky._session_run_busy = lambda _sk: True  # type: ignore[assignment]
        try:
            out = sticky.maybe_rollover_sticky(
                dept_id=did, agent_code=code, threshold=10
            )
        finally:
            sticky._session_run_busy = orig_busy  # type: ignore[assignment]
        assert out["rolled_over"] is False
        assert out["session_key"] == base

    def test_parse_dept_id_outbound_accepts_rn(self) -> None:
        from evoflow.proactive import dept_group_outbound as out

        assert (
            out.parse_dept_id_from_session_key(
                "proactive:director:chat:dept-aigc:r2"
            )
            == "aigc"
        )


if __name__ == "__main__":
    unittest.main()
