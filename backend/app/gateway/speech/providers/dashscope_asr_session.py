"""DashScope / Token Plan ASR sessions.

- 按量 ``sk-`` Key → Paraformer realtime WebSocket（``dashscope.aliyuncs.com``）
- Token Plan ``sk-sp-`` Key → ``qwen-audio-3.0-asr-flash`` HTTP
  （``token-plan.cn-beijing.maas.aliyuncs.com`` 多模态口；套餐不支持 Paraformer WS）

Protocol refs:
  https://help.aliyun.com/zh/model-studio/websocket-for-paraformer-real-time-service
  https://help.aliyun.com/zh/model-studio/token-plan-speech-recognition
"""

from __future__ import annotations

import array
import asyncio
import base64
import io
import json
import logging
import math
import os
import uuid
import wave
from collections.abc import Awaitable, Callable
from typing import Any

logger = logging.getLogger("evoflow.speech.dashscope_asr_session")

TranscriptCallback = Callable[[str, bool, str | None], Awaitable[None]]
ErrorCallback = Callable[[str], Awaitable[None]]

_DEFAULT_WS_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
_DEFAULT_MODEL = "paraformer-realtime-v2"
_TOKEN_PLAN_ASR_URL = (
    "https://token-plan.cn-beijing.maas.aliyuncs.com/api/v1"
    "/services/aigc/multimodal-generation/generation"
)
_TOKEN_PLAN_ASR_MODEL = "qwen-audio-3.0-asr-flash"
# 16 kHz s16le mono：约 0.35s；太短的 flush 不送（噪声/点触）
_MIN_UTTERANCE_BYTES = 16000 * 2 * 35 // 100
# 丢掉 STT keepalive / 环境底噪，否则 Token Plan 缓冲被静音灌满、识别拖到回合之后
_MIN_PCM_RMS = 120.0
_FLUSH_WAIT_S = 45.0


def resolve_dashscope_asr_api_key() -> str:
    """API key from media.credentials or env (no enabledVendors gate)."""
    try:
        from evoflow.persistence.media_settings import get_media_credentials

        key = str(get_media_credentials().get("dashscopeApiKey") or "").strip()
        if key:
            return key
    except Exception:
        pass
    return (os.getenv("DASHSCOPE_API_KEY") or "").strip()


def dashscope_asr_available() -> bool:
    return bool(resolve_dashscope_asr_api_key())


def _is_token_plan_key(api_key: str) -> bool:
    return str(api_key or "").strip().lower().startswith("sk-sp-")


def _ws_url() -> str:
    return (os.getenv("DASHSCOPE_ASR_WS_URL") or _DEFAULT_WS_URL).strip() or _DEFAULT_WS_URL


def _model() -> str:
    return (os.getenv("DASHSCOPE_ASR_MODEL") or _DEFAULT_MODEL).strip() or _DEFAULT_MODEL


def _token_plan_asr_url() -> str:
    return (
        os.getenv("DASHSCOPE_TOKEN_PLAN_ASR_URL") or _TOKEN_PLAN_ASR_URL
    ).strip() or _TOKEN_PLAN_ASR_URL


def _token_plan_asr_model() -> str:
    return (
        os.getenv("DASHSCOPE_TOKEN_PLAN_ASR_MODEL") or _TOKEN_PLAN_ASR_MODEL
    ).strip() or _TOKEN_PLAN_ASR_MODEL


def _pcm16le_to_wav_bytes(pcm: bytes, *, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def _pcm16le_rms(pcm: bytes) -> float:
    if len(pcm) < 2:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    if not samples:
        return 0.0
    acc = 0.0
    for x in samples:
        v = float(x)
        acc += v * v
    return math.sqrt(acc / len(samples))


async def _recognize_token_plan_flash(api_key: str, pcm: bytes) -> str:
    """Utterance-level ASR for Token Plan sk-sp- keys."""
    import httpx

    wav = _pcm16le_to_wav_bytes(pcm)
    data_uri = "data:audio/wav;base64," + base64.b64encode(wav).decode("ascii")
    payload = {
        "model": _token_plan_asr_model(),
        "input": {
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "input_audio", "input_audio": {"data": data_uri}},
                    ],
                }
            ]
        },
        "parameters": {
            "format": "wav",
            "sample_rate": 16000,
            "language_hints": ["zh", "en"],
        },
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(_token_plan_asr_url(), headers=headers, json=payload)
    if resp.status_code in (401, 403):
        raise RuntimeError(
            f"Token Plan ASR HTTP {resp.status_code}: "
            "sk-sp- Key 鉴权失败。请确认是 Token Plan 套餐 Key（非 Coding Plan），"
            "且已开通语音识别额度。"
        )
    if resp.status_code >= 400:
        body = (resp.text or "")[:400]
        raise RuntimeError(f"Token Plan ASR HTTP {resp.status_code}: {body}")
    try:
        data = resp.json()
    except Exception as e:
        raise RuntimeError(f"Token Plan ASR 响应非 JSON: {e}") from e
    out = data.get("output") if isinstance(data, dict) else None
    if isinstance(out, dict):
        text = str(out.get("text") or "").strip()
        if text:
            return text
        sentence = out.get("sentence")
        if isinstance(sentence, dict):
            text = str(sentence.get("text") or "").strip()
            if text:
                return text
    err = ""
    if isinstance(data, dict):
        err = str(data.get("message") or data.get("code") or "")[:200]
    raise RuntimeError(f"Token Plan ASR 无识别文本{(': ' + err) if err else ''}")


