"""关思考时：厂商仍把答复塞进 reasoning_content → 升成 content（语音防 0 字）。"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
for p in (str(_BACKEND_ROOT), str(_BACKEND_ROOT / "packages" / "harness")):
    if p not in sys.path:
        sys.path.insert(0, p)

from langchain_core.messages import AIMessageChunk  # noqa: E402
from langchain_core.outputs import ChatGenerationChunk  # noqa: E402

from evoflow.models.patched_openai import PatchedChatOpenAI  # noqa: E402


def _model(*, thinking_on: bool = False) -> PatchedChatOpenAI:
    m = PatchedChatOpenAI.__new__(PatchedChatOpenAI)
    m._evoflow_thinking_enabled = thinking_on
    m._evoflow_thinking_type = "enabled" if thinking_on else "disabled"
    return m


def _run(model: PatchedChatOpenAI, *, content: str, reasoning: str) -> ChatGenerationChunk:
    base = ChatGenerationChunk(message=AIMessageChunk(content=content))
    parent = PatchedChatOpenAI.__mro__[1]
    chunk = {"choices": [{"delta": {"content": content, "reasoning_content": reasoning}}]}
    with patch.object(parent, "_convert_chunk_to_generation_chunk", return_value=base):
        out = PatchedChatOpenAI._convert_chunk_to_generation_chunk(
            model, chunk, AIMessageChunk, None
        )
    assert out is not None
    return out


def test_thinking_off_promotes_reasoning_when_content_empty():
    out = _run(_model(thinking_on=False), content="", reasoning="你好呀，我是小V。")
    assert out.message.content == "你好呀，我是小V。"
    assert not (out.message.additional_kwargs or {}).get("reasoning_content")


def test_thinking_off_drops_reasoning_when_content_present():
    out = _run(_model(thinking_on=False), content="正文答复", reasoning="不该上屏的思考")
    assert out.message.content == "正文答复"
    assert not (out.message.additional_kwargs or {}).get("reasoning_content")


def test_thinking_on_keeps_reasoning_channel():
    out = _run(_model(thinking_on=True), content="", reasoning="思考中…")
    assert out.message.content == ""
    assert (out.message.additional_kwargs or {}).get("reasoning_content") == "思考中…"
