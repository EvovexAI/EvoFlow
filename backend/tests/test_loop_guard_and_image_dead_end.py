"""2026-12-08 两项修复的回归测试（改动前都会失败）。

1) 探索守卫：同一文件按 200 行跨度分页读取不算「重复探索」；旧分桶（50）会把
   offset=100/130 这类正当分页判成同一区段并在第 3 次起报「[重复探索]」。
2) 探索守卫：terminal 里真正写盘的动作（输出重定向 / tee / 脚本执行）算
   「落地修改」，不再累进「探索过久」；`python -c` 这类只读探针不算。
3) 读图链路：像素送不到时不再静默 return None，而是注入带 next-step 的通知，
   避免模型干等一个永远不来的 inject。
"""

from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from evoflow.agents.middlewares.loop_detection_middleware import (
    LoopDetectionMiddleware,
    _READ_OFFSET_BUCKET,
    _terminal_command_mutates_fs,
)


def _make_runtime(thread_id="t"):
    from unittest.mock import MagicMock

    runtime = MagicMock()
    runtime.context = {"thread_id": thread_id}
    return runtime


def _state(tool_calls):
    return {"messages": [AIMessage(content="", tool_calls=tool_calls)]}


def _read(path, offset=None):
    args = {"path": path}
    if offset is not None:
        args["offset"] = offset
    return {"name": "read_file", "id": f"c{offset}", "args": args}


def _bash(cmd, call_id="cb"):
    return {"name": "bash", "id": call_id, "args": {"command": cmd}}


class TestReadOffsetSpanIsNotThrash:
    def test_bucket_is_at_least_200_lines(self):
        assert _READ_OFFSET_BUCKET >= 200, "100~200 行步进的分页读取会被误判重复探索"

    def test_walking_big_file_does_not_trip(self):
        mw = LoopDetectionMiddleware()
        runtime = _make_runtime("walk-big-file")
        for offset in (0, 150, 300, 450, 600):
            res = mw._apply(_state([_read("/tmp/big.py", offset=offset)]), runtime)
            assert res is None
        assert "walk-big-file" not in dict(mw._explore_streak_warned), "不该被判探索过久"

    def test_micro_nudge_still_counts_as_same_section(self):
        mw = LoopDetectionMiddleware()
        runtime = _make_runtime("micro-nudge")
        for offset in (130, 132, 131):
            mw._apply(_state([_read("/tmp/same.py", offset=offset)]), runtime)
        assert "micro-nudge" in dict(mw._explore_warned), "近邻 offset 仍应触发重复探索告警"


class TestTerminalWriteIsAct:
    @pytest.mark.parametrize(
        "cmd",
        [
            "python scripts/daily_brief_pipeline.py --date 2026-12-09",
            "node build.js",
            "bash deploy.sh",
            "echo hi > out.txt",
            "cat a >> b",
            "sed -i 's/a/b/' config.yaml",
            "mkdir -p outputs/x",
            "cp a.png b.png",
            "git commit -m 'x'",
        ],
    )
    def test_write_like_commands_are_mutations(self, cmd):
        assert _terminal_command_mutates_fs({"command": cmd}) is True

    @pytest.mark.parametrize(
        "cmd",
        [
            "python -c \"print(1)\"",
            "python -m pytest tests/test_x.py -q",
            "git status",
            "git log --oneline -5",
            "rg foo backend",
            "ls -la",
        ],
    )
    def test_read_only_commands_are_not_mutations(self, cmd):
        assert _terminal_command_mutates_fs({"command": cmd}) is False

    def test_script_run_breaks_explore_streak(self):
        mw = LoopDetectionMiddleware()
        runtime = _make_runtime("script-streak")
        for i in range(7):
            mw._apply(_state([_read(f"/tmp/f{i}.txt")]), runtime)
        mw._apply(_state([_bash("python gen_poster.py")]), runtime)
        for i in range(7):
            assert mw._apply(_state([_read(f"/tmp/g{i}.txt")]), runtime) is None
        assert "script-streak" not in dict(mw._explore_streak_warned)


class TestViewImageNoSilentDeadEnd:
    def _state_with_image(self, tmp_path):
        img = tmp_path / "p.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n")
        ai = AIMessage(
            content="",
            tool_calls=[{"name": "read", "id": "c1", "args": {"path": str(img)}}],
        )
        return {"messages": [HumanMessage(content="看这张图"), ai], "viewed_images": {}}

    def test_missing_staging_emits_actionable_notice(self, tmp_path):
        from evoflow.agents.middlewares.view_image_middleware import ViewImageMiddleware

        mw = ViewImageMiddleware()
        state = self._state_with_image(tmp_path)
        update = mw._inject_image_message(state, runtime=None)
        assert update is not None and update.get("messages"), "不该静默返回"
        notice = update["messages"][0]
        text = notice.content if isinstance(notice.content, str) else str(notice.content)
        assert "pixels_delivered=false" in text
        assert "openai.vision" in text

    def test_notice_is_emitted_only_once_per_turn(self, tmp_path):
        from evoflow.agents.middlewares.view_image_middleware import ViewImageMiddleware

        mw = ViewImageMiddleware()
        state = self._state_with_image(tmp_path)
        first = mw._inject_image_message(state, runtime=None)
        assert first is not None
        state["messages"].append(first["messages"][0])
        assert mw._inject_image_message(state, runtime=None) is None, "同一轮不该重复刷通知"

    def test_no_vision_clears_staged_and_explains(self, tmp_path, monkeypatch):
        from evoflow.agents.middlewares import view_image_middleware as vim

        img = tmp_path / "q.png"
        img.write_bytes(b"\x89PNG\r\n\x1a\n")
        ai = AIMessage(content="", tool_calls=[{"name": "read", "id": "c9", "args": {"path": str(img)}}])
        state = {
            "messages": [HumanMessage(content="看图"), ai],
            "viewed_images": {str(img): {"path": str(img), "mime_type": "image/png"}},
        }
        monkeypatch.setattr(vim, "main_model_supports_vision", lambda _runtime: False)
        update = vim.ViewImageMiddleware()._inject_image_message(state, runtime=None)
        assert update["viewed_images"] == {}, "没有视觉能力时必须清空，避免 stale 暂存"
        assert update.get("messages"), "清空的同时要说明原因与下一步"
