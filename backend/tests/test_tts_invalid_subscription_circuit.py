"""InvalidSubscription → ValueError + process circuit (no 502 traceback spam)."""

from __future__ import annotations

import pytest

from app.gateway.speech import volcengine_speech as vs


@pytest.fixture(autouse=True)
def _reset_circuit():
    vs.reset_tts_circuit_for_tests()
    yield
    vs.reset_tts_circuit_for_tests()


def test_format_invalid_subscription_message():
    msg = vs._format_tts_business_error(
        45000000,
        "acquire failed err:call ark get status code:400 code:InvalidSubscription "
        "message:Your account does not have a valid AgentPlan subscription",
    )
    assert "InvalidSubscription" in msg
    assert "续订" in msg or "方舟" in msg


def test_raise_invalid_subscription_trips_circuit_as_value_error():
    with pytest.raises(ValueError, match="InvalidSubscription"):
        vs._raise_tts_business_error(
            45000000,
            "code:InvalidSubscription message:subscription has expired",
        )
    blocked = vs._tts_circuit_blocked_message()
    assert blocked is not None
    assert "熔断" in blocked


def test_synthesize_short_circuits_when_open(monkeypatch: pytest.MonkeyPatch):
    vs._trip_tts_circuit("测试熔断")
    with pytest.raises(ValueError, match="熔断"):
        vs.synthesize_speech_v3("你好")


def test_is_invalid_subscription_markers():
    assert vs._is_invalid_subscription_error("InvalidSubscription")
    assert vs._is_invalid_subscription_error(
        "does not have a valid AgentPlan subscription"
    )
    assert not vs._is_invalid_subscription_error("rate limit")
