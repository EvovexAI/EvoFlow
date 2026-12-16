"""Non-overridable dangerous pattern denylist for tool calls.

This layer runs BEFORE risk-level assessment in ``ToolApprovalMiddleware``.
Even when the session policy is ``grant_all``, patterns matched here are blocked
unconditionally — they cannot be overridden by any user or policy setting.

Design:
- Pattern registry: ``tool_name → [(compiled_regex, human_reason)]``
- ``is_dangerous(tool_name, args)`` → ``(blocked, reason)``
- Compound tools (``worker``) are decomposed: each sub-task is checked individually.
- To add a new dangerous pattern, append to the appropriate ``_PATTERNS`` list.

Integration point:
    ``ToolApprovalMiddleware.wrap_tool_call`` / ``awrap_tool_call`` — called first,
    before ``tool_requires_approval``.
"""

from __future__ import annotations

import re
from typing import Any

# ── Terminal / process command dangerous patterns ───────────
# Matched against the raw ``command`` string (case-insensitive).
_TERMINAL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # ── Recursive force-deletion of critical paths ──
    (
        re.compile(
            r"\brm\s+(-[a-z]*r[a-z]*\s+)?(-[a-z]*f[a-z]*\s+)?"
            r"(/(\s|$|\*)|~(\s|$)|\$HOME(\s|$)|\*(\s|$))",
            re.I,
        ),
        "递归删除根目录 / 主目录 / 通配符 — 可能造成不可恢复的数据丢失",
    ),
    (
        re.compile(r"\brm\s+(-[a-z]*r[a-z]*\s+)?(-[a-z]*f[a-z]*\s+)?\.\.(/|$)", re.I),
        "递归删除上级目录 — 可能造成意外数据丢失",
    ),
    # ── Git force push ──
    (
        re.compile(r"\bgit\s+push\s+.*(--force\b|--force-with-lease\b|-f\b)", re.I),
        "git force push — 会覆盖远程提交历史，不可恢复",
    ),
    # ── Disk / filesystem operations ──
    (re.compile(r"\bmkfs\b", re.I), "格式化文件系统 — 不可恢复"),
    (re.compile(r"\bformat\s+[a-z]:", re.I), "格式化磁盘 — 不可恢复"),
    (re.compile(r"\bdd\s+if=", re.I), "dd 磁盘操作 — 可能覆盖磁盘数据"),
    # ── Fork bomb ──
    (
        re.compile(r":\(\)\s*\{\s*:\s*\|\s*&\s*\}\s*;\s*:", re.I),
        "Fork bomb — 会导致系统资源耗尽",
    ),
    # ── Remote code execution via pipe ──
    (
        re.compile(r"\b(curl|wget)\b.*\|\s*(bash|sh|zsh)\b", re.I),
        "远程代码执行 — 从网络下载并直接执行脚本，极其危险",
    ),
    # ── Privilege escalation + dangerous command ──
    (
        re.compile(r"\bsudo\s+(rm|mkfs|dd|format|chmod|chown)\b", re.I),
        "提权执行危险命令 — 可能造成系统级损坏",
    ),
    # ── chmod 777 recursive ──
    (
        re.compile(r"\bchmod\s+(-[a-z]*r[a-z]*\s+)?777\b", re.I),
        "递归设置 777 权限 — 安全风险极高",
    ),
    # ── Kill / restart *this* Gateway by process identity (not by port) ──
    # 现场 2026-12-16：对话 bash 杀网关 → SSE 断、回复半截。勿用端口号拦——别的应用也可能占同端口。
    (
        re.compile(
            r"(?:"
            r"taskkill|Stop-Process|\bpkill\b|\bkillall\b|"
            r"(?<![A-Za-z0-9_])kill(?![A-Za-z0-9_])"
            r").{0,240}(?:"
            r"gateway_entry|evoflow[._-]?gateway|packaging[/\\].*gateway_entry"
            r")"
            r"|(?:"
            r"gateway_entry|evoflow[._-]?gateway|packaging[/\\].*gateway_entry"
            r").{0,240}(?:"
            r"taskkill|Stop-Process|\bpkill\b|\bkillall\b|"
            r"(?<![A-Za-z0-9_])kill(?![A-Za-z0-9_])"
            r")",
            re.I | re.S,
        ),
        "禁止结束/强杀本机 EvoFlow Gateway 进程（会掐断当前对话流）。改代码后请在对话外重启桌面应用。",
    ),
    (
        re.compile(
            r"gateway_entry\.py.{0,120}--(?:mode\s+)?gateway"
            r"|nohup.{0,80}gateway_entry"
            r"|Start-Process.{0,80}gateway_entry",
            re.I | re.S,
        ),
        "禁止在对话工具里拉起/重启 Gateway 进程（易与现网抢端口并杀死当前会话）。请让用户在桌面侧重启。",
    ),
]

