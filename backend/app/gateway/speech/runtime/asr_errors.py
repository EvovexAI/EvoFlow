"""ASR error classification helpers (no heavy deps)."""

from __future__ import annotations

# 鉴权失败再狂重建只会刷 401，把日志打爆且 UI 永远「聆听中」。
_AUTH_ERROR_MARKERS = (
    "AuthenticationError",
    "401",
    "Unauthorized",
    "invalid api key",
    "api key or ak/sk",
    "missing or invalid",
    "InvalidApiKey",
    "invalid_api_key",
)

# 配置类不可自愈错误：供应商未启用 / Key 未填 → 同样不该反复重建，
# 否则无限重建循环且用户永远看不到真实原因（永远「聆听中」）。
_CONFIG_FATAL_MESSAGES = {
    "Enable 火山 TTS vendor": (
        "火山语音供应商未启用。请到「设置 → 模型 → 创意媒体」"
        "开启「火山 TTS」开关后再试。"
    ),
    "填写语音 API Key": (
        "火山语音 API Key 未配置。请到「设置 → 模型 → 创意媒体」"
        "填写语音 API Key（Agent Plan 用户填 ark- 方舟 Key 并开通语音抵扣）。"
    ),
    "DashScope API Key 未配置": (
        "阿里云语音 API Key 未配置。请到「设置 → 模型 → 创意媒体 → 阿里云语音」"
        "填写 DashScope Key（Token Plan 用 sk-sp-；按量用 sk-）。"
    ),
}


def is_asr_auth_error(msg: str) -> bool:
    text = str(msg or "").lower()
    if not text:
        return False
    return any(m.lower() in text for m in _AUTH_ERROR_MARKERS)


def is_asr_config_error(msg: str) -> bool:
    """配置类不可自愈错误（供应商未启用 / Key 未填）——停止重建并提示用户去设置页。"""
    text = str(msg or "")
    if not text:
        return False
    return any(m in text for m in _CONFIG_FATAL_MESSAGES)


def asr_auth_error_user_message(provider: str | None = None) -> str:
    """按实际 ASR 通道给文案——勿把阿里云 401 写成「火山 ASR」。"""
    prov = str(provider or "").strip().lower()
    if prov in {"dashscope", "aliyun", "qwen"}:
        return (
            "语音识别鉴权失败（阿里云 ASR 401）。请到「设置 → 模型 → 创意媒体 → 阿里云语音」"
            "检查 DashScope API Key："
            "Token Plan 用 sk-sp- 套餐 Key；按量用 sk-。"
            "勿把 Coding Plan Key 或火山 ark- Key 填到阿里云语音。"
        )
    if prov in {"whisper", "local"}:
        return (
            "语音识别鉴权/启动失败（本地 Whisper）。请检查本机 Whisper 模型是否已下载可用。"
        )
    return (
        "语音识别鉴权失败（火山 ASR 401）。请到「设置 → 模型 → 创意媒体」"
        "检查火山语音 API Key（ark- 方舟 Key 需开通 Agent Plan 语音抵扣）。"
    )


def asr_config_fatal_user_message(msg: str) -> str:
    """Return a user-facing message for config-caused fatal ASR errors."""
    text = str(msg or "")
    for marker, friendly in _CONFIG_FATAL_MESSAGES.items():
        if marker in text:
            return friendly
    return text
