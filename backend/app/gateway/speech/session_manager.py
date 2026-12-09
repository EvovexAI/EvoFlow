"""Speech session — PipelineWorker host for Xiaomi Frame voice runtime.

Protocol (C→S / S→C):
  C→S {"type":"start","speaker":"...","asr_provider":"volcengine","tts_provider":"volcengine","silence_ms":900}
  C→S binary PCM16LE @16kHz mono
  C→S {"type":"flush"} | {"type":"barge_in"} | {"type":"stop"}
  C→S {"type":"speak","seq":1,"text":"..."}          # legacy / imperative TTS
  C→S {"type":"assistant_begin","trace_id":"vt-…"}    # 开闸 + 本轮 TRACE
  C→S {"type":"assistant_delta","text":"..."}         # LLM tokens → SentenceAgg
  C→S {"type":"assistant_end"}
  S→C {"type":"ready","sid":"vs-…"}
  S→C {"type":"trace","trace_id":"vt-…","sid":"vs-…"}
  S→C {"type":"partial"|"final","text":"..."}
  S→C {"type":"turn_end","text":"..."}
  S→C {"type":"asr_empty","turn":n}          # 判停但无文本 → FE「没听清」反馈
  S→C {"type":"tts_start","seq":n,"text":"...","trace_id":"…"} → binary → tts_end
  S→C {"type":"interrupted"} | {"type":"error","message":"..."}
  S→C {"type":"metrics","user_to_bot_ms":...}
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from app.gateway.speech.runtime.frames import (
    AudioRawFrame,
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    ErrorFrame,
    Frame,
    InterruptionFrame,
    StartFrame,
    TranscriptionFrame,
    TTSAudioRawFrame,
    UserBotLatencyFrame,
    UserTurnCompleteFrame,
    UserTurnEmptyFrame,
)
from app.gateway.speech.runtime.worker import PipelineWorker
from app.gateway.speech.runtime.xiaomi_pipeline import build_xiaomi_voice_pipeline
from app.gateway.speech.voice_file_log import (
    new_voice_trace,
    set_voice_trace,
    voice_log,
    voice_log_path_today,
    voice_log_paths_today,
    voice_playback_event,
)

logger = logging.getLogger("evoflow.speech.session")


class SpeechSession:
    """WebSocket host that drives a Xiaomi Frame pipeline."""

    def __init__(self, ws: WebSocket) -> None:
        self._ws = ws
        self._worker: PipelineWorker | None = None
        self._bridge = None
        self._asr = None
        self._vad = None
        self._closing = False
        self._tts_open_seqs: set[int] = set()
        # seq → accumulated mp3 bytes（台账异步落盘）
        self._tts_audio_buf: dict[int, bytearray] = {}
        self._default_speaker: str | None = None
        self._asr_provider = "volcengine"
        self._tts_provider = "volcengine"
        # 判停静默窗口（ms）；可由 start 载荷覆盖（前端 localStorage）。
        # 1100：连续说时短停顿少切成「你还能」半句；仍可被 FE 覆盖。
        self._silence_ms = 1100.0
        # 用量入账：PCM 累计字节（ASR 秒数按 turn 结算）+ TTS 按句字数
        self._pcm_bytes_total = 0
        self._pcm_bytes_billed = 0
        self._asr_turn_seq = 0
        self._last_barge_at = 0.0
        self._last_barge_reason = ""
        self._barge_suppressed = 0
        # vs-… 整段 Frame 连接；vt-… 一轮提问→播报（前后端共用）
        self._sid = new_voice_trace("vs")
        self._trace_id = self._sid

    def _bind_trace(self, trace_id: str | None = None) -> str:
        tid = str(trace_id or self._trace_id or "").strip()
        if tid:
            self._trace_id = tid
            set_voice_trace(tid)
        elif self._trace_id:
            set_voice_trace(self._trace_id)
        return self._trace_id or ""

    def _adopt_trace_from(self, data: dict[str, Any] | None) -> str:
        raw = ""
        if isinstance(data, dict):
            raw = str(data.get("trace_id") or data.get("trace") or "").strip()
        if raw:
            return self._bind_trace(raw)
        return self._bind_trace()

    async def _emit_user_to_bot_metric_once(self, ms: float | None = None) -> None:
        """用户落静音 → 机器人开口。优先用 Pipecat Observer 给出的 ms。"""
        if not self._worker:
            return
        m = self._worker.metrics
        if m.get("user_to_bot_emitted"):
            return
        if ms is None:
            u_stop = m.get("user_stopped_at")
            bot_at = m.get("bot_first_audio_at")
            if not u_stop or not bot_at:
                return
            ms = (bot_at - u_stop) * 1000
        m["user_to_bot_emitted"] = True
        voice_log("延迟", f"用户落静音→机器人开口约 {ms:.0f} ms")
        try:
            await self._ws.send_json(
                {
                    "type": "metrics",
                    "user_to_bot_ms": round(float(ms), 1),
                    "anchor": "vad_silence→bot_started",
                }
            )
        except Exception:
            pass

    async def run(self) -> None:
        await self._ws.accept()
        # Soft gate: allow whisper-only setups; warn if nothing for TTS later.
        # 注意：日志失败绝不能 return——旧逻辑 except:return 会在 ready 后立刻掐 WS（FE 见 1006）。
        try:
            self._bind_trace(self._sid)
            await self._ws.send_json(
                {"type": "ready", "runtime": "frame", "sid": self._sid, "trace_id": self._trace_id}
            )
        except Exception as e:
            logger.exception("speech session ready send failed: %s", e)
            return
        try:
            paths = voice_log_paths_today()
            voice_log(
                "会话",
                f"语音会话已就绪（Frame 运行时）SID={self._sid}，播报日志目录：{paths.get('dir')} "
                f"后端={voice_log_path_today('后端')} 前端={voice_log_path_today('前端')}",
            )
        except Exception as e:
            logger.warning("speech session voice_log failed (session continues): %s", e)

        try:
            while True:
                msg = await self._ws.receive()
                if msg.get("type") == "websocket.disconnect":
                    voice_log("会话", f"客户端断开 SID={self._sid}")
                    break
                if msg.get("bytes") is not None:
                    await self._on_pcm(bytes(msg["bytes"]))
                    continue
                text = msg.get("text")
                if not text:
                    continue
                try:
                    data: dict[str, Any] = json.loads(text)
                except Exception:
                    continue
                op = str(data.get("type") or "")
                if op == "start":
                    self._adopt_trace_from(data)
                    try:
                        await self._on_start(data)
                    except Exception as e:
                        logger.exception("speech session start failed: %s", e)
                        voice_log("错误", f"start/建管线失败：{e}")
                        try:
                            await self._ws.send_json(
                                {
                                    "type": "error",
                                    "message": f"语音管线启动失败：{e}",
                                    "op": "start",
                                }
                            )
                        except Exception:
                            pass
                        # 不结束整段 session：等前端重发 start / 用户停会话
                elif op == "speak":
                    self._adopt_trace_from(data)
                    await self._on_speak(data)
                elif op == "assistant_begin":
                    await self._on_assistant_begin(data)
                elif op == "assistant_delta":
                    self._bind_trace()
                    await self._on_assistant_delta(data)
                elif op == "assistant_end":
                    self._bind_trace()
                    await self._on_assistant_end()
                elif op == "flush":
                    self._bind_trace()
                    if self._asr:
                        await self._asr.flush_asr()
                elif op == "cancel":
                    # legacy single-seq cancel — treat as soft barge for that path
                    pass
                elif op == "barge_in":
                    self._adopt_trace_from(data)
                    reason = str(data.get("reason") or "client_barge_in").strip() or "client_barge_in"
                    await self._on_barge_in(reason)
                elif op == "client_phase":
                    # FE VoicePhase：listening|thinking|speaking|idle → 抑制思考期 VAD barge
                    phase = str(data.get("phase") or "").strip().lower()
                    if self._bridge and hasattr(self._bridge, "set_client_phase"):
                        self._bridge.set_client_phase(phase)
                elif op == "playback":
                    # FE 本地播报状态：playing | played（台账旁路，不挡主路径）
                    self._adopt_trace_from(data)
                    await self._on_playback_ack(data)
                elif op == "client_listening":
                    # FE 本地播完（队列空）→ 释放 STT unmute hold，下一轮才能识别
                    # 相位门控：listening/idle 正常放麦；thinking 仅允许 exit_listen；
                    # speaking 允许 exit_listen —— 软暂停探测（本地已 pause、喇叭无声，
                    # 无回声风险）靠它放麦听抢话/退出口令，否则语音打断永远确认不了。
                    phase = ""
                    if self._bridge and hasattr(self._bridge, "client_phase"):
                        phase = str(getattr(self._bridge, "client_phase", "") or "")
                    purpose = str(data.get("purpose") or "").strip().lower()
                    force = bool(data.get("force"))
                    exit_listen = purpose == "exit_listen" or (
                        force and purpose in ("", "exit_listen")
                    )
                    if phase == "speaking" and not exit_listen:
                        voice_log(
                            "决策",
                            f"忽略 client_listening（phase=speaking，播报中不放麦）purpose={purpose or '-'}",
                        )
                    elif phase == "thinking" and not exit_listen:
                        voice_log(
                            "决策",
                            "忽略 client_listening（phase=thinking，仅 exit_listen 可放麦）",
                        )
                    elif self._bridge and hasattr(self._bridge, "release_stt_unmute_hold"):
                        reason = "exit_listen" if exit_listen else "client_listening"
                        await self._bridge.release_stt_unmute_hold(reason=reason)
                elif op == "stop":
                    break
        except WebSocketDisconnect:
            voice_log("会话", f"WebSocketDisconnect SID={self._sid}")
        except Exception as e:  # noqa: BLE001
            logger.exception("speech session loop error: %s", e)
            voice_log("错误", f"session 循环异常：{e}")
            try:
                await self._ws.send_json({"type": "error", "message": f"session error: {e}"})
            except Exception:
                pass
        finally:
            voice_log("会话", f"语音会话关闭 SID={self._sid}")
            await self._close()

    async def _ensure_pipeline(self) -> None:
        if self._worker:
            return

        async def on_user_turn(text: str) -> None:
            # Client still owns Xiaomi agent; we only signal turn_end.
            # 用户说完即开新 TRACE（若前端稍后 assistant_begin 带自己的 id 会覆盖对齐）
            # 必须先发 turn_end 再记账：同步 SQLite 入账若被双 gateway 锁住，
            # 会把「聆听中→处理中」拖成几十秒（前端一直显示聆听中）。
            tid = new_voice_trace("vt")
            self._bind_trace(tid)
            voice_log("对话", f"用户输入 → turn_end：「{text}」 TRACE={tid}")
            try:
                await self._ws.send_json(
                    {"type": "turn_end", "text": text, "trace_id": tid, "sid": self._sid}
                )
            except Exception:
                pass
            try:
                await asyncio.to_thread(self._record_asr_usage)
            except Exception:
                try:
                    self._record_asr_usage()
                except Exception:
                    pass

        pipe, bridge, asr, vad = build_xiaomi_voice_pipeline(
            asr_provider=self._asr_provider,
            tts_provider=self._tts_provider,
            speaker=self._default_speaker,
            on_user_turn=on_user_turn,
            silence_ms=self._silence_ms,
        )
        self._bridge = bridge
        self._asr = asr  # PipecatVoiceBridge (flush_asr)
        self._vad = vad  # None — Silero lives inside Pipecat
        self._worker = PipelineWorker(
            pipe,
            on_output=self._on_pipeline_output,
            idle_timeout_s=600.0,
        )
        await self._worker.start(
            StartFrame(
                asr_provider=self._asr_provider,
                tts_provider=self._tts_provider,
                speaker=self._default_speaker,
            )
        )
        voice_log(
            "管线",
            f"已启动小V语音管线 ASR={self._asr_provider} TTS={self._tts_provider}"
            + (f" 音色={self._default_speaker}" if self._default_speaker else ""),
        )

    async def _on_start(self, data: dict[str, Any]) -> None:
        from app.gateway.speech.volcengine_speech import DEFAULT_TTS_SPEAKER

        speaker = str(data.get("speaker") or "").strip()
        # 钉死音色：空则产品默认，保证同 session 多句同一 speaker
        self._default_speaker = speaker or DEFAULT_TTS_SPEAKER
        self._asr_provider = str(data.get("asr_provider") or self._asr_provider).strip() or "volcengine"
        self._tts_provider = str(data.get("tts_provider") or self._tts_provider).strip() or "volcengine"
        # 【self-evolution-bot · 2026-12-08 · 模型:Xing4.1-Preview】
        # 前端通道可能仍停在默认 volcengine（localStorage 未同步/入口没走到自动切换），
        # 后端安全网：请求的 provider 不可用时回退到任一已配置 provider，
        # 与前端 preferDashscopeWhenVolcMissing 同语义——避免「配了阿里云却打火山 401」。
        try:
            from app.gateway.speech.asr_registry import list_asr_providers

            _asr_rows = list_asr_providers()
            if not any(r.get("id") == self._asr_provider and r.get("configured") for r in _asr_rows):
                _fb = next((r["id"] for r in _asr_rows if r.get("configured")), None)
                if _fb:
                    voice_log("管线", f"ASR 通道 {self._asr_provider} 不可用 → 回退 {_fb}")
                    self._asr_provider = _fb
        except Exception:
            pass
        try:
            from app.gateway.speech.tts_registry import list_available_providers

            _tts_rows = list_available_providers()
            if not any(r.get("id") == self._tts_provider and r.get("configured") for r in _tts_rows):
                _fb = next((r["id"] for r in _tts_rows if r.get("configured")), None)
                if _fb:
                    voice_log("管线", f"TTS 通道 {self._tts_provider} 不可用 → 回退 {_fb}")
                    self._tts_provider = _fb
                    # 换厂商时清掉旧厂商音色，避免把火山 uranus 送给阿里云（或反过来）
                    self._default_speaker = ""
        except Exception:
            pass
        # 火山系运行时判据：Key 存在 ≠ 供应商已启用（validate 只查 Key）。
        # volcengine-tts 开关关闭时 runtime 必 401/45000010，不能当「可用」。
        try:
            from app.gateway.speech.volcengine_speech import speech_configured

            _volc_on = speech_configured()
            if not _volc_on and self._tts_provider in {"volcengine", "doubao"}:
                _fb = next(
                    (r["id"] for r in _tts_rows if r.get("id") not in {"volcengine", "doubao"} and r.get("configured")),
                    None,
                )
                if _fb:
                    voice_log("管线", f"火山 TTS 供应商未启用 → 回退 {_fb}")
                    self._tts_provider = _fb
                    self._default_speaker = ""
        except Exception:
            pass
        try:
            silence_ms = float(data.get("silence_ms") or self._silence_ms)
        except (TypeError, ValueError):
            silence_ms = self._silence_ms
        # 过短易把犹豫当句完；过长拖响应。500–2000ms 夹紧。
        self._silence_ms = min(2000.0, max(500.0, silence_ms))
        try:
            from app.gateway.speech.tts_registry import validate_tts_config

            tts_ok = validate_tts_config(self._tts_provider)
        except Exception:
            tts_ok = {"ok": self._tts_provider not in {"volcengine", "doubao"} or speech_configured()}
        if not tts_ok.get("ok"):
            try:
                await self._ws.send_json(
                    {
                        "type": "error",
                        "message": tts_ok.get("guide")
                        or "speech not configured — enable TTS in Settings → Models → 语音",
                        "needsConfig": True,
                    }
                )
            except Exception:
                pass
        try:
            from app.gateway.speech.asr_registry import validate_asr_config

            asr_ok = validate_asr_config(self._asr_provider)
            if not asr_ok.get("ok"):
                await self._ws.send_json(
                    {
                        "type": "error",
                        "message": asr_ok.get("guide")
                        or "ASR not configured — pick a ready channel in Settings → Models → 语音",
                        "needsConfig": True,
                    }
                )
        except Exception:
            pass
        # Rebuild pipeline if already running with new providers
        if self._worker:
            await self._worker.stop()
            self._worker = None
        await self._ensure_pipeline()

    async def _on_pcm(self, pcm: bytes) -> None:
        self._pcm_bytes_total += len(pcm or b"")
        await self._ensure_pipeline()
        if self._worker:
            await self._worker.push(AudioRawFrame(audio=pcm, sample_rate=16000))

    async def _on_speak(self, data: dict[str, Any]) -> None:
        """Legacy imperative TTS — inject TTSSpeakFrame into the live pipeline."""
        await self._ensure_pipeline()
        text = str(data.get("text") or "").strip()
        seq = int(data.get("seq") or 0)
        if not text or not self._bridge:
            return
        speaker = str(data.get("speaker") or "").strip() or self._default_speaker
        if speaker and self._worker:
            # Update speaker on TTS station if present
            for p in self._worker.pipeline.processors:
                if hasattr(p, "_speaker"):
                    p._speaker = speaker
        await self._bridge.inject_speak(text, seq=seq or None)

    async def _on_assistant_begin(self, data: dict[str, Any] | None = None) -> None:
        await self._ensure_pipeline()
        raw = ""
        if isinstance(data, dict):
            raw = str(data.get("trace_id") or data.get("trace") or "").strip()
        tid = self._bind_trace(raw or new_voice_trace("vt"))
        if self._bridge:
            await self._bridge.begin_assistant_turn()
            voice_playback_event(
                "流式正文",
                "",
                extra=f"新一轮助手正文开闸 turn={self._bridge.turn}",
            )
            try:
                await self._ws.send_json(
                    {"type": "trace", "trace_id": tid, "sid": self._sid, "turn": self._bridge.turn}
                )
            except Exception:
                pass

    async def _on_assistant_delta(self, data: dict[str, Any]) -> None:
        await self._ensure_pipeline()
        text = str(data.get("text") or "")
        if self._bridge and text:
            voice_playback_event("流式正文", text, extra="模型流式片段")
            await self._bridge.inject_assistant_text(text)

    async def _on_assistant_end(self) -> None:
        await self._ensure_pipeline()
        if self._bridge:
            voice_playback_event("流式正文", "", extra="本轮正文流结束，冲刷残句去合成")
            await self._bridge.inject_assistant_end()

    async def _on_playback_ack(self, data: dict[str, Any]) -> None:
        """FE local play lifecycle → utterance ledger."""
        try:
            from app.gateway.speech.playback_ledger import note_played, note_playing

            phase = str(data.get("phase") or data.get("status") or "").strip().lower()
            seq = int(data.get("seq") or 0)
            if not seq:
                return
            tid = self._trace_id or ""
            if phase == "playing":
                note_playing(trace_id=tid, seq=seq, source="frame")
            elif phase in ("played", "ended", "done"):
                note_played(
                    trace_id=tid,
                    seq=seq,
                    duration_ms=int(data.get("duration_ms") or 0),
                    source="frame",
                )
        except Exception:
            logger.debug("playback ack ledger failed", exc_info=True)

    def _record_asr_usage(self) -> None:
        """turn 完成 → 本段 PCM 秒数入账（16k mono PCM16 = 32000 B/s）。"""
        try:
            delta = self._pcm_bytes_total - self._pcm_bytes_billed
            self._pcm_bytes_billed = self._pcm_bytes_total
            seconds = delta / 32000.0
            if seconds < 0.5:
                return
            self._asr_turn_seq += 1
            from evoflow.persistence.usage_ledger import record_voice_usage

            record_voice_usage(
                event_id=f"voice:asr:{self._sid}:{self._asr_turn_seq}",
                kind="asr",
                provider=self._asr_provider,
                quantity=round(seconds, 2),
                trace_id=self._trace_id or "",
                meta={"sid": self._sid},
            )
        except Exception:
            logger.debug("asr usage record failed", exc_info=True)

    def _record_tts_usage(self, seq: int, text: str, bytes_n: int) -> None:
        """一句音频下发完毕 → 合成字数入账（cancelled 不计）。"""
        try:
            chars = len((text or "").replace(" ", ""))
            if chars <= 0:
                return
            from evoflow.persistence.usage_ledger import record_voice_usage

            record_voice_usage(
                event_id=f"voice:tts:{self._trace_id or self._sid}:{int(seq)}",
                kind="tts",
                provider=self._tts_provider,
                quantity=chars,
                trace_id=self._trace_id or "",
                meta={"sid": self._sid, "bytes": int(bytes_n), "speaker": self._default_speaker or ""},
            )
        except Exception:
            logger.debug("tts usage record failed", exc_info=True)

    def _ledger_note_ready(self, seq: int, text: str) -> None:
        try:
            from app.gateway.speech.playback_ledger import note_ready

            note_ready(
                trace_id=self._trace_id or "",
                seq=int(seq),
                text=text or "",
                sid=self._sid,
                source="frame",
                speaker=str(self._default_speaker or ""),
                provider=str(self._tts_provider or "volcengine"),
            )
        except Exception:
            logger.debug("ledger note_ready failed", exc_info=True)

    def _ledger_note_wire_end(self, seq: int, text: str, *, cancelled: bool = False) -> None:
        buf = self._tts_audio_buf.pop(int(seq), None)
        raw = bytes(buf) if buf else b""
        if not cancelled:
            self._record_tts_usage(int(seq), text, len(raw))
        try:
            from app.gateway.speech.playback_ledger import make_utterance_id, note_wire_end

            uid = note_wire_end(
                trace_id=self._trace_id or "",
                seq=int(seq),
                text=text or "",
                bytes_n=len(raw),
                cancelled=cancelled,
                source="frame",
            )
            if raw and not cancelled:
                from app.gateway.speech.playback_clips import save_clip_async

                save_clip_async(uid or make_utterance_id(trace_id=self._trace_id or "", seq=int(seq)), raw)
        except Exception:
            logger.debug("ledger note_wire_end failed", exc_info=True)

    async def _on_barge_in(self, reason: str = "barge_in") -> None:
        if not self._worker:
            return
        now = time.monotonic()
        # 前端 continuous 回声会在几十毫秒内连发 barge_in；合并为一次并记被吞次数
        if now - self._last_barge_at < 0.25 and reason == self._last_barge_reason:
            self._barge_suppressed += 1
            return
        if self._barge_suppressed:
            voice_log(
                "打断",
                f"合并了 {self._barge_suppressed} 次重复 barge_in（reason={self._last_barge_reason}）",
            )
            self._barge_suppressed = 0
        self._last_barge_at = now
        self._last_barge_reason = reason
        voice_log("打断", f"收到打断请求 reason={reason}，正在停播并清空可中断队列")
        t0 = time.monotonic()
        await self._worker.broadcast_interruption(reason)
        if self._bridge and hasattr(self._bridge, "release_stt_unmute_hold"):
            await self._bridge.release_stt_unmute_hold(reason=f"barge:{reason}")
        try:
            await self._ws.send_json(
                {
                    "type": "interrupted",
                    "reason": reason,
                    "cleared_ms": round((time.monotonic() - t0) * 1000, 1),
                }
            )
        except Exception:
            pass
        try:
            from app.gateway.speech.playback_ledger import note_cancelled

            note_cancelled(sid=self._sid, reason=reason, source="frame")
        except Exception:
            pass
        # Close any open tts seqs for client
        await self._close_open_tts_seqs()

    async def _close_open_tts_seqs(self) -> None:
        """Tell the client every open player is cancelled (used on interruption)."""
        for seq in list(self._tts_open_seqs):
            try:
                await self._ws.send_json(
                    {"type": "tts_end", "seq": seq, "bytes": 0, "cancelled": True}
                )
            except Exception:
                pass
            self._ledger_note_wire_end(int(seq), "", cancelled=True)
        self._tts_open_seqs.clear()
        self._tts_audio_buf.clear()

    async def _on_pipeline_output(self, frame: Frame) -> None:
        self._bind_trace()
        try:
            if isinstance(frame, TranscriptionFrame):
                kind = "最终" if frame.is_final else "中间"
                # partial 太密：只记最终 + 较长中间结果
                if frame.is_final or len(frame.text or "") >= 4:
                    voice_log("语音转文字", f"ASR{kind}结果：「{frame.text}」")
                await self._ws.send_json(
                    {
                        "type": "final" if frame.is_final else "partial",
                        "text": frame.text,
                        "is_final": frame.is_final,
                        "seg": frame.seg,
                    }
                )
                return
            if isinstance(frame, UserTurnCompleteFrame):
                # turn_end already sent from on_user_turn; also emit final for UI
                await self._ws.send_json(
                    {"type": "final", "text": frame.text, "is_final": True, "turn": True}
                )
                return
            if isinstance(frame, UserTurnEmptyFrame):
                # 判停了但 ASR 无字：让前端给「没听清」反馈，别冷场
                try:
                    await self._ws.send_json({"type": "asr_empty", "turn": frame.turn})
                except Exception:
                    pass
                return
            if isinstance(frame, UserBotLatencyFrame):
                # Pipecat UserBotLatencyObserver 权威值
                await self._emit_user_to_bot_metric_once(ms=float(frame.user_to_bot_ms))
                return
            if isinstance(frame, BotStartedSpeakingFrame):
                self._tts_open_seqs.add(frame.seq)
                text = getattr(frame, "text", "") or ""
                self._tts_audio_buf.setdefault(int(frame.seq), bytearray())
                self._ledger_note_ready(int(frame.seq), text)
                await self._ws.send_json(
                    {
                        "type": "tts_start",
                        "seq": frame.seq,
                        "text": text,
                        "trace_id": self._trace_id,
                        "utterance_id": f"{self._trace_id}:{int(frame.seq)}",
                    }
                )
                # fallback：Observer 未触发时仍用 worker.metrics
                await self._emit_user_to_bot_metric_once()
                return
            if isinstance(frame, TTSAudioRawFrame):
                if frame.seq not in self._tts_open_seqs:
                    self._tts_open_seqs.add(frame.seq)
                    self._tts_audio_buf.setdefault(int(frame.seq), bytearray())
                    self._ledger_note_ready(int(frame.seq), "")
                    await self._ws.send_json(
                        {
                            "type": "tts_start",
                            "seq": frame.seq,
                            "text": "",
                            "trace_id": self._trace_id,
                            "utterance_id": f"{self._trace_id}:{int(frame.seq)}",
                        }
                    )
                chunk = bytes(frame.audio or b"")
                if chunk:
                    self._tts_audio_buf.setdefault(int(frame.seq), bytearray()).extend(chunk)
                packet = int(frame.seq).to_bytes(4, "little") + frame.audio
                await self._ws.send_bytes(packet)
                await self._emit_user_to_bot_metric_once()
                return
            if isinstance(frame, BotStoppedSpeakingFrame):
                self._tts_open_seqs.discard(frame.seq)
                text = getattr(frame, "text", "") or ""
                self._ledger_note_wire_end(int(frame.seq), text, cancelled=False)
                await self._ws.send_json(
                    {
                        "type": "tts_end",
                        "seq": frame.seq,
                        "text": text,
                        "trace_id": self._trace_id,
                        "utterance_id": f"{self._trace_id}:{int(frame.seq)}",
                    }
                )
                return
            if isinstance(frame, InterruptionFrame):
                # VAD 等管线内部触发的打断也要通知前端停播（Pipecat 里由
                # OutputTransport 停止写音频；我们前端自己持有播放队列）。
                reason = str(getattr(frame, "reason", "") or "interruption")
                if reason != "client_barge_in":
                    voice_log("打断", f"管线内触发打断 reason={reason}，通知前端停播")
                    try:
                        await self._ws.send_json(
                            {
                                "type": "interrupted",
                                "reason": reason,
                                "cleared_ms": 0,
                            }
                        )
                    except Exception:
                        pass
                    try:
                        from app.gateway.speech.playback_ledger import note_cancelled

                        note_cancelled(sid=self._sid, reason=reason, source="frame")
                    except Exception:
                        pass
                    # 关闭前端还开着的播放器，避免残句卡在播放队列里。
                    await self._close_open_tts_seqs()
                return
            if isinstance(frame, ErrorFrame):
                msg = str(getattr(frame, "message", "") or "").strip()
                if not msg:
                    return
                try:
                    await self._ws.send_json(
                        {
                            "type": "error",
                            "message": msg,
                            "code": str(getattr(frame, "code", "") or ""),
                        }
                    )
                except Exception:
                    pass
                return
        except Exception as e:
            logger.debug("pipeline output send failed: %s", e)

    async def _close(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._worker:
            try:
                await self._worker.stop()
            except Exception:
                pass
            self._worker = None