# Identity markers for live Gateway process cmdline (PID check; no port numbers).
_GATEWAY_CMDLINE_MARKERS = (
    "gateway_entry.py",
    "gateway_entry",
    "packaging/windows/gateway_entry",
    "packaging\\windows\\gateway_entry",
    "packaging/macos/gateway_entry",
)

_KILL_VERB_RE = re.compile(
    r"taskkill|Stop-Process|\bpkill\b|\bkillall\b|(?<![A-Za-z0-9_])kill(?![A-Za-z0-9_])",
    re.I,
)
# Explicit PID args: taskkill /PID 1234, Stop-Process -Id 1234, kill -9 1234
_EXPLICIT_PID_RE = re.compile(
    r"(?:(?:/PID|//PID|-Pid)\s+(\d+)|Stop-Process\b[^\n]{0,80}?-Id\s+(\d+)|"
    r"(?<![A-Za-z0-9_])kill(?:all)?\b\s+(?:-[A-Za-z0-9]+\s+)*(\d+))",
    re.I,
)

# ── Delete path dangerous patterns ──────────────────────────
# Matched against the ``path`` argument.
_DELETE_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # ── Git directory ──
    (
        re.compile(
            r"(\.git[/\\](config|HEAD|refs|objects|hooks|index|packed-refs)|\.git[/\\]?$)",
            re.I,
        ),
        "删除 .git 目录 — 会破坏版本控制历史",
    ),
    # ── Unix system paths ──
    (
        re.compile(r"^/(etc|usr|bin|sbin|boot|proc|sys|dev|lib)(/|$)", re.I),
        "删除系统关键目录 — 可能导致系统不可用",
    ),
    # ── Windows system paths ──
    (
        re.compile(r"^[a-z]:\\(windows|system32|program files|boot|programdata)(\\|$)", re.I),
        "删除 Windows 系统目录 — 可能导致系统不可用",
    ),
]

# ── Registry: tool name → patterns ───────────────────────────
# bash / shell 必须进表：主对话常用 bash，旧表只拦 terminal 会放行杀 gateway_entry。
_DANGEROUS_REGISTRY: dict[str, list[tuple[re.Pattern[str], str]]] = {
    "terminal": _TERMINAL_PATTERNS,
    "bash": _TERMINAL_PATTERNS,
    "shell": _TERMINAL_PATTERNS,
    "process": _TERMINAL_PATTERNS,
    "process_start": _TERMINAL_PATTERNS,
    "delete": _DELETE_PATTERNS,
}

_TERMINAL_TOOL_NAMES = frozenset(
    {"terminal", "bash", "shell", "process", "process_start"}
)


def _extract_match_text(tool_name: str, args: dict[str, Any]) -> str:
    """Extract the text to pattern-match against for a given tool."""
    if tool_name in _TERMINAL_TOOL_NAMES:
        return str(args.get("command") or args.get("cmd") or "")
    if tool_name == "delete":
        return str(args.get("path") or args.get("file_path") or args.get("target_file") or "")
    return ""


def _check_worker_tasks(args: dict[str, Any]) -> tuple[bool, str | None]:
    """Decompose worker tasks and check each delete target against denylist."""
    tasks = args.get("tasks")
    if not isinstance(tasks, list):
        return False, None
    for task in tasks:
        if not isinstance(task, dict):
            continue
        action = str(task.get("action") or "").strip().lower()
        if action != "delete":
            continue
        path = str(task.get("path") or "")
        for pattern, reason in _DELETE_PATTERNS:
            if pattern.search(path):
                return True, f"[worker delete] {reason}"
    return False, None


def _check_system_tools(tool_name: str, args: dict[str, Any]) -> tuple[bool, str | None]:
    """Check if a command uses a blocked system-level tool.

    When ``system_tools.enabled`` is False (default), commands starting with
    any tool in ``blocked_tools`` are blocked unconditionally.
    """
    name = str(tool_name or "").strip().lower()
    if name not in _TERMINAL_TOOL_NAMES:
        return False, None
    if name == "process":
        action = str((args or {}).get("action") or "start").strip().lower()
        if action != "start":
            return False, None
    command = str((args or {}).get("command") or (args or {}).get("cmd") or "").strip()
    if not command:
        return False, None
    try:
        from evoflow.persistence.security_settings_repositories import get_security_settings

        settings = get_security_settings()
        sys_tools = settings.get("system_tools", {})
        if sys_tools.get("enabled", False):
            return False, None  # System tools enabled — don't block
        blocked = sys_tools.get("blocked_tools", [])
        cmd_lower = command.lower().strip()
        for tool in blocked:
            t = str(tool).strip().lower()
            if not t:
                continue
            if cmd_lower == t or cmd_lower.startswith(t + " ") or cmd_lower.startswith(t + "\t"):
                return True, f"系统级工具 {tool} 已被安全策略禁用"
    except Exception:
        pass
    return False, None


