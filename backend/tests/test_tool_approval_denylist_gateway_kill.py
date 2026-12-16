"""Denylist hard-blocks kill/restart of EvoFlow Gateway by process identity — not by port."""

from __future__ import annotations

from evoflow.agents.tool_approval_denylist import is_dangerous


def test_bash_restart_gateway_entry_blocked() -> None:
    """Incident-shaped command: still blocked via gateway_entry restart, not via :8382."""
    cmd = (
        'PID=$(netstat -ano | grep ":8382.*LISTENING" | head -1 | awk \'{print $NF}\'); '
        'if [ -n "$PID" ]; then taskkill //F //PID $PID >/dev/null 2>&1; fi; '
        "sleep 3; nohup .venv/Scripts/python.exe -u packaging/windows/gateway_entry.py "
        "--mode gateway --host 127.0.0.1 --port 8382 > _tmp_gateway_restart.log 2>&1 &"
    )
    blocked, reason = is_dangerous("bash", {"command": cmd})
    assert blocked is True
    assert reason and "Gateway" in reason


def test_bash_kill_gateway_entry_blocked() -> None:
    blocked, reason = is_dangerous(
        "bash",
        {"command": "pkill -f gateway_entry.py"},
    )
    assert blocked is True
    assert reason


def test_taskkill_near_gateway_entry_blocked() -> None:
    blocked, reason = is_dangerous(
        "bash",
        {"command": "taskkill //F //IM python.exe & rem stop gateway_entry.py"},
    )
    assert blocked is True
    assert reason

    blocked2, reason2 = is_dangerous(
        "bash",
        {"command": "pkill -9 -f packaging/windows/gateway_entry.py"},
    )
    assert blocked2 is True
    assert reason2


def test_port_only_stop_process_not_blocked() -> None:
    """Same port may belong to another app — do not hard-block by LocalPort alone."""
    blocked, reason = is_dangerous(
        "terminal",
        {
            "command": (
                "Get-NetTCPConnection -LocalPort 8382 | "
                "ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }"
            )
        },
    )
    assert blocked is False
    assert reason is None


def test_bash_harmless_grep_not_blocked() -> None:
    blocked, reason = is_dangerous(
        "bash",
        {"command": 'grep -n "8382" backend/_tmp_gateway_restart.log | tail -5'},
    )
    assert blocked is False
    assert reason is None


def test_bash_syntax_check_not_blocked() -> None:
    blocked, reason = is_dangerous(
        "bash",
        {
            "command": (
                "cd /d/dev/github/EvoFlow/backend && python -c "
                "\"import ast; ast.parse(open('app/gateway/automation_runner.py', "
                "encoding='utf-8').read()); print('syntax OK')\""
            )
        },
    )
    assert blocked is False
    assert reason is None


def test_explicit_pid_of_live_gateway_blocked(monkeypatch) -> None:
    from evoflow.agents import tool_approval_denylist as mod

    monkeypatch.setattr(mod, "_live_gateway_pids", lambda: {424242})
    blocked, reason = is_dangerous(
        "bash",
        {"command": "taskkill //F //PID 424242"},
    )
    assert blocked is True
    assert reason and "424242" in reason


def test_explicit_pid_of_other_process_not_blocked(monkeypatch) -> None:
    from evoflow.agents import tool_approval_denylist as mod

    monkeypatch.setattr(mod, "_live_gateway_pids", lambda: {424242})
    blocked, reason = is_dangerous(
        "bash",
        {"command": "taskkill //F //PID 999001"},
    )
    assert blocked is False
    assert reason is None