class DashscopeAsrSession:
    """Streaming / utterance ASR compatible with ``AsrSession`` protocol."""

    def __init__(
        self,
        *,
        on_transcript: TranscriptCallback,
        on_error: ErrorCallback | None = None,
    ) -> None:
        self._on_transcript = on_transcript
        self._on_error = on_error
        self._queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._token_plan = False

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        await self._drain_finished_task()
        self._closed = False
        self._queue = asyncio.Queue()
        api_key = resolve_dashscope_asr_api_key()
        self._token_plan = _is_token_plan_key(api_key)
        name = "dashscope-tokenplan-asr" if self._token_plan else "dashscope-asr-session"
        self._task = asyncio.create_task(self._run(), name=name)

    async def send_pcm(self, pcm: bytes) -> None:
        if self._closed or not pcm:
            return
        # Token Plan 按句缓冲：丢掉 keepalive 静音，避免回合结束后才识别
        if self._token_plan and _pcm16le_rms(pcm) < _MIN_PCM_RMS:
            return
        await self._queue.put(("audio", pcm))

    async def flush(self) -> None:
        # Paraformer: soft VAD boundary (model sentence_end).
        # Token Plan: 触发句级 HTTP，并等到识别回调完成（否则 SpeechTimeout 空回合）。
        if self._closed:
            return
        if not self._token_plan:
            await self._queue.put(("flush", None))
            return
        loop = asyncio.get_running_loop()
        done: asyncio.Future[None] = loop.create_future()
        await self._queue.put(("flush", done))
        try:
            await asyncio.wait_for(done, timeout=_FLUSH_WAIT_S)
        except (TimeoutError, asyncio.TimeoutError):
            logger.warning("token-plan asr flush timed out after %.0fs", _FLUSH_WAIT_S)
            if not done.done():
                done.cancel()

    async def close(self) -> None:
        """Stop the session and always await/cancel the worker (no pending-task spam)."""
        self._closed = True
        task = self._task
        self._task = None
        if task is None:
            return
        if not task.done():
            try:
                self._queue.put_nowait(("stop", None))
            except Exception:
                pass
            try:
                await asyncio.wait_for(task, timeout=5.0)
            except (TimeoutError, asyncio.TimeoutError):
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            except asyncio.CancelledError:
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
            except Exception:
                logger.debug("dashscope asr session ended with error on close", exc_info=True)
        else:
            await self._retrieve_task_exception(task)

    async def _drain_finished_task(self) -> None:
        task = self._task
        self._task = None
        if task is None:
            return
        if not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            return
        await self._retrieve_task_exception(task)

    @staticmethod
    async def _retrieve_task_exception(task: asyncio.Task[None]) -> None:
        try:
            exc = task.exception()
            if exc is not None:
                logger.debug("dashscope asr session prior error: %s", exc)
        except (asyncio.CancelledError, asyncio.InvalidStateError):
            pass

    async def _run(self) -> None:
        api_key = resolve_dashscope_asr_api_key()
        if not api_key:
            if self._on_error:
                await self._on_error("DashScope API Key 未配置")
            return
        if _is_token_plan_key(api_key):
            await self._run_token_plan(api_key)
            return
        await self._run_paraformer(api_key)

    async def _run_token_plan(self, api_key: str) -> None:
        """sk-sp-：按句缓冲 PCM，flush 时走 qwen-audio-3.0-asr-flash（并完成 Future）。"""
        try:
            from app.gateway.speech.voice_file_log import voice_log

            voice_log(
                "语音转文字",
                f"Token Plan flash ASR 已启用 model={_token_plan_asr_model()} "
                f"（sk-sp- → HTTP，落静音 await flush）",
            )
        except Exception:
            logger.info(
                "DashScope ASR: sk-sp- Key → Token Plan flash ASR (%s)",
                _token_plan_asr_model(),
            )
        buf = bytearray()

        async def _do_recognize(done: asyncio.Future[None] | None) -> None:
            nonlocal buf
            pcm = bytes(buf)
            buf.clear()
            try:
                if len(pcm) < _MIN_UTTERANCE_BYTES:
                    return
                try:
                    text = await _recognize_token_plan_flash(api_key, pcm)
                except Exception as e:
                    logger.warning("token-plan asr failed: %s", e)
                    if self._on_error:
                        await self._on_error(str(e))
                    return
                if text:
                    await self._on_transcript(text, True, "sentence-end")
            finally:
                if done is not None and not done.done():
                    done.set_result(None)

        try:
            while not self._closed:
                kind, payload = await self._queue.get()
                if kind == "audio" and payload:
                    buf.extend(payload)
                    if len(buf) > 16000 * 2 * 60:
                        buf = buf[-(16000 * 2 * 30) :]
                elif kind == "flush":
                    done = payload if isinstance(payload, asyncio.Future) else None
                    await _do_recognize(done)
                elif kind == "stop":
                    # 退出前冲掉尾巴，避免关麦后才出字
                    if buf:
                        await _do_recognize(None)
                    break
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("token-plan asr session failed: %s", e)
            if self._on_error:
                await self._on_error(str(e))

    async def _run_paraformer(self, api_key: str) -> None:
        try:
            import websockets
        except ImportError as e:
            if self._on_error:
                await self._on_error("websockets package missing")
            raise RuntimeError("websockets required") from e

        task_id = str(uuid.uuid4())
        headers = {
            "Authorization": f"Bearer {api_key}",
            "user-agent": "evoflow-xiaomi-voice/1.0",
        }
        run_task = {
            "header": {
                "action": "run-task",
                "task_id": task_id,
                "streaming": "duplex",
            },
            "payload": {
                "task_group": "audio",
                "task": "asr",
                "function": "recognition",
                "model": _model(),
                "parameters": {
                    "format": "pcm",
                    "sample_rate": 16000,
                    "semantic_punctuation_enabled": False,
                    "max_sentence_silence": 800,
                    "punctuation_prediction_enabled": True,
                    "heartbeat": True,
                    "language_hints": ["zh", "en"],
                },
                "input": {},
            },
        }
        finish_task = {
            "header": {
                "action": "finish-task",
                "task_id": task_id,
                "streaming": "duplex",
            },
            "payload": {"input": {}},
        }

        try:
            async with websockets.connect(
                _ws_url(),
                additional_headers=headers,
                open_timeout=20.0,
                max_size=8 * 1024 * 1024,
            ) as upstream:
                await upstream.send(json.dumps(run_task, ensure_ascii=False))
                started = asyncio.Event()
                stop = asyncio.Event()
                finished = False

                async def reader() -> None:
                    nonlocal finished
                    try:
                        async for raw in upstream:
                            if stop.is_set():
                                return
                            if isinstance(raw, bytes):
                                continue
                            try:
                                msg = json.loads(raw)
                            except Exception:
                                continue
                            header = msg.get("header") if isinstance(msg, dict) else None
                            if not isinstance(header, dict):
                                continue
                            event = str(header.get("event") or "")
                            if event == "task-started":
                                started.set()
                                continue
                            if event == "task-failed":
                                err = (
                                    header.get("error_message")
                                    or header.get("error_code")
                                    or "DashScope ASR task-failed"
                                )
                                if self._on_error:
                                    await self._on_error(str(err))
                                stop.set()
                                return
                            if event == "task-finished":
                                finished = True
                                stop.set()
                                return
                            if event != "result-generated":
                                continue
                            payload = msg.get("payload") if isinstance(msg, dict) else None
                            if not isinstance(payload, dict):
                                continue
                            output = (
                                payload.get("output")
                                if isinstance(payload.get("output"), dict)
                                else {}
                            )
                            sentence = (
                                output.get("sentence")
                                if isinstance(output.get("sentence"), dict)
                                else {}
                            )
                            if sentence.get("heartbeat"):
                                continue
                            text = str(sentence.get("text") or "").strip()
                            if not text:
                                continue
                            is_final = bool(sentence.get("sentence_end"))
                            await self._on_transcript(
                                text,
                                is_final,
                                "sentence-end" if is_final else "partial",
                            )
                    except asyncio.CancelledError:
                        raise
                    except Exception as e:
                        logger.warning("dashscope asr reader failed: %s", e)
                        if self._on_error:
                            await self._on_error(str(e))
                        stop.set()

                reader_task = asyncio.create_task(reader())
                try:
                    try:
                        await asyncio.wait_for(started.wait(), timeout=15.0)
                    except (TimeoutError, asyncio.TimeoutError):
                        if self._on_error:
                            await self._on_error("DashScope ASR task-started 超时")
                        stop.set()
                        return

                    while not stop.is_set() and not self._closed:
                        kind, payload = await self._queue.get()
                        if kind == "audio" and payload:
                            await upstream.send(payload)
                        elif kind == "flush":
                            continue
                        elif kind == "stop":
                            if not finished:
                                try:
                                    await upstream.send(
                                        json.dumps(finish_task, ensure_ascii=False)
                                    )
                                except Exception:
                                    pass
                            break
                finally:
                    stop.set()
                    reader_task.cancel()
                    try:
                        await reader_task
                    except (asyncio.CancelledError, Exception):
                        pass
        except Exception as e:
            logger.warning("dashscope asr session failed: %s", e)
            if self._on_error:
                await self._on_error(str(e))
