"""ASR auth fatal: stop rebuild storm + surface friendly error."""

from __future__ import annotations

from app.gateway.speech.runtime.asr_errors import (
    asr_auth_error_user_message,
    asr_config_fatal_user_message,
    is_asr_auth_error,
    is_asr_config_error,
)


def test_is_asr_auth_error_detects_volc_401():
    msg = (
        "ASR protocol error: {'error': 'acquire failed err:call ark get status code:401 "
        "code:AuthenticationError message:The API key or AK/SK in the request is missing or invalid.'}"
    )
    assert is_asr_auth_error(msg) is True


def test_is_asr_auth_error_ignores_transient():
    assert is_asr_auth_error("no running event loop") is False
    assert is_asr_auth_error("timeout waiting for transcript") is False
    assert is_asr_auth_error("") is False


def test_is_asr_config_error_detects_disabled_vendor():
    assert is_asr_config_error("Enable 火山 TTS vendor in Settings → Models") is True


def test_is_asr_config_error_detects_missing_key():
    assert is_asr_config_error("请在 设置 → 模型 → 创意媒体 → 火山 TTS 填写语音 API Key") is True


def test_is_asr_config_error_ignores_transient():
    assert is_asr_config_error("websockets package missing") is False
    assert is_asr_config_error("") is False


def test_asr_auth_error_user_message_points_to_settings():
    text = asr_auth_error_user_message()
    assert "401" in text
    assert "设置" in text
    assert "火山" in text


def test_asr_auth_error_user_message_dashscope_not_volc():
    text = asr_auth_error_user_message("dashscope")
    assert "401" in text
    assert "阿里云 ASR" in text
    assert "火山 ASR" not in text
    assert "sk-sp-" in text


def test_asr_config_fatal_user_message_for_disabled_vendor():
    text = asr_config_fatal_user_message("Enable 火山 TTS vendor in Settings → Models")
    assert "火山语音供应商未启用" in text
    assert "创意媒体" in text


def test_asr_config_fatal_user_message_for_missing_key():
    text = asr_config_fatal_user_message("请在 设置 → 模型 → 创意媒体 → 火山 TTS 填写语音 API Key")
    assert "火山语音 API Key 未配置" in text
    assert "创意媒体" in text