def _cmdline_looks_like_gateway(cmdline: str) -> bool:
    low = (cmdline or "").lower().replace("\\", "/")
    if not low:
        return False
    for marker in _GATEWAY_CMDLINE_MARKERS:
        if marker.lower().replace("\\", "/") in low:
            return True
    return False


def _live_gateway_pids() -> set[int]:
    """Best-effort: PIDs whose cmdline is this product's Gateway (identity, not port)."""
    found: set[int] = set()
    try:
        import psutil  # type: ignore

        for proc in psutil.process_iter(["pid", "cmdline"]):
            try:
                cmd = " ".join(proc.info.get("cmdline") or [])
            except (psutil.Error, TypeError):
                continue
            if _cmdline_looks_like_gateway(cmd):
                pid = proc.info.get("pid")
                if isinstance(pid, int) and pid > 0:
                    found.add(pid)
    except Exception:
        # Fallback without psutil: Windows CIM / Unix ps — keep cheap and fail-open.
        try:
            import platform
            import subprocess

            if platform.system() == "Windows":
                raw = subprocess.check_output(
                    [
                        "powershell",
                        "-NoProfile",
                        "-Command",
                        "Get-CimInstance Win32_Process | "
                        "Select-Object ProcessId, CommandLine | ConvertTo-Json -Compress",
                    ],
                    timeout=3,
                    stderr=subprocess.DEVNULL,
                )
                import json

                rows = json.loads(raw.decode("utf-8", errors="ignore") or "[]")
                if isinstance(rows, dict):
                    rows = [rows]
                for row in rows or []:
                    if not isinstance(row, dict):
                        continue
                    if _cmdline_looks_like_gateway(str(row.get("CommandLine") or "")):
                        try:
                            found.add(int(row["ProcessId"]))
                        except (KeyError, TypeError, ValueError):
                            pass
        except Exception:
            pass
    return found


def _check_kill_targets_live_gateway(command: str) -> tuple[bool, str | None]:
    """Block kill/Stop-Process that name an explicit PID belonging to live Gateway."""
    if not command or not _KILL_VERB_RE.search(command):
        return False, None
    pids: set[int] = set()
    for m in _EXPLICIT_PID_RE.finditer(command):
        for g in m.groups():
            if g:
                try:
                    pids.add(int(g))
                except ValueError:
                    pass
    if not pids:
        return False, None
    live = _live_gateway_pids()
    if not live:
        return False, None
    hit = pids & live
    if hit:
        return (
            True,
            "禁止结束本机 EvoFlow Gateway 进程（PID "
            + ",".join(str(p) for p in sorted(hit))
            + "）——会掐断当前对话流。请在桌面侧重启。",
        )
    return False, None


def is_dangerous(
    tool_name: str,
    args: dict[str, Any] | None = None,
) -> tuple[bool, str | None]:
    """Check if a tool call matches a non-overridable dangerous pattern.

    Returns:
        ``(True, reason)`` — the call must be blocked; no policy can override.
        ``(False, None)``  — safe to proceed with normal approval flow.

    Pattern checks are side-effect free. Live-Gateway PID identity check may
    briefly inspect process cmdlines (never matches by port number alone).
    """
    name = str(tool_name or "").strip().lower()
    args = args or {}

    # Compound tool: worker — decompose and check each sub-task
    if name == "worker":
        return _check_worker_tasks(args)

    # Security center: system-level tool blocklist (before pattern matching)
    sys_blocked, sys_reason = _check_system_tools(name, args)
    if sys_blocked:
        return True, sys_reason

    # Simple tools: look up in registry
    patterns = _DANGEROUS_REGISTRY.get(name)
    text = _extract_match_text(name, args) if patterns else ""

    if patterns and text:
        for pattern, reason in patterns:
            if pattern.search(text):
                return True, reason

    # Identity: explicit kill of live gateway PID (ports of other apps stay allowed)
    if name in _TERMINAL_TOOL_NAMES and text:
        pid_blocked, pid_reason = _check_kill_targets_live_gateway(text)
        if pid_blocked:
            return True, pid_reason

    return False, None


__all__ = ["is_dangerous"]
