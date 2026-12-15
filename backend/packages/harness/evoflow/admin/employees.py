"""Proactive AI employees (智能体员工) — hire/update roles; observe; dispatch via Gateway."""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from typing import Any

import httpx

from evoflow.admin.errors import ConflictError, NotFoundError, ValidationError
from evoflow.organizations.manifest import strip_unexpanded_placeholders
from evoflow.proactive.models import (
    Initiative,
    InitiativeRiskLevel,
    InitiativeStatus,
    ProactiveAutonomyLevel,
    ProactiveRole,
    ProactiveRoleConfig,
    normalize_role_status,
)
from evoflow.proactive.repositories import ProactiveRepository
from evoflow.timeutil import utc_now_iso_z

logger = logging.getLogger(__name__)

_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Workspace paths that must never be bound as an employee work root.
_DENIED_WORKSPACE_PREFIXES = (
    "c:/windows/",
    "c:/program files/",
    "c:/program files (x86)/",
    "c:/programdata/",
    "/windows/",
    "/etc/",
    "/proc/",
    "/sys/",
    "/dev/",
    "/root/",
    "/boot/",
    "/usr/bin/",
    "/usr/sbin/",
    "/bin/",
    "/sbin/",
)
_DENIED_WORKSPACE_SUFFIXES = (
    "/sam",
    "/system32/config/sam",
    "/etc/shadow",
    "/etc/passwd",
)


def _normalize_path_for_safety_check(path: str) -> str:
    s = str(path or "").strip().replace("\\", "/").lower()
    # Collapse duplicate slashes for prefix matching.
    while "//" in s:
        s = s.replace("//", "/")
    return s


def _validate_workspace_path(path: Any) -> str:
    raw = str(path or "").strip()
    if not raw:
        return ""
    if "\x00" in raw:
        raise ValidationError("workspace_path contains illegal characters")
    # Reject parent-directory traversal segments.
    parts = raw.replace("\\", "/").split("/")
    if any(p == ".." for p in parts):
        raise ValidationError("workspace_path must not contain '..' segments")
    check = _normalize_path_for_safety_check(raw)
    for prefix in _DENIED_WORKSPACE_PREFIXES:
        if check.startswith(prefix) or check == prefix.rstrip("/"):
            raise ValidationError("workspace_path is not allowed: points to a sensitive system location")
    for suffix in _DENIED_WORKSPACE_SUFFIXES:
        if check.endswith(suffix) or suffix in check:
            raise ValidationError("workspace_path is not allowed: points to a sensitive system location")
    return raw


def _parse_worklog_day(day: str | None) -> str:
    """Parse and calendar-validate ``YYYY-MM-DD`` (Asia/Shanghai when defaulting)."""
    from datetime import date, datetime

    from evoflow.timeutil import BEIJING_TZ

    day_s = str(day or "").strip()
    if not day_s:
        return datetime.now(BEIJING_TZ).date().isoformat()
    if not _DAY_RE.match(day_s):
        raise ValidationError("day must be YYYY-MM-DD")
    try:
        y, m, d = (int(p) for p in day_s.split("-"))
        date(y, m, d)
    except ValueError as e:
        raise ValidationError(f"day is not a valid calendar date: {day_s}") from e
    return day_s


def _role_memory_enabled_from_hire_data(data: dict) -> bool:
    from evoflow.agents.memory.runtime_overrides import role_memory_enabled_from_config

    return role_memory_enabled_from_config(data)


_HIRE_KEYS = frozenset(
    {
        "agent_code",
        "role_name",
        "agent_name",
        "position_code",
        "department",
        "responsibilities",
        "system_prompt",
        "description",
        "workspace_path",
        "knowledge_vault_ids",
        "kpis",
        "autonomy_level",
        "max_initiatives_per_cycle",
        "risk_threshold",
        "risk_threshold_enabled",
        "approval_channels",
        "approval_timeout_minutes",
        "heartbeat_rrule",
        "heartbeat_schedule",
        "soul_md",
        "think_mode",
        "thinking_enabled",
        "model_name",
        "max_turns",
        "timeout_seconds",
        "skills",
        "tools",
        "mcp_servers",
        "work_schedule_enabled",
        "work_start_hour",
        "work_end_hour",
        "approval_timeout_by_type",
        "daily_budget_usd",
        "per_run_budget_usd",
        "budget_exceed_policy",
        "status",
        "reports_to",
        # System prompt injection toggles
        "memory_enabled",
        "inject_user_profile",
        "inject_memory",
        "inject_assets",
        "inject_skills",
        "inject_kb",
        "inject_soul",
        # Applied on update (and hire where relevant)
        "description",
        "kb_injection",
    }
)

_UPDATE_KEYS = frozenset(_HIRE_KEYS - {"agent_code"}) | frozenset({
    "dnd_enabled",
    "dnd_start_hour",
    "dnd_end_hour",
    # Agent-side capability allowlists. ``update_role`` mirrors them onto the
    # Agent (see the skills/tools mirror below); they were previously rejected
    # into ``ignored_keys`` so callers thought a tool change had landed.
    "tools",
    "mcp_servers",
})

# Ambient session context the platform tool injects into every args bag.
# Never user intent → never report as an ignored/unknown update key.
_RUNTIME_INJECTED_KEYS = frozenset({"principal_id", "session_key", "thread_id", "proactive_agent_code"})


def _proactive_api_base() -> str:
    from evoflow.admin.proactive_http import resolve_proactive_api_base

    return resolve_proactive_api_base()


_GW_STATUS_CACHE: dict[str, Any] = {"at": 0.0, "data": None, "ok": False}
_GW_STATUS_TTL_S = 2.5


def _fetch_gateway_status(*, force: bool = False) -> dict[str, Any] | None:
    """Live runner status (busy_roles). None when Gateway unreachable.

    Short TTL cache so consecutive ``employees.list`` calls (e.g. with/without
    status filter) do not flap ``gateway_reachable`` (CORE-EMP-04).
    """
    import time

    now = time.monotonic()
    if (
        not force
        and _GW_STATUS_CACHE["ok"]
        and (now - float(_GW_STATUS_CACHE["at"] or 0)) < _GW_STATUS_TTL_S
    ):
        data = _GW_STATUS_CACHE["data"]
        return data if isinstance(data, dict) else None
    url = f"{_proactive_api_base()}/status"
    try:
        with httpx.Client(timeout=3.0) as client:
            r = client.get(url)
            if r.status_code == 200:
                data = r.json()
                payload = data if isinstance(data, dict) else None
                _GW_STATUS_CACHE["at"] = now
                _GW_STATUS_CACHE["data"] = payload
                _GW_STATUS_CACHE["ok"] = payload is not None
                return payload
    except Exception:
        # Keep last good snapshot briefly so a single blip does not flip reachable→false.
        if _GW_STATUS_CACHE["ok"] and (now - float(_GW_STATUS_CACHE["at"] or 0)) < _GW_STATUS_TTL_S * 2:
            data = _GW_STATUS_CACHE["data"]
            return data if isinstance(data, dict) else None
        _GW_STATUS_CACHE["at"] = now
        _GW_STATUS_CACHE["data"] = None
        _GW_STATUS_CACHE["ok"] = False
        return None
    _GW_STATUS_CACHE["at"] = now
    _GW_STATUS_CACHE["data"] = None
    _GW_STATUS_CACHE["ok"] = False
    return None


def _try_gateway_put(path: str) -> dict[str, Any] | None:
    """Best-effort Gateway PUT (e.g. cancel in-flight on pause/archive)."""
    url = f"{_proactive_api_base()}{path}"
    try:
        with httpx.Client(timeout=8.0) as client:
            r = client.put(url)
            if r.status_code < 400:
                data = r.json() if r.content else {}
                return data if isinstance(data, dict) else {"ok": True}
    except Exception:
        return None
    return None


def _try_gateway_post(path: str) -> dict[str, Any] | None:
    """Best-effort Gateway POST (e.g. stop in-flight without pause)."""
    url = f"{_proactive_api_base()}{path}"
    try:
        with httpx.Client(timeout=8.0) as client:
            r = client.post(url)
            if r.status_code < 400:
                data = r.json() if r.content else {}
                return data if isinstance(data, dict) else {"ok": True}
    except Exception:
        return None
    return None


def _initiative_result(status: InitiativeStatus) -> str | None:
    # Terminal success states
    if status in (InitiativeStatus.COMPLETED, InitiativeStatus.APPROVED):
        return "success"
    # Terminal failure states
    if status in (
        InitiativeStatus.FAILED,
        InitiativeStatus.REJECTED,
        InitiativeStatus.TIMEOUT_REJECTED,
        InitiativeStatus.SKIPPED,
    ):
        return "failure"
    # Non-terminal states (PROPOSED, PENDING_APPROVAL, EXECUTING) → None
    return None


def _normalize_reports_to(agent_code: str, raw: Any) -> str:
    """Validate and normalize manager agent_code (empty clears)."""
    from evoflow.proactive.org import would_create_cycle

    mgr = str(raw or "").strip()
    self_code = str(agent_code or "").strip()
    if not mgr:
        return ""
    if mgr == self_code:
        raise ValidationError("reports_to cannot be yourself")
    target = ProactiveRepository.get_role(mgr)
    if not target:
        raise ValidationError(f"reports_to role '{mgr}' not found")
    roster = ProactiveRepository.list_roles()
    if would_create_cycle(self_code, mgr, roster):
        raise ValidationError(f"reports_to '{mgr}' would create a reporting cycle")
    return mgr


def _employee_inherits_agent(cfg: ProactiveRoleConfig) -> bool:
    """True when employee capabilities should follow the linked Agent."""
    extra = cfg.extra_context if isinstance(cfg.extra_context, dict) else {}
    # Default inherit=True; explicit override_capabilities=True opts out.
    return not bool(extra.get("override_capabilities"))


def _mark_employee_override(cfg: ProactiveRoleConfig, *, override: bool) -> None:
    extra = dict(cfg.extra_context or {}) if isinstance(cfg.extra_context, dict) else {}
    if override:
        extra["override_capabilities"] = True
    else:
        extra.pop("override_capabilities", None)
    cfg.extra_context = extra


def sync_employee_from_agent(agent_code: str) -> dict[str, Any]:
    """Push Agent skills/soul/tools/model onto the linked Employee when inheriting.

    Returns ``{"synced": bool, ...}``. No-op when no role or employee opted out.
    """
    code = str(agent_code or "").strip()
    if not code:
        return {"synced": False, "reason": "empty_code"}
    role = ProactiveRepository.get_role(code)
    if not role:
        return {"synced": False, "reason": "no_employee"}
    if not _employee_inherits_agent(role.config):
        return {"synced": False, "reason": "employee_override"}

    from evoflow.admin.agents import get_agent

    try:
        agent_row = get_agent(code)
    except Exception as exc:
        return {"synced": False, "reason": f"agent_load_failed: {exc}"}

    cfg = role.config
    cfg.skills = list(agent_row.get("skills") or [])
    cfg.soul_md = str(agent_row.get("soul") or "")
    # Keep a description mirror for observability (not a native role field).
    extra = dict(cfg.extra_context or {}) if isinstance(cfg.extra_context, dict) else {}
    extra["agent_description"] = str(agent_row.get("description") or "")
    extra["agent_tags"] = list(agent_row.get("tags") or [])
    extra["agent_tools"] = list(agent_row.get("tools") or [])
    cfg.extra_context = extra
    _mark_employee_override(cfg, override=False)

    role.config = cfg
    role.updated_at = utc_now_iso_z()
    # 名称单源 = agent_name：role_name 空/脏时同步写入，保持两边一致
    agent_display = str(agent_row.get("agent_name") or "").strip()
    current_name = str(role.role_name or "").strip()
    if not current_name or current_name == code or current_name.casefold() in {"none", "null", "undefined"}:
        role.role_name = agent_display or current_name or ""
    elif agent_display and current_name != agent_display:
        # Prefer agent_name as canonical display when both exist and diverge.
        role.role_name = agent_display
    ProactiveRepository.save_role(role)
    return {"synced": True, "agent_code": code}


def _org_notice_for_role(role: ProactiveRole) -> dict[str, Any]:
    """Hire/update org notice: wiring + same-dept similar posts (see org_hire_notice)."""
    try:
        from evoflow.admin.org_hire_notice import build_org_hire_notice

        return build_org_hire_notice(role)
    except Exception:
        return {
            "severity": "ok",
            "reports_to": str(getattr(getattr(role, "config", None), "reports_to", "") or "").strip(),
            "needs_reports_to_wiring": False,
            "same_department_similar": [],
            "warnings": [],
            "tips": [],
            "hint": "",
        }


def _role_detail(role: ProactiveRole) -> dict[str, Any]:
    cfg = role.config
    from evoflow.proactive.schedule import (
        resolve_next_duty_display,
        schedule_summary_for_role,
        wire_role_schedule,
    )

    reports_to = str(getattr(cfg, "reports_to", "") or "").strip()
    skills = list(cfg.skills or [])
    soul_md = (cfg.soul_md or "")[:500]
    model_name = cfg.model_name or ""
    extra_ctx = cfg.extra_context if isinstance(cfg.extra_context, dict) else {}
    agent_description = str(extra_ctx.get("agent_description") or "")
    agent_tags: list[str] = list(extra_ctx.get("agent_tags") or []) if isinstance(extra_ctx.get("agent_tags"), list) else []
    agent_tools: list[str] = list(extra_ctx.get("agent_tools") or []) if isinstance(extra_ctx.get("agent_tools"), list) else []
    inherits = _employee_inherits_agent(cfg)
    agent_exists = True

    # Runtime prefer Agent when inheriting (effective view).
    if inherits:
        try:
            from evoflow.admin.agents import get_agent

            agent_row = get_agent(role.agent_code)
            skills = list(agent_row.get("skills") or skills)
            soul_full = str(agent_row.get("soul") or "")
            if soul_full:
                soul_md = soul_full[:500]
            tools = list(agent_row.get("tools") or [])
            if agent_row.get("model"):
                model_name = str(agent_row.get("model") or model_name)
            agent_description = str(agent_row.get("description") or "")
            agent_tags = list(agent_row.get("tags") or [])
            agent_tools = tools
        except Exception:
            # Linked Agent gone → stop advertising inherit (CORE-AGENT-04).
            inherits = False
            agent_exists = False

    # Heal contradictory schedule fields on read (CORE-EMP-02).
    try:
        from evoflow.proactive.schedule import ensure_role_schedule_fields

        if ensure_role_schedule_fields(role):
            ProactiveRepository.save_role(role)
    except Exception:
        pass

    return {
        "agent_code": role.agent_code,
        "role_name": role.role_name,
        "position_code": role.position_code or "",
        "department": role.department,
        "reports_to": reports_to,
        "inherits_agent": inherits,
        "agent_exists": agent_exists,
        "description": agent_description,
        "tags": agent_tags,
        "config": {
            "responsibilities": list(cfg.responsibilities or []),
            "workspace_path": strip_unexpanded_placeholders(cfg.workspace_path or ""),
            "knowledge_vault_ids": list(getattr(cfg, "knowledge_vault_ids", None) or []),
            "kb_injection": dict(getattr(cfg, "kb_injection", None) or {}),
            "kpis": list(cfg.kpis or []),
            "autonomy_level": cfg.autonomy_level.value,
            "max_initiatives_per_cycle": cfg.max_initiatives_per_cycle,
            "risk_threshold": cfg.risk_threshold.value,
            "risk_threshold_enabled": bool(getattr(cfg, "risk_threshold_enabled", False)),
            "approval_channels": list(cfg.approval_channels or []),
            "approval_timeout_minutes": cfg.approval_timeout_minutes,
            "soul_md": soul_md,
            "think_mode": cfg.think_mode,
            "thinking_enabled": getattr(cfg, "thinking_enabled", None),
            "model_name": model_name,
            "max_turns": cfg.max_turns,
            "timeout_seconds": cfg.timeout_seconds,
            "tools": agent_tools,
            "mcp_servers": list(getattr(cfg, "mcp_servers", None) or []),
            "skills": skills,
            "work_schedule_enabled": cfg.work_schedule_enabled,
            "work_start_hour": cfg.work_start_hour,
            "work_end_hour": cfg.work_end_hour,
            "approval_timeout_by_type": dict(cfg.approval_timeout_by_type or {}),
            "daily_budget_usd": cfg.daily_budget_usd,
            "per_run_budget_usd": float(getattr(cfg, "per_run_budget_usd", 0) or 0),
            "budget_exceed_policy": str(getattr(cfg, "budget_exceed_policy", None) or "skip_patrol"),
            "reports_to": reports_to,
            "memory_enabled": bool(getattr(cfg, "memory_enabled", True)),
            "inject_user_profile": getattr(cfg, "inject_user_profile", None),
            "inject_skills": getattr(cfg, "inject_skills", None),
            "inject_kb": getattr(cfg, "inject_kb", None),
            "inject_soul": getattr(cfg, "inject_soul", None),
        },
        "heartbeat_rrule": role.heartbeat_rrule,
        "heartbeat_schedule": wire_role_schedule(role),
        "schedule_summary": schedule_summary_for_role(role),
        "status": role.status,
        "last_heartbeat_at": role.last_heartbeat_at,
        "next_heartbeat_at": resolve_next_duty_display(role),
        "created_at": role.created_at,
        "updated_at": role.updated_at,
        # UI-safe IM binding snapshot (no secrets). Prefer channels.my_routes for push targets.
        "im_bindings": _role_im_bindings_public(cfg),
    }


def _role_im_bindings_public(cfg: Any) -> dict[str, Any]:
    """Per-channel bound/ unbound snapshot for platform employees.get (no secrets)."""
    out: dict[str, Any] = {}
    try:
        from evoflow.proactive.feishu_binding import feishu_binding_public

        out["feishu"] = feishu_binding_public(cfg)
    except Exception:
        out["feishu"] = {"bound": False}
    try:
        from evoflow.proactive.wecom_binding import wecom_binding_public

        out["wecom"] = wecom_binding_public(cfg)
    except Exception:
        out["wecom"] = {"bound": False}
    try:
        cid = str(getattr(cfg, "dingtalk_client_id", "") or "").strip()
        sec = str(getattr(cfg, "dingtalk_client_secret", "") or "").strip()
        bound = bool(cid and sec)
        out["dingtalk"] = {
            "bound": bound,
            "client_id_suffix": f"…{cid[-4:]}" if bound and len(cid) >= 4 else "",
        }
    except Exception:
        out["dingtalk"] = {"bound": False}
    try:
        aid = str(getattr(cfg, "weixin_account_id", "") or "").strip()
        out["weixin"] = {
            "bound": bool(aid),
            "account_id": aid,
            "bot_id_suffix": f"…{aid[-4:]}" if aid and len(aid) >= 4 else "",
        }
    except Exception:
        out["weixin"] = {"bound": False}
    return out


def _parse_autonomy(raw: Any) -> ProactiveAutonomyLevel:
    s = str(raw or "approval_for_all").strip()
    try:
        return ProactiveAutonomyLevel(s)
    except ValueError as e:
        # 兼容历史导出包：str-Enum 被序列化成 repr 形式（ProactiveAutonomyLevel.APPROVAL_FOR_ALL）。
        name = s.rsplit(".", 1)[-1]
        try:
            return ProactiveAutonomyLevel[name]
        except (KeyError, ValueError):
            raise ValidationError(f"Invalid autonomy_level: {s}") from e


def _parse_risk(raw: Any) -> InitiativeRiskLevel:
    s = str(raw or "medium").strip()
    try:
        return InitiativeRiskLevel(s)
    except ValueError as e:
        raise ValidationError(f"Invalid risk_threshold: {s}") from e


def get_role(agent_code: str, *, recent_limit: int = 10) -> dict[str, Any]:
    """Role detail by ``agent_code`` **or** ``role_name``.

    Lookup goes through ``resolve_role_ref`` so the read surface matches
    dispatch / wake / brief / chat_send / messages (all of which accept the
    display name). Ambiguous names raise with the candidate codes.
    """
    code = str(agent_code or "").strip()
    if not code:
        raise ValidationError("agent_code is required")
    role = resolve_role_ref(code)
    code = role.agent_code
    result = _role_detail(role)
    lim = max(0, min(int(recent_limit), 50))
    if lim:
        inits = ProactiveRepository.list_initiatives(role_agent_code=code, limit=lim)
        result["recent_initiatives"] = [
            {
                "id": i.id,
                "title": i.title,
                "status": i.status.value,
                "result": _initiative_result(i.status),
                "action_type": i.action_type.value,
                "round_id": i.round_id,
                "created_at": i.created_at,
            }
            for i in inits
        ]
    return result


def _effective_bindings_applied(
    agent_row: dict[str, Any] | None,
    role_detail: dict[str, Any] | None,
) -> dict[str, Any]:
    """Effective tools/skills/MCP/knowledge after create or hire (for verification)."""
    agent = agent_row if isinstance(agent_row, dict) else {}
    detail = role_detail if isinstance(role_detail, dict) else {}
    cfg = detail.get("config") if isinstance(detail.get("config"), dict) else {}

    # Prefer create_agent's summary when present; overlay role-effective fields.
    applied = dict(agent.get("bindings_applied") or {}) if isinstance(agent.get("bindings_applied"), dict) else {}

    tools = cfg.get("tools")
    if tools is None:
        tools = applied.get("tools", agent.get("tools"))
    skills = cfg.get("skills")
    if skills is None:
        skills = applied.get("skills", agent.get("skills"))
    mcp = applied.get("mcp_servers", agent.get("mcp_servers"))
    knowledge = cfg.get("knowledge_vault_ids")
    if knowledge is None:
        knowledge = applied.get("knowledge_vault_ids", agent.get("knowledge_vault_ids"))

    if "tools_mode" in applied:
        tools_mode = str(applied.get("tools_mode") or "empty")
    elif tools is None:
        tools_mode = "inherit_all"
    elif list(tools or []):
        tools_mode = "allowlist"
    else:
        tools_mode = "empty"

    pack = applied.get("capability_pack") or agent.get("capability_pack") or detail.get("capability_pack")
    summary: dict[str, Any] = {
        "tools_mode": tools_mode,
        "tools": tools,
        "skills": list(skills or []) if skills is not None else [],
        "mcp_servers": list(mcp or []) if mcp is not None else [],
        "knowledge_vault_ids": list(knowledge or []),
    }
    if pack:
        summary["capability_pack"] = pack
    # Keep semantics/hint from create when available.
    if applied.get("semantics"):
        summary["semantics"] = applied.get("semantics")
    if applied.get("hint"):
        summary["hint"] = applied.get("hint")
    return summary


def hire(data: dict[str, Any]) -> dict[str, Any]:
    """Hire an existing Agent as a duty employee (岗位). Does not create the Agent."""
    if not isinstance(data, dict):
        raise ValidationError("Hire payload must be a JSON object")
    agent_code = str(data.get("agent_code") or "").strip()
    if not agent_code:
        raise ValidationError("agent_code is required")

    existing = ProactiveRepository.get_role(agent_code)
    if existing:
        raise ConflictError(f"Role '{agent_code}' already exists")

    from evoflow.admin.agents import get_agent

    try:
        agent_row = get_agent(agent_code)
        agent_code = str(agent_row.get("agent_code") or agent_code).strip()
    except NotFoundError as e:
        raise ValidationError(f"Agent '{agent_code}' not found; create it with agents.create before hiring") from e

    detail = _hire_existing_agent(agent_code, agent_row, data)
    detail["bindings_applied"] = _effective_bindings_applied(agent_row, detail)
    return detail


def _coerce_responsibilities(value: Any) -> list[str]:
    """Coerce ``responsibilities`` to a list[str] split by line / entry — never by char.

    A bare string like ``"写代码\\n做测试"`` must become ``["写代码", "做测试"]``;
    passing the raw string to ``list[str]`` would explode it into single characters.
    """
    if value is None:
        return []
    if isinstance(value, str):
        return [line.strip() for line in value.splitlines() if line.strip()]
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            if isinstance(item, str) and "\n" in item:
                out.extend(part.strip() for part in item.splitlines() if part.strip())
            else:
                s = str(item or "").strip()
                if s:
                    out.append(s)
        return out
    s = str(value).strip()
    return [s] if s else []


def _slug_employee_code(role_name: str, explicit: str = "") -> str:
    """Build a valid agent_code (letters/digits/hyphens) for a new employee."""
    import uuid as uuid_mod

    raw = str(explicit or "").strip().lower()
    if raw:
        cleaned = re.sub(r"[^a-z0-9-]+", "-", raw).strip("-")
        cleaned = re.sub(r"-{2,}", "-", cleaned)
        if cleaned and re.match(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", cleaned):
            return cleaned[:64]
    # Prefer readable prefix from ascii letters in role_name; else emp-<hex>.
    letters = re.sub(r"[^a-z0-9]+", "-", str(role_name or "").lower()).strip("-")
    letters = re.sub(r"-{2,}", "-", letters)[:24].strip("-")
    suffix = uuid_mod.uuid4().hex[:8]
    if letters and re.match(r"^[a-z0-9]", letters):
        return f"{letters}-{suffix}"[:64]
    return f"emp-{suffix}"


def create_employee(data: dict[str, Any]) -> dict[str, Any]:
    """Create an employee in one step: ensure Agent capability pack, then hire.

    Product surface: 「加人」— callers should not require a prior Agents-page create.
    If ``agent_code`` already exists as an Agent and is not hired, only hire.
    If missing, create a custom Agent then hire.
    """
    import uuid as uuid_mod

    if not isinstance(data, dict):
        raise ValidationError("Create-employee payload must be a JSON object")

    # Nested ``config`` (same as update_role): flatten so kb_injection /
    # knowledge_vault_ids under config are not silently dropped on hire.
    data = dict(data)
    nested = data.pop("config", None)
    if isinstance(nested, dict):
        for k, v in nested.items():
            if k not in data:
                data[k] = v
    elif nested is not None:
        raise ValidationError("config must be an object when provided")

    role_name = str(data.get("role_name") or data.get("agent_name") or "").strip()
    if not role_name:
        raise ValidationError("role_name is required")

    from evoflow.admin.agents import create_agent, get_agent
    from evoflow.persistence import config_repositories as cfg_repo

    explicit_code = str(data.get("agent_code") or "").strip()
    agent_code = _slug_employee_code(role_name, explicit_code)

    # Resolve collisions for auto-generated codes.
    if not explicit_code:
        base = agent_code
        n = 0
        while cfg_repo.agent_exists(agent_code) or ProactiveRepository.get_role(agent_code):
            n += 1
            agent_code = f"{base}-{n}"[:64]
            if n > 50:
                agent_code = f"emp-{uuid_mod.uuid4().hex[:10]}"
                break
    elif ProactiveRepository.get_role(agent_code):
        raise ConflictError(f"员工「{agent_code}」已存在")

    from evoflow.proactive.employee_prompting.job import merge_duty_into_system_prompt

    # Name + prompt are agent-owned; merge legacy responsibilities into system_prompt.
    agent_display = str(data.get("agent_name") or role_name).strip() or role_name
    prompt_raw = str(data.get("system_prompt") or "").strip()
    legacy_resp = _coerce_responsibilities(data.get("responsibilities"))
    merged_prompt = merge_duty_into_system_prompt(prompt_raw, legacy_resp)

    created_agent = False
    try:
        agent_row = get_agent(agent_code)
    except NotFoundError:
        agent_payload = {
            "agent_code": agent_code,
            "agent_name": agent_display,
            "description": str(data.get("description") or "").strip() or f"员工：{agent_display}",
            "agent_type": "custom",
            "soul": str(data.get("soul") or data.get("soul_md") or "").strip(),
        }
        if merged_prompt:
            agent_payload["system_prompt"] = merged_prompt
        if data.get("model") is not None or data.get("model_name") is not None:
            agent_payload["model"] = str(data.get("model") or data.get("model_name") or "").strip()
        # Pass through binding keys (including explicit null) so agents.create
        # can distinguish omit vs tools:null (inherit-all).
        if "skills" in data:
            agent_payload["skills"] = data.get("skills")
        if "tools" in data:
            agent_payload["tools"] = data.get("tools")
        if "mcp_servers" in data:
            agent_payload["mcp_servers"] = data.get("mcp_servers")
        if "knowledge_vault_ids" in data:
            agent_payload["knowledge_vault_ids"] = data.get("knowledge_vault_ids")
        if data.get("tags") is not None:
            agent_payload["tags"] = data.get("tags")
        # Capability pack + create-time guards (consumed by create_agent).
        for key in (
            "capability_pack",
            "capabilityPack",
            "tools_extra",
            "toolsExtra",
            "confirm_inherit_all",
            "confirmInheritAll",
            "confirm_wide_tools",
            "confirmWideTools",
        ):
            if key in data:
                agent_payload[key] = data.get(key)
        # Employee path: forbid tools:null unless confirm_inherit_all=true.
        # Skip create_agent's auto-hire — we hire below with full role payload.
        agent_payload["as_employee"] = False
        agent_row = create_agent(agent_payload, forbid_inherit_all=True)
        created_agent = True
        agent_code = str(agent_row.get("agent_code") or agent_code).strip()
    else:
        # 同 agent_code 的 agent 已存在：保留其已有 soul / description / tools / skills 等。
        # 仅在 agent 尚无 system_prompt 且本次带了合并提示词时补写，不覆盖已有正文。
        existing_sp = str(agent_row.get("system_prompt") or "").strip()
        if merged_prompt and not existing_sp:
            try:
                from evoflow.admin import agents as agents_admin

                agents_admin.update_agent(agent_code, {"system_prompt": merged_prompt})
                agent_row = {**agent_row, "system_prompt": merged_prompt}
            except Exception:
                logger.debug(
                    "employees.create: fill empty agent system_prompt skipped code=%s",
                    agent_code,
                    exc_info=True,
                )

    hire_payload = dict(data)
    hire_payload["agent_code"] = agent_code
    # Keep role_name in sync with agent display name (compat field).
    hire_payload["role_name"] = agent_display
    # Duties live on agent system_prompt now.
    hire_payload["responsibilities"] = []
    hire_payload.pop("system_prompt", None)
    # Create-time-only keys (pack / confirm) must not leak into hire config.
    for key in (
        "capability_pack",
        "capabilityPack",
        "tools_extra",
        "toolsExtra",
        "confirm_inherit_all",
        "confirmInheritAll",
        "confirm_wide_tools",
        "confirmWideTools",
        "agent_name",
        "description",
        "soul",
    ):
        hire_payload.pop(key, None)
    detail = _hire_existing_agent(agent_code, agent_row, hire_payload)
    detail["agent_created"] = created_agent
    if isinstance(agent_row, dict) and agent_row.get("capability_pack"):
        detail["capability_pack"] = agent_row.get("capability_pack")
    if isinstance(agent_row, dict) and agent_row.get("hint"):
        detail["hint"] = agent_row.get("hint")
    if isinstance(agent_row, dict) and agent_row.get("warning"):
        detail["warning"] = agent_row.get("warning")
    elif created_agent:
        detail["hint"] = (
            (detail.get("hint") or "")
            + " 能力包：platform agents.bindings → packs（research|writer|duty|coding|none）。"
        ).strip()
    # Always attach an effective bindings snapshot so callers can verify what landed.
    detail["bindings_applied"] = _effective_bindings_applied(agent_row, detail)
    return detail


def _safe_kb_injection(raw: Any) -> dict[str, Any]:
    """Validate kb_injection payload through KbInjectionConfig.from_dict.

    Returns an empty dict when input is missing. Invalid payloads raise
    ``ValidationError`` — silent ``{}`` used to make hire look successful while
    the live middleware kept defaults (auto / top_k=24).
    """
    if not raw:
        return {}
    if not isinstance(raw, dict):
        raise ValidationError("kb_injection must be an object")
    try:
        from evoflow.config.agents_config import KbInjectionConfig

        return KbInjectionConfig.from_dict(raw).to_dict()
    except ValidationError:
        raise
    except Exception as exc:
        raise ValidationError(f"kb_injection invalid: {exc}") from exc


def _persist_agent_kb_injection(agent_code: str, kb_injection: dict[str, Any]) -> None:
    """Mirror the kb_injection block into ``evoflow_agents.extra_json``.

    Read by ``KbInjectionMiddleware`` via ``KbInjectionConfig.from_dict``.
    Raises ``ValidationError`` on failure so hire/update cannot silently leave
    the agent mirror on defaults while the role config looks updated.
    """
    code = str(agent_code or "").strip().lower()
    if not code:
        raise ValidationError("kb_injection mirror requires agent_code")
    from evoflow.config.agents_config import KbInjectionConfig, get_agent_kb_injection_config
    from evoflow.persistence import config_repositories as cfg_repo

    wanted = KbInjectionConfig.from_dict(kb_injection or {}).to_dict()
    existing = cfg_repo.get_agent_extra_json(code) or {}
    merged = dict(existing)
    merged["kb_injection"] = wanted
    ok = cfg_repo.upsert_agent_extra_json(code, merged)
    if not ok:
        raise ValidationError(
            f"kb_injection 写入 agent「{code}」失败（evoflow_agents 无此行或 UPDATE 未生效）；"
            "请确认 agent 已创建后再 hire。"
        )
    # Read-after-write: middleware reads this path — refuse silent defaults.
    got = get_agent_kb_injection_config(code).to_dict()
    if got.get("mode") != wanted.get("mode") or int(got.get("top_k") or 0) != int(
        wanted.get("top_k") or 0
    ):
        raise ValidationError(
            f"kb_injection 镜像校验失败 agent={code}：期望 mode={wanted.get('mode')} "
            f"top_k={wanted.get('top_k')}，读回 mode={got.get('mode')} top_k={got.get('top_k')}"
        )


def _persist_agent_kb_vault_ids(agent_code: str, vault_ids: list[str]) -> None:
    """Mirror role-bound vault IDs into agent ``extra_json`` **and** ``AgentConfig``.

    Role config and agent config are separate stores; hire/update lands on
    ProactiveRoleConfig first. KbInjectionMiddleware reads agent-side IDs, so we
    mirror both extra_json (authoritative for live reads) and AgentConfig so
    removals cannot linger via the old union fallback.
    """
    code = str(agent_code or "").strip().lower()
    if not code:
        return
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in list(vault_ids or []):
        v = str(raw or "").strip()
        if v and v not in seen:
            seen.add(v)
            cleaned.append(v)
    try:
        from evoflow.persistence import config_repositories as cfg_repo

        existing = cfg_repo.get_agent_extra_json(code) or {}
        merged = dict(existing)
        merged["knowledge_vault_ids"] = cleaned
        cfg_repo.upsert_agent_extra_json(code, merged)
    except Exception:
        logger.warning("persist agent kb vault_ids failed code=%s", code, exc_info=True)
    try:
        from evoflow.config.agents_config import load_agent_config, save_agent_config

        cfg = load_agent_config(code)
        data = cfg.model_dump(mode="python", exclude={"name"})
        data["knowledge_vault_ids"] = cleaned
        save_agent_config(code, data)
    except Exception:
        logger.warning("persist agent kb vault_ids on AgentConfig failed code=%s", code, exc_info=True)


def backfill_agent_kb_vault_ids() -> dict[str, int]:
    """One-shot: mirror every existing ProactiveRole's knowledge_vault_ids into the agent extra_json.

    Idempotent and safe to call on every startup. Walks ProactiveRepository.list_roles(),
    copies ``config.knowledge_vault_ids`` into ``evoflow_agents.extra_json['knowledge_vault_ids']``
    so the live KbInjectionMiddleware sees them without requiring a role edit.

    Returns counts: ``{"synced": int, "skipped": int, "errors": int}``.
    """
    summary: dict[str, int] = {"synced": 0, "skipped": 0, "errors": 0}
    try:
        from evoflow.proactive.repositories import ProactiveRepository

        roles = ProactiveRepository.list_roles() or []
    except Exception as exc:
        logger.warning("backfill_agent_kb_vault_ids: list_roles failed: %s", exc, exc_info=True)
        summary["errors"] += 1
        return summary

    for role in roles:
        try:
            code = str(getattr(role, "agent_code", "") or "").strip().lower()
            if not code:
                summary["skipped"] += 1
                continue
            cfg = getattr(role, "config", None)
            if cfg is None:
                summary["skipped"] += 1
                continue
            vault_ids = list(getattr(cfg, "knowledge_vault_ids", None) or [])
            _persist_agent_kb_vault_ids(code, vault_ids)
            summary["synced"] += 1
        except Exception:
            logger.warning(
                "backfill_agent_kb_vault_ids: role %s failed",
                getattr(role, "agent_code", "?"),
                exc_info=True,
            )
            summary["errors"] += 1
    return summary


def _hire_existing_agent(
    agent_code: str,
    agent_row: dict[str, Any],
    data: dict[str, Any],
) -> dict[str, Any]:
    try:
        initial_status = normalize_role_status(data.get("status") or "active")
    except ValueError as e:
        raise ValidationError(str(e)) from e

    role_name = str(data.get("role_name") or "").strip() or str(agent_row.get("agent_name") or agent_code)
    position_code = str(data.get("position_code") or "").strip()
    from evoflow.proactive.schedule import SCHEDULE_OFF

    # 新建默认关闭巡检：可启用后聊天/派活，有明确节奏再开频率。
    heartbeat = str(
        data.get("heartbeat_schedule") or data.get("heartbeat_rrule") or SCHEDULE_OFF
    ).strip()
    from evoflow.proactive.prompt import validate_agent_knowledge_ids

    # knowledge_vault_ids: omit → inherit Agent bindings; explicit [] clears.
    try:
        if "knowledge_vault_ids" in data:
            vault_ids = validate_agent_knowledge_ids(list(data.get("knowledge_vault_ids") or []))
        else:
            vault_ids = validate_agent_knowledge_ids(
                list(agent_row.get("knowledge_vault_ids") or [])
            )
    except ValueError as e:
        raise ValidationError(str(e)) from e

    # Auto-populate from Agent config if not provided in hire payload
    agent_soul = str(agent_row.get("soul") or "").strip()
    agent_skills = list(agent_row.get("skills") or [])
    agent_model = str(agent_row.get("model") or "").strip()

    # soul_md: prefer payload, fallback to agent's soul
    soul_md_value = str(data.get("soul_md") or "").strip()
    if not soul_md_value and agent_soul:
        soul_md_value = agent_soul

    # skills: prefer payload, fallback to agent's skills (never invent defaults here)
    explicit_skills = "skills" in data and data.get("skills") is not None
    skills_value = list(data.get("skills") or []) if explicit_skills else list(agent_skills)
    agent_tools = list(agent_row.get("tools") or [])

    model_name_value = str(data.get("model_name") or "").strip() or agent_model

    # Inherit from Agent unless hire payload explicitly set capability fields.
    inherit = not (explicit_skills or bool(str(data.get("soul_md") or "").strip()))

    # Duties also live on agent system_prompt (## 岗位职责). Merge into Agent,
    # but keep the list on role.config so org-pack declarations survive in config_json.
    legacy_resp = _coerce_responsibilities(data.get("responsibilities"))
    if legacy_resp:
        try:
            from evoflow.admin import agents as agents_admin
            from evoflow.proactive.employee_prompting.job import replace_duty_in_system_prompt

            existing_sp = str(agent_row.get("system_prompt") or "").strip()
            merged_sp = replace_duty_in_system_prompt(existing_sp, legacy_resp)
            if merged_sp != existing_sp:
                agents_admin.update_agent(agent_code, {"system_prompt": merged_sp or None})
                agent_row = {**agent_row, "system_prompt": merged_sp}
        except Exception:
            logger.debug(
                "hire: merge responsibilities into system_prompt skipped code=%s",
                agent_code,
                exc_info=True,
            )

    # Capability allowlists: prefer hire payload, else inherit Agent.
    hire_mcp = data.get("mcp_servers") if "mcp_servers" in data else None
    if hire_mcp is None:
        hire_mcp = list(agent_row.get("mcp_servers") or [])
    else:
        hire_mcp = [str(x).strip() for x in (hire_mcp or []) if str(x).strip()]

    hire_tools = data.get("tools") if "tools" in data else None
    if hire_tools is None:
        hire_tools = list(agent_tools) if agent_tools is not None else None
    elif hire_tools is not None:
        hire_tools = [str(x).strip() for x in (hire_tools or []) if str(x).strip()]

    # 0 = no wall-clock cap (engine treats falsy as unlimited). Never use ``or 300``:
    # that forced a 5min kill and also turned an explicit 0 into 300.
    _raw_timeout = data.get("timeout_seconds")
    timeout_seconds_value = (
        int(_raw_timeout) if _raw_timeout is not None and str(_raw_timeout).strip() != "" else 0
    )

    config = ProactiveRoleConfig(
        responsibilities=list(legacy_resp),
        workspace_path=_validate_workspace_path(data.get("workspace_path")),
        knowledge_vault_ids=vault_ids,
        mcp_servers=list(hire_mcp or []),
        kpis=list(data.get("kpis") or []),
        autonomy_level=_parse_autonomy(data.get("autonomy_level")),
        max_initiatives_per_cycle=int(data.get("max_initiatives_per_cycle") or 3),
        risk_threshold=_parse_risk(data.get("risk_threshold")),
        risk_threshold_enabled=bool(data.get("risk_threshold_enabled", False)),
        approval_channels=list(data.get("approval_channels") or ["desktop"]),
        approval_timeout_minutes=int(data.get("approval_timeout_minutes") or 30),
        soul_md=soul_md_value,
        think_mode=str(data.get("think_mode") or "agent_loop").strip() or "agent_loop",
        thinking_enabled=None if data.get("thinking_enabled") is None else bool(data.get("thinking_enabled")),
        model_name=model_name_value,
        max_turns=int(data.get("max_turns") or 10),
        timeout_seconds=timeout_seconds_value,
        skills=skills_value,
        kb_injection=_safe_kb_injection(data.get("kb_injection")),
        work_schedule_enabled=bool(data.get("work_schedule_enabled", True)),
        work_start_hour=int(data.get("work_start_hour") if data.get("work_start_hour") is not None else 9),
        work_end_hour=int(data.get("work_end_hour") if data.get("work_end_hour") is not None else 20),
        approval_timeout_by_type=dict(data.get("approval_timeout_by_type") or {}),
        daily_budget_usd=float(data.get("daily_budget_usd") or 0.0),
        per_run_budget_usd=float(data.get("per_run_budget_usd") or 0.0),
        budget_exceed_policy=str(data.get("budget_exceed_policy") or "skip_patrol").strip() or "skip_patrol",
        reports_to=_normalize_reports_to(agent_code, data.get("reports_to")),
        memory_enabled=_role_memory_enabled_from_hire_data(data),
        inject_user_profile=None if data.get("inject_user_profile") is None else bool(data.get("inject_user_profile")),
        inject_skills=None if data.get("inject_skills") is None else bool(data.get("inject_skills")),
        inject_kb=None if data.get("inject_kb") is None else bool(data.get("inject_kb")),
        inject_soul=None if data.get("inject_soul") is None else bool(data.get("inject_soul")),
        extra_context={
            "agent_description": str(agent_row.get("description") or ""),
            "agent_tags": list(agent_row.get("tags") or []),
            "agent_tools": hire_tools if hire_tools is not None else agent_tools,
            **({"override_capabilities": True} if not inherit else {}),
        },
    )

    now = utc_now_iso_z()
    role = ProactiveRole(
        agent_code=agent_code,
        role_name=role_name,
        position_code=position_code,
        department=str(data.get("department") or ""),
        config=config,
        heartbeat_rrule="",
        heartbeat_schedule="",
        status=initial_status,
        next_heartbeat_at=None,
        created_at=now,
        updated_at=now,
    )
    from evoflow.proactive.schedule import apply_schedule_input, compute_next_duty_iso

    apply_schedule_input(
        role,
        heartbeat_schedule=heartbeat,
        heartbeat_rrule=str(data.get("heartbeat_rrule") or "").strip() or None,
    )
    if initial_status == "active":
        role.next_heartbeat_at = compute_next_duty_iso(role)
    ProactiveRepository.save_role(role)

    # Read-after-write: never report create/hire success if the roster row is missing.
    # (Observed: agents.create-looking success with empty 花名册 until a later hire.)
    verified = ProactiveRepository.get_role(agent_code)
    if not verified:
        raise ValidationError(
            f"员工岗位「{agent_code}」写入后花名册读回失败；请重试 employees.hire "
            f"（confirm=true）或检查 evoflow.db / 进程是否指向同一数据库。"
        )

    # Best-effort: keep department catalog membership in sync.
    dept_name = str(data.get("department") or "").strip()
    if dept_name:
        try:
            from evoflow.proactive.departments import DepartmentRepository

            DepartmentRepository.ensure_from_roles()
            dept = DepartmentRepository.get_by_name(dept_name)
            if dept:
                listed = DepartmentRepository.list_departments(with_members=True)
                cur = next((d for d in listed if d.get("id") == dept.get("id")), None)
                codes = [str(m.get("agent_code") or "").strip() for m in (cur or {}).get("members") or [] if str(m.get("agent_code") or "").strip()]
                if agent_code not in codes:
                    codes.append(agent_code)
                    DepartmentRepository.set_members(str(dept["id"]), codes)
        except Exception:
            logger.debug("create_employee: dept sync skipped", exc_info=True)

    # Mirror capability + turn limit onto Agent (runtime MCP/tools + agents.max_turns).
    agent_patch: dict[str, Any] = {}
    if "mcp_servers" in data:
        agent_patch["mcp_servers"] = list(hire_mcp or [])
    if "tools" in data and hire_tools is not None:
        agent_patch["tools"] = list(hire_tools)
    if data.get("max_turns") is not None:
        try:
            agent_patch["max_turns"] = int(data.get("max_turns"))
        except (TypeError, ValueError):
            pass
    if agent_patch:
        try:
            from evoflow.admin import agents as agents_admin

            agents_admin.update_agent(agent_code, agent_patch)
        except Exception:
            logger.debug(
                "hire: mirror mcp/tools/max_turns to agent skipped code=%s",
                agent_code,
                exc_info=True,
            )

    # Mirror kb_injection into agent's extra_json (per-employee toggle).
    if data.get("kb_injection") is not None or config.kb_injection:
        _persist_agent_kb_injection(
            role.agent_code, dict(data.get("kb_injection") or config.kb_injection or {}),
        )
    # Mirror knowledge_vault_ids into extra_json so the live middleware sees them.
    _persist_agent_kb_vault_ids(role.agent_code, list(config.knowledge_vault_ids or []))
    try:
        from evoflow.config.agents_config import invalidate_agent_config_cache

        invalidate_agent_config_cache(role.agent_code)
    except Exception:
        pass

    detail = _role_detail(verified)
    notice = _org_notice_for_role(verified)
    detail["org_notice"] = notice
    detail["org_wiring"] = notice  # compat alias for earlier clients / guides
    return detail


def update_role(agent_code: str, data: dict[str, Any]) -> dict[str, Any]:
    """Partial update of duty role / 岗位配置."""
    code = str(agent_code or "").strip()
    if not code:
        raise ValidationError("agent_code is required")
    if not isinstance(data, dict):
        raise ValidationError("Update payload must be a JSON object")
    role = ProactiveRepository.get_role(code)
    if not role:
        raise NotFoundError(f"Role '{code}' not found")

    # Nested ``config`` object: flatten into top-level keys (top-level wins).
    data = dict(data)
    nested = data.pop("config", None)
    if isinstance(nested, dict):
        for k, v in nested.items():
            if k not in data:
                data[k] = v
    elif nested is not None:
        raise ValidationError("config must be an object when provided")

    unknown = [
        k
        for k in data
        if k not in _UPDATE_KEYS and k != "agent_code" and k not in _RUNTIME_INJECTED_KEYS
    ]
    # Allow unknown keys to be ignored (forward compatible) — only warn via skip

    if data.get("role_name") is not None:
        role.role_name = str(data["role_name"] or "").strip() or role.role_name
    if data.get("agent_name") is not None:
        # Canonical display name: sync role_name + agent.agent_name
        an = str(data.get("agent_name") or "").strip()
        if an:
            role.role_name = an
            try:
                from evoflow.admin import agents as agents_admin

                agents_admin.update_agent(code, {"agent_name": an})
            except Exception:
                logger.debug("employees.update: agent_name mirror skipped code=%s", code, exc_info=True)
    if data.get("position_code") is not None:
        role.position_code = str(data["position_code"] or "").strip()
    if data.get("department") is not None:
        role.department = str(data.get("department") or "")
    if data.get("status") is not None:
        try:
            role.status = normalize_role_status(data.get("status"))
        except ValueError as e:
            raise ValidationError(str(e)) from e

    schedule_changed = False
    if data.get("heartbeat_schedule") is not None or data.get("heartbeat_rrule") is not None:
        from evoflow.proactive.schedule import apply_schedule_input

        schedule_changed = apply_schedule_input(
            role,
            heartbeat_schedule=str(data.get("heartbeat_schedule") or "").strip() or None,
            heartbeat_rrule=str(data.get("heartbeat_rrule") or "").strip() or None if data.get("heartbeat_rrule") is not None else None,
        )

    cfg = role.config
    # Persist description on role extra + linked Agent (CORE-EMP-03).
    if data.get("description") is not None:
        desc = str(data.get("description") or "").strip()
        extra = dict(cfg.extra_context or {}) if isinstance(cfg.extra_context, dict) else {}
        extra["agent_description"] = desc
        cfg.extra_context = extra
        try:
            from evoflow.admin import agents as agents_admin

            agents_admin.update_agent(code, {"description": desc})
        except Exception:
            logger.debug("employees.update: agent description mirror skipped code=%s", code, exc_info=True)

    # Prompt single-source: system_prompt on agent; duties are the ``## 岗位职责``
    # section inside it. Use REPLACE (not append-once merge) so a second edit of
    # responsibilities actually lands — merge_duty_* returns early when the
    # section already exists, which silently dropped every update after create.
    from evoflow.proactive.employee_prompting.job import replace_duty_in_system_prompt

    incoming_prompt = None
    if data.get("system_prompt") is not None:
        incoming_prompt = str(data.get("system_prompt") or "").strip()
    incoming_resp = None
    if data.get("responsibilities") is not None:
        incoming_resp = _coerce_responsibilities(data.get("responsibilities"))

    if incoming_prompt is not None or incoming_resp is not None:
        try:
            from evoflow.admin import agents as agents_admin
            from evoflow.config.agents_config import load_agent_config

            existing_sp = ""
            try:
                agent_cfg = load_agent_config(code)
                if agent_cfg and agent_cfg.system_prompt:
                    existing_sp = str(agent_cfg.system_prompt).strip()
            except Exception:
                existing_sp = ""
            base_sp = incoming_prompt if incoming_prompt is not None else existing_sp
            if incoming_resp is not None:
                # Duties sent → they own the section (empty list clears it).
                merged = replace_duty_in_system_prompt(base_sp, incoming_resp)
            elif incoming_prompt is not None:
                # Only the prose changed; keep the prompt exactly as written.
                merged = incoming_prompt
            else:
                merged = existing_sp
            if merged != existing_sp:
                agents_admin.update_agent(code, {"system_prompt": merged or None})
        except Exception:
            logger.debug("employees.update: system_prompt merge skipped code=%s", code, exc_info=True)
        # Keep duties on role.config as well (org-pack / UI round-trip).
        if incoming_resp is not None:
            cfg.responsibilities = list(incoming_resp)
    if data.get("workspace_path") is not None:
        cfg.workspace_path = _validate_workspace_path(data.get("workspace_path"))
    if data.get("knowledge_vault_ids") is not None:
        from evoflow.proactive.prompt import validate_agent_knowledge_ids

        try:
            cfg.knowledge_vault_ids = validate_agent_knowledge_ids(list(data.get("knowledge_vault_ids") or []))
        except ValueError as e:
            raise ValidationError(str(e)) from e
    if data.get("kb_injection") is not None:
        from evoflow.config.agents_config import KbInjectionConfig

        cfg.kb_injection = KbInjectionConfig.from_dict(data.get("kb_injection") or {}).to_dict()
        _mark_employee_override(cfg, override=True)
    if data.get("kpis") is not None:
        cfg.kpis = list(data.get("kpis") or [])
    if data.get("autonomy_level") is not None:
        cfg.autonomy_level = _parse_autonomy(data.get("autonomy_level"))
    if data.get("max_initiatives_per_cycle") is not None:
        cfg.max_initiatives_per_cycle = int(data["max_initiatives_per_cycle"])
    if data.get("risk_threshold") is not None:
        cfg.risk_threshold = _parse_risk(data.get("risk_threshold"))
    if data.get("risk_threshold_enabled") is not None:
        cfg.risk_threshold_enabled = bool(data.get("risk_threshold_enabled"))
    if data.get("approval_channels") is not None:
        cfg.approval_channels = list(data.get("approval_channels") or [])
    if data.get("approval_timeout_minutes") is not None:
        cfg.approval_timeout_minutes = int(data["approval_timeout_minutes"])
    if data.get("soul_md") is not None:
        cfg.soul_md = str(data.get("soul_md") or "")
        _mark_employee_override(cfg, override=True)
    if data.get("think_mode") is not None:
        cfg.think_mode = str(data.get("think_mode") or "agent_loop").strip() or "agent_loop"
    if "thinking_enabled" in data:
        val = data.get("thinking_enabled")
        cfg.thinking_enabled = None if val is None else bool(val)
    if data.get("model_name") is not None:
        cfg.model_name = str(data.get("model_name") or "").strip()
        _mark_employee_override(cfg, override=True)
    if data.get("max_turns") is not None:
        cfg.max_turns = int(data["max_turns"])
    if data.get("timeout_seconds") is not None:
        cfg.timeout_seconds = int(data["timeout_seconds"])
    if data.get("skills") is not None:
        cfg.skills = list(data.get("skills") or [])
        _mark_employee_override(cfg, override=True)
    if data.get("work_schedule_enabled") is not None:
        cfg.work_schedule_enabled = bool(data["work_schedule_enabled"])
    if data.get("work_start_hour") is not None:
        cfg.work_start_hour = int(data["work_start_hour"])
    if data.get("work_end_hour") is not None:
        cfg.work_end_hour = int(data["work_end_hour"])
    if data.get("approval_timeout_by_type") is not None:
        cfg.approval_timeout_by_type = dict(data.get("approval_timeout_by_type") or {})
    if data.get("daily_budget_usd") is not None:
        cfg.daily_budget_usd = float(data["daily_budget_usd"])
    if data.get("per_run_budget_usd") is not None:
        cfg.per_run_budget_usd = float(data["per_run_budget_usd"])
    if data.get("budget_exceed_policy") is not None:
        pol = str(data.get("budget_exceed_policy") or "skip_patrol").strip().lower() or "skip_patrol"
        if pol not in ("skip_patrol", "pause_role", "notify_only"):
            raise ValueError("budget_exceed_policy must be skip_patrol|pause_role|notify_only")
        cfg.budget_exceed_policy = pol

    if "memory_enabled" in data:
        cfg.memory_enabled = bool(data.get("memory_enabled"))
    elif "inject_memory" in data or "inject_assets" in data:
        if data.get("inject_memory") is False or data.get("inject_assets") is False:
            cfg.memory_enabled = False
        elif data.get("inject_memory") is True or data.get("inject_assets") is True:
            cfg.memory_enabled = True
    if "inject_user_profile" in data:
        val = data.get("inject_user_profile")
        cfg.inject_user_profile = None if val is None else bool(val)
    if "inject_skills" in data:
        val = data.get("inject_skills")
        cfg.inject_skills = None if val is None else bool(val)
    if "inject_kb" in data:
        val = data.get("inject_kb")
        cfg.inject_kb = None if val is None else bool(val)
    if "inject_soul" in data:
        val = data.get("inject_soul")
        cfg.inject_soul = None if val is None else bool(val)

    if "reports_to" in data:
        cfg.reports_to = _normalize_reports_to(code, data.get("reports_to"))
    # Legacy dnd_* → work schedule (only as fallback when new field is not passed)
    if data.get("work_schedule_enabled") is None and data.get("dnd_enabled") is not None:
        cfg.work_schedule_enabled = bool(data["dnd_enabled"])
    if data.get("work_start_hour") is None and data.get("dnd_end_hour") is not None:
        cfg.work_start_hour = int(data["dnd_end_hour"])
    if data.get("work_end_hour") is None and data.get("dnd_start_hour") is not None:
        cfg.work_end_hour = int(data["dnd_start_hour"])

    role.config = cfg
    role.updated_at = utc_now_iso_z()
    if schedule_changed:
        from evoflow.proactive.schedule import compute_next_duty_iso

        role.next_heartbeat_at = compute_next_duty_iso(role)
    ProactiveRepository.save_role(role)

    # Mirror kb_injection from role.config into agent's extra_json so the
    # KbInjectionMiddleware can read it on every model call.
    if data.get("kb_injection") is not None:
        _persist_agent_kb_injection(role.agent_code, dict(cfg.kb_injection or {}))
    # Mirror knowledge_vault_ids so the live middleware sees the role's bound vaults.
    if data.get("knowledge_vault_ids") is not None:
        _persist_agent_kb_vault_ids(role.agent_code, list(cfg.knowledge_vault_ids or []))
    # Mirror skills onto AgentConfig — skill allowlist reads Agent, not only ProactiveRoleConfig.
    if data.get("skills") is not None:
        try:
            from evoflow.admin import agents as agents_admin

            agents_admin.update_agent(role.agent_code, {"skills": list(cfg.skills or [])})
        except Exception:
            logger.exception(
                "Failed to mirror employee skills onto agent code=%s",
                role.agent_code,
            )
    # Capability bindings (tools / mcp_servers) live on the Agent, not on the role
    # config. Mirroring them here makes ``employees.update`` the one-stop write for
    # a post's capabilities — previously they fell into ``ignored_keys`` with no
    # hint, so callers believed the allowlist had changed when it had not.
    agent_patch: dict[str, Any] = {}
    if data.get("tools") is not None:
        agent_patch["tools"] = list(data.get("tools") or [])
    if data.get("mcp_servers") is not None:
        agent_patch["mcp_servers"] = list(data.get("mcp_servers") or [])
    if agent_patch:
        from evoflow.admin import agents as agents_admin

        try:
            agents_admin.update_agent(role.agent_code, dict(agent_patch))
        except ValidationError:
            raise  # bad tool / server name → tell the caller, don't swallow it
        except NotFoundError as exc:
            raise ValidationError(
                f"本岗未绑定智能体（{role.agent_code}），无法设置 tools / mcp_servers 白名单；"
                "请先建智能体或用 employees.create 一次带齐"
            ) from exc
        except Exception as exc:
            raise ValidationError(
                f"能力白名单写入失败：{exc}（tools / mcp_servers 存于智能体侧，可改用 agents.update）"
            ) from exc
    try:
        from evoflow.admin.agents import refresh_agent_runtime_after_capability_change

        refresh_agent_runtime_after_capability_change(role.agent_code)
    except Exception:
        try:
            from evoflow.config.agents_config import invalidate_agent_config_cache

            invalidate_agent_config_cache(role.agent_code)
        except Exception:
            pass

    out = _role_detail(role)
    notice = _org_notice_for_role(role)
    out["org_notice"] = notice
    out["org_wiring"] = notice  # compat
    if unknown:
        out["ignored_keys"] = unknown
    return out


def pause_role(agent_code: str) -> dict[str, Any]:
    code = str(agent_code or "").strip()
    role = ProactiveRepository.get_role(code)
    if not role:
        raise NotFoundError(f"Role '{code}' not found")
    role.status = "paused"
    role.config.auto_patrol_suspended = True
    role.next_heartbeat_at = None
    role.updated_at = utc_now_iso_z()
    ProactiveRepository.save_role(role)
    gw = _try_gateway_put(f"/roles/{code}/pause")
    return {
        "ok": True,
        "agent_code": code,
        "status": "paused",
        "gateway_notified": gw is not None,
    }


def stop_role(agent_code: str) -> dict[str, Any]:
    """Cancel in-flight work and suspend scheduled auto-patrol until resume."""
    code = str(agent_code or "").strip()
    role = ProactiveRepository.get_role(code)
    if not role:
        raise NotFoundError(f"Role '{code}' not found")
    gw = _fetch_gateway_status()
    busy_codes = {str(row.get("agent_code") or "").strip() for row in (list(gw.get("busy_roles") or []) if gw else []) if isinstance(row, dict)}
    was_busy = code in busy_codes
    gw_resp = _try_gateway_post(f"/roles/{code}/stop")
    # Always suspend auto-patrol; ``stopped`` only means an in-flight round was interrupted (CORE-EMP-05).
    role.config.auto_patrol_suspended = True
    role.next_heartbeat_at = None
    role.updated_at = utc_now_iso_z()
    ProactiveRepository.save_role(role)
    return {
        "ok": True,
        "agent_code": code,
        "status": role.status,
        "stopped": was_busy,
        "was_busy": was_busy,
        "auto_patrol_suspended": True,
        "patrol_suspended": True,
        "gateway_notified": gw_resp is not None,
        **(gw_resp or {}),
    }


def _purge_im_bindings_for_role(agent_code: str) -> dict[str, bool]:
    """Drop Feishu/WeCom bot bindings + channel JSON accounts for a deleted role.

    ``employees.delete`` historically only wiped the proactive role row. Feishu
    ``channels.accounts`` / ``evoflow_bot_bindings`` survived, and a later
    channel restart re-migrated the zombie from stale memory (2026-11-08 /
    2026-11-10 product-support). Proactive HTTP delete already called Feishu
    cleanup; this mirrors that for the platform ``employees.delete`` path and
    also covers WeCom.
    """
    code = str(agent_code or "").strip()
    cleared = {"feishu": False, "wecom": False}
    if not code:
        return cleared
    try:
        from evoflow.proactive.feishu_binding import remove_role_account_from_channel as rm_feishu

        cleared["feishu"] = bool(rm_feishu(code))
    except Exception:
        logger.warning("employees.delete: feishu binding cleanup failed code=%s", code, exc_info=True)
    try:
        from evoflow.proactive.wecom_binding import remove_role_account_from_channel as rm_wecom

        cleared["wecom"] = bool(rm_wecom(code))
    except Exception:
        logger.warning("employees.delete: wecom binding cleanup failed code=%s", code, exc_info=True)
    # Stop dedicated WS instances so ``bound_accounts`` drops without a full Gateway restart.
    try:
        from evoflow.runtime.ports import get_channel_service

        service = get_channel_service()
        if service is not None and hasattr(service, "schedule_stop_account_instance"):
            for platform in ("feishu", "wecom"):
                service.schedule_stop_account_instance(platform, code)
    except Exception:
        logger.debug("employees.delete: stop account instance skipped code=%s", code, exc_info=True)
    return cleared


def delete_role(agent_code: str, *, delete_agent: bool = False) -> dict[str, Any]:
    """Remove a duty role (and optionally its Agent). Destructive (CORE-EMP-06)."""
    code = str(agent_code or "").strip()
    if not code:
        raise ValidationError("agent_code is required")
    role = ProactiveRepository.get_role(code)
    if not role:
        # Do NOT fall through to delete the Agent here: an agent row with this
        # code may never have been an employee, and ``employees.delete`` has no
        # mandate to remove it. Point at the owning surface instead.
        raise NotFoundError(
            f"Role '{code}' not found"
            + (
                "；若要删除同名**智能体**（不是岗位）请用 platform `agents.delete`。"
                if delete_agent
                else ""
            )
        )

    # IM bindings first (while role still exists for diagnostics); then role row.
    im_cleared = _purge_im_bindings_for_role(code)

    try:
        ok = ProactiveRepository.delete_role(code)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    agent_deleted = False
    if delete_agent:
        try:
            from evoflow.admin import agents as agents_admin

            agents_admin.delete_agent(code, confirm_cascade=False, keep_employee=True)
            agent_deleted = True
        except Exception as exc:
            logger.warning("employees.delete: role removed but agent delete failed code=%s: %s", code, exc)
    out: dict[str, Any] = {
        "ok": True,
        "deleted": bool(ok),
        "agent_code": code,
        "role_name": role.role_name,
        "agent_deleted": agent_deleted,
        "im_bindings_cleared": im_cleared,
    }
    # Tell the caller what a delete intentionally left behind, instead of leaving
    # it silent: the Agent row survives unless delete_agent=true, and the post's
    # workspace folder (outputs/uploads — real deliverables) is never auto-rm'd.
    residue: list[str] = []
    if not agent_deleted:
        residue.append(
            f"智能体 `{code}` 及其工具白名单仍保留（可再雇/复用）；"
            "要一并删除：本次调用重发并带 delete_agent=true，"
            "岗位已删后则用 platform `agents.delete`（employees.delete 只管岗位）"
        )
    ws = str((role.config.workspace_path if role.config else "") or "").strip()
    if ws:
        try:
            from pathlib import Path

            if Path(ws).exists():
                residue.append(f"岗位工作区未清理（内含真实产物，不自动删）：`{ws}`")
        except OSError:
            pass
    if residue:
        out["retained"] = residue
    return out


def resume_role(agent_code: str) -> dict[str, Any]:
    code = str(agent_code or "").strip()
    role = ProactiveRepository.get_role(code)
    if not role:
        raise NotFoundError(f"Role '{code}' not found")
    prev = role.status
    # ``stop`` keeps status=active and only sets the patrol latch + clears
    # next_heartbeat_at, so "already active" is NOT a no-op: a stopped role must
    # still be re-armed here, otherwise it looks on duty but never patrols.
    suspended = bool(getattr(role.config, "auto_patrol_suspended", False))
    missing_next = not str(role.next_heartbeat_at or "").strip()
    if prev == "active" and not suspended and not missing_next:
        return {
            "ok": True,
            "agent_code": code,
            "status": "active",
            "from_status": prev,
            "noop": True,
            "message": "Role is already active",
        }
    rearmed = prev == "active" and (suspended or missing_next)
    role.status = "active"
    role.config.auto_patrol_suspended = False
    role.updated_at = utc_now_iso_z()
    if not role.next_heartbeat_at:
        from evoflow.proactive.runner import compute_next_duty_iso

        role.next_heartbeat_at = compute_next_duty_iso(role) or None
    ProactiveRepository.save_role(role)
    out: dict[str, Any] = {
        "ok": True,
        "agent_code": code,
        "status": "active",
        "from_status": prev,
    }
    if rearmed:
        # Tell the caller we actually lifted a stop (not a plain 上岗).
        out["patrol_rearmed"] = True
        out["next_heartbeat_at"] = role.next_heartbeat_at
        if not role.next_heartbeat_at:
            # 巡检计划本来就是 off：解锁了但也排不出班，别让人以为会定时巡检。
            out["hint"] = (
                "已解除停岗，但该岗巡检计划为「关闭」，不会定时巡检；"
                "需要自动巡检请设 heartbeat_schedule（如 0 9,15 * * *）。"
            )
    return out


def _role_summary(role: ProactiveRole, *, busy_codes: set[str]) -> dict[str, Any]:
    from evoflow.proactive.org import role_org_key

    code = role.agent_code
    system_front_desk = False
    try:
        from evoflow.agents.xiaomi.identity import is_xiaomi_agent

        system_front_desk = is_xiaomi_agent(code)
    except Exception:
        system_front_desk = False

    # Pull agent_name for display fallback when role_name is empty.
    agent_name = ""
    try:
        from evoflow.admin.agents import get_agent

        agent_row = get_agent(code)
        agent_name = str(agent_row.get("agent_name") or "")
    except Exception:
        agent_name = ""

    return {
        "agent_code": code,
        "agent_name": agent_name,
        "role_name": role.role_name,
        "department": role.department,
        "status": role.status,
        "busy": code in busy_codes,
        "last_heartbeat_at": role.last_heartbeat_at,
        "next_heartbeat_at": role.next_heartbeat_at,
        "workspace_path": strip_unexpanded_placeholders(role.config.workspace_path or ""),
        "org_key": role_org_key(role),
        "responsibilities": list(role.config.responsibilities or [])[:8],
        "kpis": list(role.config.kpis or [])[:6],
        "system_front_desk": system_front_desk,
    }


def _initiative_brief(init: Initiative) -> dict[str, Any]:
    plan = init.action_plan if isinstance(init.action_plan, dict) else {}
    is_journal = str(plan.get("kind") or "") == "round_log"
    result = None
    if init.status == InitiativeStatus.COMPLETED:
        result = "success"
    elif init.status == InitiativeStatus.FAILED:
        result = "failure"
    return {
        "id": init.id,
        "title": init.title,
        "status": init.status.value,
        "result": result,
        "action_type": init.action_type.value,
        "is_journal": is_journal,
        "phase": str(plan.get("phase") or "") if is_journal else "",
        "incomplete": bool(plan.get("incomplete")) if is_journal else False,
        "round_id": init.round_id,
        "goal": (init.goal or "")[:200],
        "outcome": (init.outcome or "")[:300],
        "created_at": init.created_at,
    }


def _is_journal(init: Initiative) -> bool:
    plan = init.action_plan if isinstance(init.action_plan, dict) else {}
    return str(plan.get("kind") or "") == "round_log"


def _group_rounds(inits: list[Initiative]) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for init in inits:
        key = str(init.round_id or "").strip() or f"item:{init.id}"
        if key not in groups:
            groups[key] = {
                "round_id": init.round_id,
                "at": init.created_at,
                "goal": "",
                "outcome": "",
                "verdict": "in_progress",
                "items": [],
            }
            order.append(key)
        g = groups[key]
        g["items"].append(_initiative_brief(init))
        if init.created_at and (not g["at"] or init.created_at > g["at"]):
            g["at"] = init.created_at

    rounds: list[dict[str, Any]] = []
    for key in order:
        g = groups[key]
        briefs = g["items"]
        journals = [i for i in briefs if i.get("is_journal")]
        wrap = next((j for j in journals if j.get("phase") == "wrap_up"), None)
        if wrap is None and journals:
            wrap = journals[0]
        if wrap:
            g["goal"] = wrap.get("goal") or ""
            g["outcome"] = wrap.get("outcome") or ""
            if wrap.get("incomplete") or wrap.get("result") == "failure":
                g["verdict"] = "incomplete"
            elif wrap.get("phase") == "wrap_up":
                g["verdict"] = "done"
            else:
                g["verdict"] = "in_progress"
        actionable = [i for i in briefs if not i.get("is_journal")]
        g["item_count"] = len(actionable)
        g["pending_approval"] = sum(1 for i in actionable if i.get("status") == "pending_approval")
        g["journal_count"] = len(journals)
        # Drop full item payloads from default list — keep compact scorecard
        g["items"] = briefs[:12]
        rounds.append(g)

    rounds.sort(key=lambda r: str(r.get("at") or ""), reverse=True)
    return rounds


def _duty_journal_to_round(journal: dict[str, Any]) -> dict[str, Any]:
    """Map a duty/automation round journal → worklog ``rounds[]`` shape.

    ``list_duty_rounds_for_board`` yields initiative-shaped rows for runs that
    never created initiatives (dispatch / 手动巡检 / skipped patrol), so worklog
    used to report ``round_count=0`` for a day with real duty work.
    """
    plan = journal.get("action_plan") if isinstance(journal.get("action_plan"), dict) else {}
    rid = str(journal.get("round_id") or "").strip()
    status = str(journal.get("status") or "").strip().lower()
    verdict = {
        "executing": "in_progress",
        "completed": "done",
        "failed": "incomplete",
    }.get(status, "in_progress")
    skip = str(plan.get("skip_reason") or "").strip()
    if skip:
        verdict = "skipped"
    return {
        "round_id": rid or str(journal.get("id") or ""),
        "at": str(journal.get("created_at") or ""),
        "goal": str(journal.get("goal") or journal.get("title") or ""),
        "outcome": str(journal.get("outcome") or ""),
        "verdict": verdict,
        "source": str(plan.get("source") or "duty_run"),
        "trigger_source": str(plan.get("trigger_source") or ""),
        "scheduled": bool(plan.get("scheduled")),
        "skip_reason": skip,
        "run_id": str(plan.get("run_id") or ""),
        "session_key": str(plan.get("session_key") or journal.get("session_key") or ""),
        "msg_count": int(plan.get("msg_count") or 0),
        "tool_count": int(plan.get("tool_count") or 0),
        "item_count": 0,
        "pending_approval": 0,
        "journal_count": 0,
        "items": [],
    }


def _merge_duty_rounds(
    rounds: list[dict[str, Any]],
    agent_code: str,
    day_list: list[str],
    *,
    limit: int,
    fetch_limit: int | None = None,
) -> list[dict[str, Any]]:
    """Append duty-run rounds missing from the initiative-derived list."""
    try:
        from evoflow.proactive.duty_runs import list_duty_rounds_for_board

        journals = list_duty_rounds_for_board(
            agent_code, limit=max(1, min(int(fetch_limit or limit), 200))
        )
    except Exception:
        logger.debug("worklog: duty rounds merge failed agent=%s", agent_code, exc_info=True)
        return rounds
    if not journals:
        return rounds

    seen = {str(r.get("round_id") or "").strip() for r in rounds if r.get("round_id")}
    extra: list[dict[str, Any]] = []
    for j in journals:
        rid = str(j.get("round_id") or "").strip()
        if rid and rid in seen:
            continue
        at = str(j.get("created_at") or j.get("updated_at") or "")
        if not any(_timestamp_on_beijing_day(at, d) for d in day_list):
            continue
        if rid:
            seen.add(rid)
        extra.append(_duty_journal_to_round(j))
    if not extra:
        return rounds
    merged = list(rounds) + extra
    merged.sort(key=lambda r: str(r.get("at") or ""), reverse=True)
    return merged[: max(1, limit)]


def list_roles(*, status: str | None = None) -> dict[str, Any]:
    """Roster + pending approvals + busy (when Gateway is up)."""
    st = (status or "").strip() or None
    if st is not None:
        try:
            st = normalize_role_status(st)
        except ValueError as e:
            raise ValidationError(str(e)) from e
    all_roles = ProactiveRepository.list_roles(status=None)
    roles = [r for r in all_roles if (st is None or str(r.status or "").strip().lower() == st)]

    gw = _fetch_gateway_status()
    busy_rows = list(gw.get("busy_roles") or []) if gw else []
    busy_codes = {str(row.get("agent_code") or "").strip() for row in busy_rows if isinstance(row, dict) and str(row.get("agent_code") or "").strip()}
    pending = ProactiveRepository.list_pending_approvals()
    pending_by_role: Counter[str] = Counter()
    for a in pending:
        pending_by_role[a.role_agent_code] += 1

    # Roster-wide counters stay stable under status filter (CORE-EMP-04).
    all_summaries = [_role_summary(r, busy_codes=busy_codes) for r in all_roles]
    active_count = sum(1 for r in all_summaries if r.get("status") == "active")
    busy_count = sum(1 for r in all_summaries if r.get("busy"))

    items = []
    for role in roles:
        row = _role_summary(role, busy_codes=busy_codes)
        row["pending_approvals"] = int(pending_by_role.get(role.agent_code, 0))
        items.append(row)

    return {
        "roles": items,
        "count": len(items),
        "total": len(all_roles),
        "status_filter": st or "all",
        "active_count": active_count,
        "busy_count": busy_count,
        "pending_approvals": len(pending),
        "gateway_reachable": gw is not None,
        "busy_roles": busy_rows if st is None else [b for b in busy_rows if str((b or {}).get("agent_code") or "").strip() in {r.agent_code for r in roles}],
        "hint": "active_count/busy_count/total 为全量花名册；count 为当前 status_filter 命中条数",
    }


def worklog(
    agent_code: str,
    *,
    day: str | None = None,
    days: int | None = None,
    limit: int = 80,
    round_id: str = "",
) -> dict[str, Any]:
    """Day work log: duty rounds (initiatives) ∪ board Tasks for the employee.

    ``day`` is interpreted in Asia/Shanghai. Initiative timestamps and Task
    created/updated/completed times are matched on the Beijing calendar day so
    UTC/Z vs ``+08:00`` storage does not empty the log.

    ``days`` (when set and ``day`` omitted) aggregates the last N Beijing calendar
    days inclusive of today (CORE-EMP-01).

    ``round_id`` filters to one work round across the whole lookback (initiative
    *or* duty-run index). Use it after ``dispatch``/``messages`` hands back a
    round_id and you want the round's outcome without guessing its day.
    """
    code = str(agent_code or "").strip()
    if not code:
        raise ValidationError("agent_code is required")
    role = resolve_role_ref(code)
    code = role.agent_code

    from datetime import datetime, timedelta

    from evoflow.timeutil import BEIJING_TZ

    lim = max(1, min(int(limit), 200))
    lookback = int(days) if days is not None else None
    if lookback is not None and lookback <= 0:
        raise ValidationError("days must be >= 1")
    if lookback is not None:
        lookback = min(lookback, 30)
    rid_filter = str(round_id or "").strip()
    # A round_id lookup should not depend on the caller guessing the right day:
    # without an explicit day/days, search the last 7 Beijing days.
    if rid_filter and lookback is None and not (day or "").strip():
        lookback = 7

    if lookback and not day:
        end = datetime.now(BEIJING_TZ).date()
        day_list = [(end - timedelta(days=i)).isoformat() for i in range(lookback)]
        day_list.reverse()
    else:
        day_list = [_parse_worklog_day(day)]

    all_inits = ProactiveRepository.list_initiatives(role_agent_code=code, limit=max(lim * max(1, lookback or 1), 80))
    day_inits: list[Any] = []
    tasks: list[dict[str, Any]] = []
    seen_task: set[str] = set()
    for day_s in day_list:
        day_inits.extend(i for i in all_inits if _timestamp_on_beijing_day(getattr(i, "created_at", None), day_s))
        for t in _list_role_tasks_for_beijing_day(code, day_s, limit=lim):
            tid = str(t.get("task_id") or "")
            if tid and tid in seen_task:
                continue
            if tid:
                seen_task.add(tid)
            tasks.append(t)
            if len(tasks) >= lim:
                break
        if len(tasks) >= lim:
            break
    rounds = _group_rounds(day_inits)
    rounds = _merge_duty_rounds(
        rounds,
        code,
        day_list,
        limit=lim,
        fetch_limit=max(lim * max(1, lookback or 1), 40),
    )
    round_filter_miss = False
    if rid_filter:
        matched = [r for r in rounds if str(r.get("round_id") or "").strip() == rid_filter]
        round_filter_miss = not matched
        rounds = matched
    tasks = tasks[:lim]

    # Two axes by design — do NOT treat round_count==0 as "no work":
    # rounds  = 值班轮次（initiatives 聚合 ∪ duty_runs/automation_runs 索引；
    #           dispatch / 手动巡检 / 到点跳过都不建 initiative，靠索引补）
    # tasks   = board Tasks assigned that day (items.dispatch / proactive dispatch)
    activity_count = len(rounds) + len(tasks)
    window = day_list[0] if len(day_list) == 1 else f"{day_list[0]}..{day_list[-1]}"
    if rid_filter and round_filter_miss:
        hint = (
            f"近 {window} 内未找到 round_id={rid_filter} 的值班轮次；"
            "轮次 id 可由 dispatch/messages 返回，或扩大 days=1..30 再查。tasks[] 未过滤（台账任务无 round 归属）。"
        )
    elif rounds and tasks:
        hint = f"{window} 有 {len(rounds)} 个值班轮次、{len(tasks)} 个台账任务；看「干了啥」请同时读 rounds 与 tasks，勿只看 round_count。"
    elif tasks and not rounds:
        hint = f"{window} 无值班巡检轮次（round_count=0 正常），但有 {len(tasks)} 个台账任务；派发/执行工作请看 tasks[]，不要据此判定 worklog 为空。"
    elif rounds and not tasks:
        hint = f"{window} 有 {len(rounds)} 个值班轮次，无台账任务记录。"
    else:
        hint = f"{window} 暂无值班轮次与台账任务。"

    return {
        "agent_code": code,
        "role_name": role.role_name,
        "day": day_list[-1],
        "days": lookback,
        "day_from": day_list[0],
        "day_to": day_list[-1],
        "timezone": "Asia/Shanghai",
        "round_id_filter": rid_filter or None,
        "round_count": len(rounds),
        "initiative_count": len(day_inits),
        "rounds": rounds,
        "task_count": len(tasks),
        "tasks": tasks,
        "activity_count": activity_count,
        "has_duty_rounds": bool(rounds),
        "has_board_tasks": bool(tasks),
        "hint": hint,
        "semantics": {
            "rounds": "值班轮次 = initiatives 聚合 ∪ duty_runs/automation_runs 索引（dispatch/手动/到点跳过都算）；round_id 去重",
            "tasks": "当日指派给该员工的台账 Task（含 items.dispatch）",
            "note": "round_count=0 且 task_count>0 表示只接了派单、没跑值班轮；两者都为 0 才是当天没动静",
            "days": "传整数 days=N 时汇总近 N 个北京日历日（含今天）；传 day=YYYY-MM-DD 时只查单日",
            "round_id": "传 round_id 时只返回该轮次（未命中则 rounds 为空并在 hint 说明），缺省回溯近 7 日",
        },
        "watch_path": f"/proactive/{code}",
    }


def _timestamp_on_beijing_day(ts: Any, day_s: str) -> bool:
    """True if ``ts`` falls on Beijing calendar day ``YYYY-MM-DD``."""
    from datetime import datetime

    from evoflow.timeutil import BEIJING_TZ

    raw = str(ts or "").strip()
    if not raw:
        return False
    # Fast path: already Beijing / local date prefix
    if raw.startswith(day_s):
        return True
    try:
        # Normalize Z → +00:00 for fromisoformat
        norm = raw.replace("Z", "+00:00")
        dt = datetime.fromisoformat(norm)
        if dt.tzinfo is None:
            # Naive timestamps in this product are typically Beijing-written
            return dt.date().isoformat() == day_s
        return dt.astimezone(BEIJING_TZ).date().isoformat() == day_s
    except Exception:
        return False


def _list_role_tasks_for_beijing_day(agent_code: str, day_s: str, *, limit: int = 80) -> list[dict[str, Any]]:
    """Board Tasks assigned to ``agent_code`` touched on Beijing day ``day_s``."""
    code = str(agent_code or "").strip().lower()
    if not code:
        return []
    try:
        from evoflow.collab.storage import get_project_storage
    except Exception:
        return []

    out: list[dict[str, Any]] = []
    storage = get_project_storage()
    for summary in storage.list_projects() or []:
        proj = storage.load_project(str(summary.get("id") or ""))
        if not proj:
            continue
        for task in proj.get("tasks") or []:
            if not isinstance(task, dict):
                continue
            assigned = str(task.get("assigned_to") or "").strip().lower()
            if assigned != code:
                continue
            stamps = (
                task.get("completed_at"),
                task.get("updated_at"),
                task.get("created_at"),
                task.get("started_at"),
            )
            if not any(_timestamp_on_beijing_day(s, day_s) for s in stamps):
                continue
            out.append(
                {
                    "task_id": str(task.get("id") or "").strip(),
                    "name": task.get("name"),
                    "status": task.get("status"),
                    "progress": int(task.get("progress") or 0),
                    "source": task.get("source"),
                    "source_ref": task.get("source_ref"),
                    "created_at": task.get("created_at"),
                    "updated_at": task.get("updated_at"),
                    "completed_at": task.get("completed_at"),
                    "summary": (str(task.get("summary") or task.get("result") or "").strip() or None),
                }
            )
    out.sort(
        key=lambda r: str(r.get("updated_at") or r.get("completed_at") or r.get("created_at") or ""),
        reverse=True,
    )
    return out[: max(1, min(int(limit), 200))]


def _extract_tool_steps(messages: list[dict[str, Any]], *, max_steps: int = 40) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for msg in messages:
        role = str(msg.get("role") or msg.get("type") or "")
        if role in ("tool",) or msg.get("type") == "tool":
            name = str(msg.get("name") or msg.get("tool_name") or "tool").strip()
            steps.append(
                {
                    "tool": name,
                    "at": msg.get("timestamp") or "",
                    "kind": "result",
                }
            )
            continue
        payload = msg.get("content_json")
        if not isinstance(payload, dict):
            payload = {}
        tcs = payload.get("tool_calls")
        if not isinstance(tcs, list):
            tcs = msg.get("tool_calls") if isinstance(msg.get("tool_calls"), list) else []
        for tc in tcs or []:
            if not isinstance(tc, dict):
                continue
            name = str(tc.get("name") or (tc.get("function") or {}).get("name") or "tool").strip()
            steps.append(
                {
                    "tool": name,
                    "at": msg.get("timestamp") or "",
                    "kind": "call",
                    "id": str(tc.get("id") or "")[:24],
                }
            )
        if len(steps) >= max_steps:
            break
    return steps[:max_steps]


def round_trail(
    agent_code: str,
    *,
    round_id: str | None = None,
    max_steps: int = 40,
) -> dict[str, Any]:
    """Summarize tool trail for one duty round (or latest messages if round omitted).

    ``agent_code`` accepts an ``agent_code`` **or** ``role_name`` (same lookup as
    ``brief``/``dispatch``) so the read surface stays consistent.
    """
    code = str(agent_code or "").strip()
    if not code:
        raise ValidationError("agent_code is required")
    role = resolve_role_ref(code)
    code = role.agent_code

    rid = str(round_id or "").strip() or None
    try:
        ms = int(max_steps)
    except (TypeError, ValueError) as e:
        raise ValidationError("max_steps must be a positive integer") from e
    if ms <= 0:
        raise ValidationError("max_steps must be a positive integer")
    ms = min(ms, 200)

    if not rid:
        # Prefer most recent initiative round for this role
        recent = ProactiveRepository.list_initiatives(role_agent_code=code, limit=20)
        for init in recent:
            if str(init.round_id or "").strip():
                rid = str(init.round_id).strip()
                break

    from evoflow.persistence.chat_message_repositories import list_messages_for_display_all
    from evoflow.proactive.chat_session import resolve_work_session_key
    from evoflow.proactive.duty_runs import get_duty_run_by_round, list_duty_runs

    requested_rid = rid
    # Prefer duty_runs index (session_key + round) over legacy proactive:{code}.
    session_key = f"proactive:{code}"
    duty_row = None
    if rid:
        duty_row = get_duty_run_by_round(code, rid)
    if not duty_row and not requested_rid:
        # Only auto-pick the newest run when the caller asked for "latest round";
        # with an explicit round_id this used to graft another round's scorecard
        # onto the requested round's messages.
        recent_runs = list_duty_runs(code, limit=1)
        duty_row = recent_runs[0] if recent_runs else None
        if duty_row:
            rid = str(duty_row.get("round_id") or "").strip() or None
    if duty_row and str(duty_row.get("session_key") or "").strip():
        session_key = str(duty_row["session_key"]).strip()
    elif rid:
        session_key = resolve_work_session_key(
            agent_code=code,
            kind="duty",
            round_id=rid,
        )

    # Long rounds exceed the old fixed 200-row window and were truncated without
    # any signal; scale the read window with max_steps and report whether it filled.
    row_cap = min(2000, max(200, ms * 4))
    result = list_messages_for_display_all(session_key, max_rows=row_cap, round_id=rid)
    messages = list(result.get("messages") or [])
    window_full = len(messages) >= row_cap
    # Legacy contact session fallback when duty key is empty.
    if not messages and session_key != f"proactive:{code}":
        legacy = list_messages_for_display_all(f"proactive:{code}", max_rows=row_cap, round_id=rid)
        messages = list(legacy.get("messages") or [])
        window_full = window_full or len(messages) >= row_cap
        if messages:
            session_key = f"proactive:{code}"
    steps = _extract_tool_steps(messages, max_steps=ms)
    tool_counts = Counter(s["tool"] for s in steps)

    # Round scorecard: duty_run outcome first, then initiatives.
    scorecard: dict[str, Any] = {}
    if duty_row:
        scorecard = {
            "goal": "定时巡检" if duty_row.get("scheduled") else "值班轮次",
            "outcome": str(duty_row.get("trigger_reason") or duty_row.get("skip_reason") or "").strip() or None,
            "verdict": str(duty_row.get("status") or "").strip() or None,
            "item_count": int(duty_row.get("tool_count") or 0),
        }
    if rid and not scorecard.get("outcome"):
        inits = [i for i in ProactiveRepository.list_initiatives(role_agent_code=code, limit=80) if str(i.round_id or "") == rid]
        rounds = _group_rounds(inits)
        if rounds:
            scorecard = {
                "goal": rounds[0].get("goal"),
                "outcome": rounds[0].get("outcome"),
                "verdict": rounds[0].get("verdict"),
                "item_count": rounds[0].get("item_count"),
            }

    found_round = bool(messages or duty_row or scorecard)
    hint = None
    if requested_rid and not found_round:
        hint = (
            f"未找到 round_id={requested_rid} 的轮次记录（消息/值班索引/ initiatives 均为空）；"
            "可用 employees.worklog 的 round_id 参数或留空 round_id 取最近一轮。"
        )
    elif window_full:
        hint = f"该轮消息数已达读取窗口上限 {row_cap}，steps 可能不含全轮；可提高 max_steps 或用 messages 分页看全文。"

    return {
        "agent_code": code,
        "role_name": role.role_name,
        "session_key": session_key,
        "round_id": rid,
        "round_requested": requested_rid or None,
        "duty_run_id": str((duty_row or {}).get("run_id") or "") or None,
        "message_count": len(messages),
        "message_window": row_cap,
        "message_window_full": window_full,
        "tool_step_count": len(steps),
        "tool_counts": dict(tool_counts.most_common(20)),
        "steps": steps,
        "scorecard": scorecard,
        "hint": hint,
        "watch_path": f"/proactive/{code}?live=1" + (f"&round={rid}" if rid else ""),
    }


def resolve_role_ref(ref: str) -> ProactiveRole:
    """Resolve ``agent_code`` or ``role_name`` (case-insensitive) to an active role."""
    key = str(ref or "").strip()
    if not key:
        raise ValidationError("target is required (agent_code or role_name)")
    by_code = ProactiveRepository.get_role(key)
    if by_code:
        return by_code
    key_l = key.casefold()
    matches = [r for r in ProactiveRepository.list_roles(status="active") if str(r.role_name or "").strip().casefold() == key_l or str(r.agent_code or "").strip().casefold() == key_l]
    if not matches:
        # Also allow paused lookup by exact code already failed; try any status by name
        matches = [r for r in ProactiveRepository.list_roles() if str(r.role_name or "").strip().casefold() == key_l]
    if not matches:
        raise NotFoundError(f"No employee matching '{key}'. Use agent_code or role_name (see `evoflow employees list`).")
    if len(matches) > 1:
        codes = ", ".join(r.agent_code for r in matches)
        raise ValidationError(f"Ambiguous role_name '{key}' matches: {codes}")
    return matches[0]


def _maybe_register_origin_employee_icon(
    out: dict[str, Any],
    *,
    agent_code: str,
    role_name: str = "",
    origin_session_key: str = "",
    employee_session_key: str = "",
    task_id: str = "",
    duty_run_id: str = "",
    source: str = "",
    goal_preview: str = "",
    from_agent: str = "",
    register_collab: bool = False,
) -> None:
    """Best-effort: bottom-dock avatar on the caller chat; optional collab notify row."""
    if not isinstance(out, dict):
        return
    # Panel-delivered chat_send sets wake.skipped=true / out.skipped=true, but the
    # employee IS still running in the right-stage pane — still need the dock icon.
    if out.get("skipped"):
        wake = out.get("wake") if isinstance(out.get("wake"), dict) else {}
        reason = str(out.get("skip_reason") or wake.get("reason") or "").strip()
        panel_running = (
            reason in {"panel_dispatched", "panel_delivery_requested"}
            or bool(out.get("panel_delivery") or out.get("panel_dispatch"))
            or bool(out.get("busy") or out.get("queued"))
        )
        if not panel_running:
            return
    origin = str(origin_session_key or "").strip()
    if not origin:
        origin = str(out.get("origin_session_key") or "").strip()
    if not origin:
        origin = str(out.get("ignored_caller_session_key") or "").strip()
    if not origin:
        return
    try:
        from evoflow.collab.employee_child_work import safe_register_origin_employee_child_work

        row = safe_register_origin_employee_child_work(
            origin_session_key=origin,
            agent_code=agent_code,
            role_name=role_name,
            employee_session_key=employee_session_key
            or str(out.get("session_key") or "").strip(),
            duty_run_id=duty_run_id
            or str(out.get("duty_run_id") or out.get("run_id") or "").strip(),
            task_id=task_id or str(out.get("task_id") or out.get("related_task_id") or "").strip(),
            source=source,
            goal_preview=goal_preview,
        )
        if row and row.get("work_id"):
            out["origin_employee_child_work_id"] = row.get("work_id")
            out["origin_session_key"] = origin
    except Exception:
        logger.debug(
            "employees: origin employee icon register failed agent=%s",
            agent_code,
            exc_info=True,
        )
    if not register_collab:
        return
    try:
        from evoflow.authz.agent_actor import resolve_invoker_stamp
        from evoflow.collab.chat_callback import register_collab_chat_call

        stamp = resolve_invoker_stamp()
        init_agent = (
            str(from_agent or "").strip() or str(stamp.get("raised_by") or "").strip()
        )
        call = register_collab_chat_call(
            target_agent=agent_code,
            target_session_key=str(
                employee_session_key or out.get("session_key") or ""
            ).strip(),
            target_duty_run_id=str(
                duty_run_id or out.get("duty_run_id") or out.get("run_id") or ""
            ).strip(),
            initiator_agent=init_agent,
            initiator_session_key=origin,
            initiator_principal_id=str(
                stamp.get("principal_id") or stamp.get("created_by") or ""
            ).strip(),
            notify_on_complete=True,
            auto_resume=True,
            source=source or "dispatch",
            goal_preview=str(goal_preview or "")[:240],
        )
        if call.get("call_id") and not out.get("collab_chat_call_id"):
            out["collab_chat_call_id"] = call["call_id"]
            out["collab_chat_call_status"] = call.get("status")
    except Exception:
        logger.debug(
            "employees: collab call register on dispatch failed agent=%s",
            agent_code,
            exc_info=True,
        )


def dispatch(
    agent_code: str,
    goal: str,
    *,
    description: str = "",
    priority: str = "normal",
    source: str = "role",
    from_agent: str = "",
    related_task_id: str = "",
    round_id: str = "",
    resume_round: bool = False,
    fresh_round: bool = False,
    skip_done_guard: bool = False,
    # 【self-evolution-bot · 2026-11-17 · 第28轮】透传「投回哪一屏对话」。
    # 空 = 原行为（task/duty 自动分桶），对现有调用方零影响。
    session_key: str = "",
    # Caller chat for bottom-dock running avatar (empty = no icon).
    origin_session_key: str = "",
) -> dict[str, Any]:
    """Fire-and-forget dispatch via Gateway HTTP (requires running Gateway)."""
    code = str(agent_code or "").strip()
    goal_s = str(goal or "").strip()
    if not code:
        raise ValidationError("agent_code is required")
    if not goal_s:
        raise ValidationError("goal is required")

    role = ProactiveRepository.get_role(code)
    if not role:
        raise NotFoundError(f"Role '{code}' not found")
    if role.status != "active":
        raise ValidationError(f"Role status is '{role.status}', not 'active'")

    # Same already-done short-circuit as wake (xiaomi_dispatch goes through here).
    from evoflow.proactive.work_items import all_referenced_tasks_done

    desc_s = str(description or "").strip()
    from_agent_s = str(from_agent or "").strip()
    related_tid = str(related_task_id or "").strip()
    round_id_s = str(round_id or "").strip()
    if not skip_done_guard:
        done, done_ids = all_referenced_tasks_done(goal_s, desc_s, related_tid)
        if done and done_ids:
            return {
                "ok": True,
                "skipped": True,
                "reason": "already_done",
                "task_ids": done_ids,
                "agent_code": code,
                "role_name": role.role_name,
                "message": ("目标中引用的 Task 均已结案，跳过重复派发：" + ", ".join(f"`{i}`" for i in done_ids[:8])),
            }

    url = f"{_proactive_api_base()}/roles/{code}/dispatch"
    payload: dict[str, Any] = {
        "goal": goal_s,
        "description": desc_s,
        "priority": str(priority or "normal").strip() or "normal",
        "source": str(source or "role").strip() or "role",
    }
    if from_agent_s:
        payload["from_agent"] = from_agent_s
    if related_tid:
        payload["related_task_id"] = related_tid
    if round_id_s:
        payload["round_id"] = round_id_s
    if resume_round:
        payload["resume_round"] = True
    if fresh_round:
        payload["fresh_round"] = True
    if skip_done_guard:
        payload["skip_done_guard"] = True
    # 【self-evolution-bot · 2026-11-17 · 第28轮】钉回指定真人会话键（空则不发该字段）
    sk_s = str(session_key or "").strip()
    if sk_s:
        payload["session_key"] = sk_s

    # Prefer in-process ProactiveRunner when we are already inside Gateway's
    # event loop. Sync httpx → same-process /dispatch deadlocks the loop
    # (approval callback waits for dispatch while dispatch waits for the loop).
    try:
        from evoflow.proactive.runner import get_proactive_runner

        runner = get_proactive_runner()
    except Exception:
        runner = None
    if runner is not None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and loop.is_running():

            async def _inproc() -> dict[str, Any]:
                return await runner.dispatch_task_fire_and_forget(
                    code,
                    goal_s,
                    description=desc_s,
                    priority=str(payload["priority"]),
                    source=str(payload["source"]),
                    from_agent=from_agent_s,
                    related_task_id=related_tid,
                    round_id=round_id_s,
                    resume_round=bool(resume_round),
                    fresh_round=bool(fresh_round),
                    skip_done_guard=skip_done_guard,
                    # 【第28轮】in-process 分支也要带上，否则 Gateway 内调用会丢会话键
                    pinned_session_key=sk_s,
                )

            fut = loop.create_task(_inproc())

            def _log_done(t: asyncio.Task[Any]) -> None:
                try:
                    t.result()
                except Exception:
                    logger.exception("employees.dispatch in-process failed agent=%s", code)

            fut.add_done_callback(_log_done)
            out_inproc = {
                "ok": True,
                "dispatched": True,
                "scheduled": True,
                "agent_code": code,
                "role_name": role.role_name,
                "goal": goal_s,
                "source": payload["source"],
                "dispatched_at": utc_now_iso_z(),
                "watch_path": f"/proactive/{code}?live=1",
                "from_agent": from_agent_s or None,
                "related_task_id": related_tid or None,
                "round_id": round_id_s or None,
                "resume_round": bool(resume_round) or None,
            }
            _maybe_register_origin_employee_icon(
                out_inproc,
                agent_code=code,
                role_name=str(role.role_name or ""),
                origin_session_key=origin_session_key,
                employee_session_key=sk_s,
                task_id=related_tid,
                source="dispatch",
                goal_preview=goal_s,
                from_agent=from_agent_s,
                register_collab=bool(str(origin_session_key or "").strip()),
            )
            return out_inproc

    try:
        with httpx.Client(timeout=15.0) as client:
            r = client.post(url, json=payload)
    except httpx.TimeoutException as e:
        raise ValidationError(
            f"Gateway timeout calling {url}. "
            "Is Gateway running? Check EVOFLOW_GATEWAY_URL / EVOFLOW_PROACTIVE_URL."
        ) from e
    except httpx.HTTPError as e:
        raise ValidationError(f"Gateway unreachable at {url}: {e}") from e

    try:
        data = r.json() if r.content else {}
    except Exception:
        data = {"detail": r.text[:300]}

    if r.status_code == 409:
        detail = data.get("detail") if isinstance(data, dict) else None
        raise ConflictError(str(detail or "employee is busy"))
    if r.status_code >= 400:
        detail = data.get("detail") if isinstance(data, dict) else None
        raise ValidationError(str(detail or f"dispatch failed HTTP {r.status_code}"))

    if isinstance(data, dict):
        data.setdefault("watch_path", f"/proactive/{code}?live=1")
        _maybe_register_origin_employee_icon(
            data,
            agent_code=code,
            role_name=str(role.role_name or ""),
            origin_session_key=origin_session_key,
            employee_session_key=sk_s,
            task_id=related_tid,
            source="dispatch",
            goal_preview=goal_s,
            from_agent=from_agent_s,
            register_collab=bool(str(origin_session_key or "").strip()),
        )
        return data
    out_raw = {"ok": True, "agent_code": code, "goal": goal_s, "raw": data}
    _maybe_register_origin_employee_icon(
        out_raw,
        agent_code=code,
        role_name=str(role.role_name or ""),
        origin_session_key=origin_session_key,
        employee_session_key=sk_s,
        task_id=related_tid,
        source="dispatch",
        goal_preview=goal_s,
        from_agent=from_agent_s,
        register_collab=bool(str(origin_session_key or "").strip()),
    )
    return out_raw


def wake(
    target: str,
    goal: str = "",
    *,
    from_agent: str = "",
    task_id: str = "",
    description: str = "",
    priority: str = "normal",
    source: str = "role",
    round_id: str = "",
    resume_round: bool = False,
    fresh_round: bool = False,
    skip_done_guard: bool = False,
    # 【self-evolution-bot · 2026-11-17 · 第28轮】把本轮唤醒投回调用方指定的那一屏对话。
    #   为什么：原来 wake 只能在 task/duty 两个桶里落会话，用户「续不上我这个对话」
    #   就是这个。空值 = 原行为，对现有 wake 调用方零影响。
    session_key: str = "",
    # 【self-evolution-bot · 2026-11-20 · 第100轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：新增 pin_is_fresh —— 调用方声明「这个键是我**当下刚算出来**的」，跳过 retarget 协商。
    # 为什么（现网取证 20:07）：chat_send 按最新会话算出 sk 交给 wake，wake 又拿它跟
    #   latest_human_session_key 比；新 mint 的 chat 会话里还没有真人消息 → pinned_ms=0 →
    #   gap 判据不成立 → 被 retarget 回**旧屏**，刚算出来的键白算。默认 False = 原有协商语义不变。
    pin_is_fresh: bool = False,
    # Caller chat for bottom-dock running avatar (empty = no icon).
    origin_session_key: str = "",
    initiator_session_key: str = "",
    # Explicit True only — wake does not auto-register collab notify.
    notify_on_complete: bool | None = None,
    auto_resume: bool | None = None,
) -> dict[str, Any]:
    """Wake a teammate (``@``) — resolve by agent_code or role_name, then dispatch.

    Preferred cross-role CLI for duty collab. ``employees dispatch`` remains as
    the lower-level alias that requires an exact agent_code.

    ``skip_done_guard``: for system upstream receipts — still wake even when
    cited Task ids are already completed (parent/child handoff trees).

    ``round_id`` / ``resume_round``: continue the same work trail (see dispatch).
    """
    target_role = resolve_role_ref(target)
    if target_role.status != "active":
        raise ValidationError(f"Target '{target_role.agent_code}' status is '{target_role.status}', not 'active'")

    from_s = str(from_agent or "").strip()
    from_role: ProactiveRole | None = None
    # Platform identities (user / system / 小V) are not roster rows — pass through
    # to dispatch; do not resolve_role_ref (NotFoundError). Needed for
    # upstream_receipt soft-wake (from_agent=system).
    _platform_from = from_s.lower() in {"", "user", "system"}
    if not _platform_from and from_s:
        try:
            from evoflow.agents.xiaomi.identity import is_xiaomi_agent
        except Exception:

            def is_xiaomi_agent(_name: str | None) -> bool:  # type: ignore[misc]
                return False

        _platform_from = bool(is_xiaomi_agent(from_s))
    if from_s and not _platform_from:
        from_role = resolve_role_ref(from_s)
        if from_role.agent_code == target_role.agent_code:
            raise ValidationError("Cannot wake yourself")

    tid = str(task_id or "").strip()
    goal_s = str(goal or "").strip()
    desc = str(description or "").strip()
    round_id_s = str(round_id or "").strip()
    # --resume-round with --task-id: pull stamp from the Task when round_id omitted.
    if (resume_round or round_id_s) and not round_id_s and tid:
        try:
            from evoflow.proactive.work_items import load_work_item_task

            row = load_work_item_task(tid)
            if row:
                round_id_s = str(row.get("round_id") or row.get("source_ref") or "").strip()
        except Exception:
            pass

    # Block waking a child (or handler target) while parent handoff awaits approval.
    try:
        from evoflow.admin.tasks import task_has_pending_handoff_approval
        from evoflow.collab.storage import find_main_task, get_project_storage
        from evoflow.collab.task_handlers import task_handlers_of
        from evoflow.proactive.work_items import load_work_item_task

        def _block_if_pending_parent(parent_row: dict) -> None:
            if not task_has_pending_handoff_approval(parent_row):
                return
            handlers = task_handlers_of(parent_row)
            codes = {str(h.get("agent_code") or "").strip().lower() for h in handlers if str(h.get("agent_code") or "").strip()}
            if target_role.agent_code.lower() in codes:
                pid = str(parent_row.get("id") or parent_row.get("task_id") or "").strip()
                raise ValidationError(f"上游 Task `{pid}` 交接待审批：批准前禁止 wake 下游 「{target_role.role_name}」。请等用户同意后由系统派发。")

        if tid:
            child = load_work_item_task(tid)
            if child:
                parent_id = str(child.get("parent_task_id") or child.get("parent_id") or "").strip()
                if parent_id:
                    found = find_main_task(get_project_storage(), parent_id, bypass_cache=True)
                    if found:
                        _block_if_pending_parent(found[1])
        if from_role:
            from evoflow.admin.tasks import list_tasks

            listed = list_tasks(assignee=from_role.agent_code, include_subtasks=False)
            for row in listed.get("tasks") or []:
                if str(row.get("status") or "").strip().lower() not in {
                    "completed",
                    "reviewed",
                }:
                    continue
                full = load_work_item_task(str(row.get("task_id") or row.get("id") or ""))
                if full:
                    _block_if_pending_parent(full)
    except ValidationError:
        raise
    except Exception:
        pass

    # Skip re-dispatch when the cited Task(s) are already done (reviewed/completed).
    # Prevents「均为 reviewed 但执行超时，请重试」loops.
    from evoflow.proactive.work_items import (
        all_referenced_tasks_done,
        is_work_item_done,
        load_work_item_task,
    )

    if tid and not skip_done_guard:
        task = load_work_item_task(tid)
        if task and is_work_item_done(
            str(task.get("status") or ""),
            progress=task.get("progress"),
        ):
            return {
                "ok": True,
                "skipped": True,
                "reason": "already_done",
                "task_id": tid,
                "status": str(task.get("status") or ""),
                "agent_code": target_role.agent_code,
                "role_name": target_role.role_name,
                "message": f"Task `{tid}` 已结（{task.get('status')}），无需再催办。",
            }

    if not skip_done_guard:
        done, done_ids = all_referenced_tasks_done(goal_s, desc, tid)
        if done and done_ids:
            return {
                "ok": True,
                "skipped": True,
                "reason": "already_done",
                "task_ids": done_ids,
                "agent_code": target_role.agent_code,
                "role_name": target_role.role_name,
                "message": ("目标中引用的 Task 均已 reviewed/completed，跳过重复派发：" + ", ".join(f"`{i}`" for i in done_ids[:8])),
            }

    if not goal_s and tid:
        goal_s = f"处理岗位工作项 {tid}"
        if from_role:
            goal_s += f"（唤醒来源 · {from_role.role_name}）"
    if not goal_s:
        raise ValidationError("goal is required (or pass --task-id to auto-build one)")

    if from_role and from_role.agent_code not in goal_s and f"@{from_role.agent_code}" not in goal_s:
        # Soft stamp for trail readability; do not rewrite if caller already mentioned from.
        goal_s += f"（唤醒来源 · {from_role.role_name}）"

    # Do not stuff woken_by=/task_id= into description — those pollute board「要做什么」.
    # Human notes (if any) pass through; wake metadata lives in goal / result fields.

    # 【self-evolution-bot · 2026-11-20 · 第97轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：投递前用「谁最近真的说过话」校正钉住的会话键，再往下传。
    # 为什么（现网取证）：2026-11-20 17:45:11 自验证脚本把 sessionKey 写进 state.json
    # （当时最新屏 …16-15-39.290Z，最后真人发言 17:43:29）；17:45:27 用户在**另一屏**
    # （…16-17-14-53.207Z）发话；17:47:08 看门狗照旧键 wake，消息投进了旧屏。
    # 用户盯着的那一屏到 17:56 才等到下一条消息 —— 表现就是「重启完卡在那里叫不醒」。
    # 判据：会话键只能在**投递时**按真人发言时间重算，注册时快照一定会过期。
    wake_session_key, wake_session_reason = session_key, "unpinned"
    if pin_is_fresh and str(session_key or "").strip():
        # 调用方刚算出来的键，直接采信，不再协商（否则新 mint 的屏必被换回旧屏）
        wake_session_key, wake_session_reason = str(session_key).strip(), "fresh"
    else:
        try:
            from evoflow.proactive.chat_session import prefer_newest_human_session

            wake_session_key, wake_session_reason = prefer_newest_human_session(
                target_role.agent_code,
                session_key,
            )
            if wake_session_reason == "retargeted":
                logger.info(
                    "employees.wake: retarget session (user moved to newer screen) agent=%s pinned=%s -> %s",
                    target_role.agent_code,
                    str(session_key or ""),
                    wake_session_key,
                )
        except Exception:
            logger.debug("employees.wake: session retarget failed (keep caller pin)", exc_info=True)

    origin_sk = str(origin_session_key or initiator_session_key or "").strip()
    result = dispatch(
        target_role.agent_code,
        goal_s,
        description=desc,
        priority=priority,
        source=source or "role",
        from_agent=from_role.agent_code if from_role else from_s,
        related_task_id=tid,
        round_id=round_id_s,
        resume_round=bool(resume_round),
        fresh_round=bool(fresh_round),
        skip_done_guard=skip_done_guard,
        # 【self-evolution-bot · 2026-11-17 · 第28轮】把「回哪一屏」透传到底
        # 【self-evolution-bot · 2026-11-20 · 第97轮】改为传校正后的键（未过期的那一屏）
        session_key=wake_session_key,
        # Avoid double icon from dispatch when wake owns the origin path.
        origin_session_key="",
    )
    if isinstance(result, dict):
        result.setdefault("woken", True)
        result.setdefault("session_retarget", wake_session_reason)
        result.setdefault("target_role_name", target_role.role_name)
        if from_role:
            result.setdefault("from_agent_code", from_role.agent_code)
            result.setdefault("from_role_name", from_role.role_name)
        if tid:
            result.setdefault("task_id", tid)
        if round_id_s:
            result.setdefault("round_id", round_id_s)
        if skip_done_guard:
            result.setdefault("skip_done_guard", True)
        _maybe_register_origin_employee_icon(
            result,
            agent_code=target_role.agent_code,
            role_name=str(target_role.role_name or ""),
            origin_session_key=origin_sk,
            employee_session_key=str(wake_session_key or "").strip(),
            task_id=tid,
            source="wake",
            goal_preview=goal_s,
            from_agent=(from_role.agent_code if from_role else from_s),
            register_collab=False,
        )
        if notify_on_complete is True and not result.get("skipped"):
            try:
                from evoflow.authz.agent_actor import resolve_invoker_stamp
                from evoflow.collab.chat_callback import register_collab_chat_call

                stamp = resolve_invoker_stamp()
                init_agent = (
                    (from_role.agent_code if from_role else from_s)
                    or str(stamp.get("raised_by") or "").strip()
                )
                init_sk = str(initiator_session_key or origin_sk or "").strip()
                call = register_collab_chat_call(
                    target_agent=target_role.agent_code,
                    target_session_key=str(wake_session_key or "").strip(),
                    initiator_agent=str(init_agent or "").strip(),
                    initiator_session_key=init_sk,
                    initiator_principal_id=str(stamp.get("principal_id") or "").strip(),
                    notify_on_complete=True,
                    auto_resume=True if auto_resume is None else bool(auto_resume),
                    source="wake",
                    goal_preview=goal_s[:240],
                )
                if call.get("call_id"):
                    result["collab_chat_call_id"] = call["call_id"]
                    result["collab_chat_call_status"] = call.get("status")
            except Exception:
                logger.debug(
                    "employees.wake: collab call register failed agent=%s",
                    target_role.agent_code,
                    exc_info=True,
                )
    return result


def _employee_owns_session_key(session_key: str, agent_code: str) -> bool:
    """True only for ``proactive:{agent_code}`` / ``proactive:{agent_code}:…``.

    Platform ``dispatch_platform_action`` injects the *caller* conversation
    ``session_key`` (often ``agent:main:…`` / Xiaomi). Those must never be
    treated as the employee chat target.
    """
    from evoflow.proactive.chat_session import is_proactive_session_key, parse_proactive_session_key

    sk = str(session_key or "").strip()
    code = str(agent_code or "").strip()
    if not sk or not code:
        return False
    if not is_proactive_session_key(sk):
        return False
    parsed = parse_proactive_session_key(sk)
    return str(parsed.get("agent_code") or "").strip() == code


def chat_send(
    agent_code: str,
    message: str,
    *,
    session_key: str = "",
    task_id: str = "",
    source: str = "xiaomi",
    deliver: str = "auto",
    initiator_session_key: str = "",
    notify_on_complete: bool | None = None,
    auto_resume: bool | None = None,
) -> dict[str, Any]:
    """Send a free-chat turn and **server-side wake** the employee.

    Historically this only returned ``client_effect=employee_chat_send`` and
    ``queued=true``, relying on the desktop Panel to run ``chatSend``. When
    Xiaomi/platform is invoked from the main chat (or mobile), that effect
    never hits the employee trail — no ``duty_run``, fake busy UI.

    Now: resolve session key for the right-stage UI, then ``wake`` with the
    message as goal so a real duty round starts. ``queued`` is true only when
    wake accepted (not skipped). Prefer ``chat_send`` for conversation /
    follow-ups / multi-turn chat; use ``dispatch`` / ``wake`` only for
    explicit work items (new goals or existing Task nudges).

    【self-evolution-bot · 2026-11-21 · 第108/109轮 · 模型:deepseek-v4.1-flash-1017】
    ``deliver`` 决定这一句话由谁真正发出去：
    - ``"auto"``（默认）：**面板在就跑面板，面板不在才后台 wake**。
      桌面开着 → 经 CDP 直接驱动右栏面板 ``handleSend`` → ``ChatApp.chatSend``
      → live SSE 逐字流，和用户手打完全同一条通路；面板没开 / 手机 / 主聊 →
      回落后台 ``wake``，保证仍有来有回（那段没有流式，是物理事实）。
    - ``"panel"``：强制面板通路，面板驱不到也不 wake（要严格保证单一 owner 时用）。
    - ``"wake"``：强制后台轮次，永不动面板（批量派活 / 不需要人看屏幕时用）。
    为什么（用户 2026-11-21 点破）：「我在右侧面板手打能看到实时结果，你后台触发
    页面上啥也看不到。」第100轮为修「同一句话发两遍」把前端改成「服务端 wake 成功
    就不本地发」，结果面板里永远没有流式；第108轮只回标记指望前端补发，只要调用
    不经过 agui 工具结果同步就没人消费。第109轮改为**服务端亲自驱面板**，一次做完。
    """
    from evoflow.proactive.chat_session import (
        list_employee_conversation_sessions,
        parse_proactive_session_key,
        proactive_chat_session_key,
        proactive_task_session_key,
    )
    from evoflow.timeutil import utc_now_iso_z

    code = str(agent_code or "").strip()
    text = str(message or "").strip()
    if not code:
        raise ValidationError("agent_code is required")
    if not text:
        raise ValidationError("message is required")

    role = ProactiveRepository.get_role(code)
    if not role:
        raise NotFoundError(f"Role '{code}' not found")
    if role.status != "active":
        raise ValidationError(f"Role status is '{role.status}', not 'active'")

    tid = str(task_id or "").strip()
    raw_sk = str(session_key or "").strip()
    ignored_caller_session = False
    # Ambient platform session_key is the *caller* screen — capture as initiator
    # before we discard it as a non-owned target key.
    caller_ambient_sk = ""
    # 【self-evolution-bot · 2026-11-22 · 第125轮 · 模型:deepseek-v4.1-flash】
    # 本次自动选会话时，被「目标正在跑」规则避开的那个 busy 会话键（没避开就是空）。
    busy_avoided_sk = ""
    sk = raw_sk
    if sk and not _employee_owns_session_key(sk, code):
        # Do not raise: platform always setdefaults the ambient chat key.
        ignored_caller_session = True
        caller_ambient_sk = sk
        sk = ""

    if sk:
        parsed = parse_proactive_session_key(sk)
        if not tid and parsed.get("kind") == "task":
            tid = str(parsed.get("task_id") or "").strip()
    elif tid:
        sk = proactive_task_session_key(code, tid)
    else:
        # 自动选会话：挑一条**空闲**的 chat 继聊；目标正在跑就另开一条，绝不插进去。
        # 【self-evolution-bot · 2026-11-22 · 第125轮 · 模型:deepseek-v4.1-flash】
        # 改了什么：旧逻辑 `hit = running or chat_hit` **优先挑 run_status=running 的会话**，
        #   于是「派活给正在干活的员工」必然把新消息插进对方那个正在跑的回合。
        # 为什么（用户 2026-11-22 当场点破，数据同日取证）：
        #   · 我派自己一句「调一次 search_code_index」，回执 session_key 是
        #     `proactive:self-evolution-bot:chat:2026-11-19T16-15-39.290Z` —— 正是我
        #     自己当前这条对话（sessions.status 同 key、thread 8e4715ba、run_status=running）；
        #   · `evoflow_chat_messages` 序号自证：seq14790 我调 chat_send → seq14792 那句被派
        #     的话作为 **user** 落进同一 thread → seq14793 同一串里我的 search_code_index；
        #   · `evoflow_chat_live_runs` 该会话只有 **一行 running / 一个 partial_text 字段**
        #     → 两个回合共用一条流，后来的覆盖先来的，用户看到就是「话被截断」。
        #   「同一员工同一时刻只有一个回合」是设计，所以正确做法不是共享流，而是**另开一条**。
        # 判据：目标是 idle → 继聊它；目标 running/busy → 必须 mint 新 chat 会话，
        #   并把被避开的那个键回给调用方（busy_avoided_session_key），不许静默。
        # 边界：调用方**显式**传了 session_key（且属于该员工）时照旧尊重 —— 那是人的明示意图
        #   （例如继续某条指定对话），不在这里替人做主。
        convs = list_employee_conversation_sessions(code, limit=40)
        busy_keys = {
            str(c.get("session_key") or "").strip()
            for c in convs
            if str(c.get("run_status") or "").lower()
            in {"running", "busy", "active", "in_progress"}
            and _employee_owns_session_key(str(c.get("session_key") or ""), code)
        }

        def _owned_chat(c: dict[str, Any]) -> bool:
            return (
                str(c.get("kind") or "") == "chat"
                and _employee_owns_session_key(str(c.get("session_key") or ""), code)
            )

        def _is_dept_sticky(c: dict[str, Any]) -> bool:
            return ":chat:dept-" in str(c.get("session_key") or "")

        # 部门群 sticky（…:chat:dept-…）必须优先续聊：
        # 用户/导演在群里多次 @ 同一人，若因 busy 另开 timestamp chat，
        # 群时间线与右栏会看起来像「不是同一个对话」。
        # 有代际指针时钉到 current（含 :rN），避免误选旧 gen0。
        preferred_dept_sk = ""
        try:
            from evoflow.persistence.dept_group_sticky_repositories import (
                is_dept_sticky_session_key,
                resolve_active_sticky_session_key,
            )

            # 从已有群 sticky 反推 dept_id（同一员工可能挂多个部门）
            for c in convs:
                if not (_owned_chat(c) and _is_dept_sticky(c)):
                    continue
                cand = str(c.get("session_key") or "").strip()
                if not is_dept_sticky_session_key(cand):
                    continue
                from evoflow.persistence.dept_group_sticky_repositories import (
                    parse_dept_sticky_session_key,
                )

                parsed = parse_dept_sticky_session_key(cand)
                if not parsed:
                    continue
                preferred_dept_sk = resolve_active_sticky_session_key(
                    str(parsed.get("dept_id") or ""), code
                )
                if preferred_dept_sk:
                    break
        except Exception:
            preferred_dept_sk = ""

        idle_dept = next(
            (
                c
                for c in convs
                if _owned_chat(c)
                and _is_dept_sticky(c)
                and str(c.get("session_key") or "").strip() not in busy_keys
                and (
                    not preferred_dept_sk
                    or str(c.get("session_key") or "").strip() == preferred_dept_sk
                )
            ),
            None,
        )
        if preferred_dept_sk and not idle_dept and preferred_dept_sk not in busy_keys:
            # 指针指向的会话可能尚未进 list（刚 rollover）——合成一条优先项
            idle_dept = {"session_key": preferred_dept_sk, "kind": "chat"}
        any_dept = next(
            (
                c
                for c in convs
                if _owned_chat(c)
                and _is_dept_sticky(c)
                and (
                    not preferred_dept_sk
                    or str(c.get("session_key") or "").strip() == preferred_dept_sk
                )
            ),
            None,
        )
        if preferred_dept_sk and not any_dept:
            any_dept = {"session_key": preferred_dept_sk, "kind": "chat"}
        idle_chat = next(
            (
                c
                for c in convs
                if _owned_chat(c)
                and not _is_dept_sticky(c)
                and str(c.get("session_key") or "").strip() not in busy_keys
            ),
            None,
        )
        if idle_dept and idle_dept.get("session_key"):
            sk = str(idle_dept["session_key"]).strip()
        elif any_dept and any_dept.get("session_key"):
            # 群 sticky 在忙也钉回去（等同显式 pin），禁止 mint 平行对话
            sk = str(any_dept["session_key"]).strip()
        elif idle_chat and idle_chat.get("session_key"):
            sk = str(idle_chat["session_key"]).strip()
        else:
            # 没有空闲非群 chat、也没有群 sticky → 新开一条独立会话。
            sk = proactive_chat_session_key(code, utc_now_iso_z())
        # 【self-evolution-bot · 2026-11-22 · 第125轮 · 模型:deepseek-v4.1-flash】
        # 两种情况都要回执「避开了哪条 busy 会话」：
        #   ① 改投另一条空闲 chat；② 新开一条。只要最终没落进 running 那条，都必须说清 ——
        #   否则调用方会以为话进了对方正在跑的对话（第112轮「回执虚报 sk」同型）。
        # 判据（本轮自撞）：初版只在「新开」分支写这个字段，于是「改投 idle」时回执沉默，
        #   新补的 busy+idle 并存用例当场 KeyError —— 沉默本身就是缺陷，不是测试写错。
        # 例外：主动钉回忙碌的群 sticky 不算「避开」——那是续聊，不是换桶。
        if busy_keys and sk not in busy_keys:
            busy_avoided_sk = next(iter(sorted(busy_keys)), "")

    # 【self-evolution-bot · 2026-11-20 · 第100轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：source 不再直接当员工身份用——先试解析成 active role，解析不出来一律按平台身份 xiaomi。
    # 为什么（现网取证 2026-11-20 20:07:30）：platform employees.chat_send 传 source="role"
    #   （dispatch 的默认来源标签）时，旧写法把 "role" 当员工名交给 wake →
    #   resolve_role_ref("role") 抛 NotFoundError → 服务端 wake 直接失败，但 chat_send 仍
    #   返回 client_effect=employee_chat_send，面板照样在本地把消息发出去 —— 面板里有来有回，
    #   服务端一个字没跑，是典型「假成功」。
    # 判据：source 是「谁发起的」标签，不是身份；只有能解析成真实 role 的才当 from_agent。
    src = str(source or "xiaomi").strip() or "xiaomi"
    from_agent = "xiaomi"
    if src.casefold() not in {"xiaomi", "user", "panel", "desktop", "role", "manual", "system"}:
        try:
            resolve_role_ref(src)
            from_agent = src
        except Exception:
            logger.debug("chat_send: source %r is not a role, treating as platform", src)

    wake_result: dict[str, Any] | None = None
    wake_error = ""
    raw_deliver = str(deliver or "auto").strip().lower()
    if raw_deliver not in {"auto", "wake", "panel"}:
        # 【self-evolution-bot · 2026-11-21 · 第108轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：deliver 只接受 wake / panel，其它值直接报错。
        # 为什么：本轮实测踩到——运行中的旧包不认识 deliver 参数，静默丢弃后照样 wake，
        #   调用方以为「已切到面板流式」，实际还是后台跑、页面啥也看不到。
        #   拼错一个字母就静默退化，比报错难查十倍。
        # 【self-evolution-bot · 2026-11-21 · 第109轮 · 模型:deepseek-v4.1-flash-1017】
        # 取值扩到 auto / wake / panel：auto = 面板在就驱面板、面板不在回落 wake。
        raise ValidationError(
            f"deliver must be 'auto' | 'wake' | 'panel', got {deliver!r}"
        )
    want_panel = raw_deliver in {"auto", "panel"}
    panel_dispatch = ""
    panel_dispatch_detail: dict[str, Any] = {}
    if want_panel:
        # 【self-evolution-bot · 2026-11-21 · 第109轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：deliver="panel" 时，**服务端自己不 wake，改由 CDP 直接驱动桌面面板
        #   的 handleSend**（`/main-cdp/action employeeChatSend`）——即面板里手打消息
        #   那条通路 → ChatApp.chatSend → live SSE 逐字流。
        # 为什么（用户 2026-11-21 点破）：「我在右侧面板手打能看到实时结果，你后台触发
        #   页面上啥也看不到。」第108轮只回了个 panel_delivery 标记等前端补发，
        #   一旦这次调用没走 agui 工具结果同步（Xiaomi 主聊 / 手机 / 别的 agent 调），
        #   标记就没人消费 —— 面板照样没流。发送动作必须由发起方一次做完。
        # 判据（可反证）：把 CDP 调用拆掉，panel_dispatch 恒为空 → 前端回落 pendingSend，
        #   表现退回第108轮「只开面板不发」。
        logger.info("chat_send: deliver=%s, try drive panel via CDP (agent=%s)", raw_deliver, code)
        try:
            from evoflow.tools.builtins.panel_engine import panel_request

            env = panel_request(
                "POST",
                "action",
                body={
                    "action": "employeeChatSend",
                    "params": {
                        "agentCode": code,
                        "sessionKey": sk,
                        "text": text,
                        "taskId": tid,
                        "roleName": str(role.role_name or "").strip(),
                    },
                },
            )
            if isinstance(env, dict) and env.get("ok"):
                result = env.get("result") if isinstance(env.get("result"), dict) else {}
                detail = (
                    result.get("detail")
                    if isinstance(result.get("detail"), dict)
                    else result
                )
                mode = str((detail or {}).get("mode") or "").strip()
                # live = 面板已在自己 chatSend（真流式）；pending-open = 面板刚被拉开排队首发。
                # 两种都代表「面板侧会发」，前端不得再发一遍。
                # 【self-evolution-bot · 2026-11-22 · 第126轮 · 模型:deepseek-v4.1-flash】
                # 改了什么：mode 白名单加 `pending-open-switch`。
                # 为什么：面板挂的是别的会话、需要切换时也属于「面板侧会发」，
                #   漏掉它会让 panel_dispatch 变空 → 前端再 pendingSend → 同一句话发两遍。
                panel_dispatch = (
                    mode if mode in {"pane-live", "pending-open", "pending-open-switch"} else ""
                )
                panel_dispatch_detail = dict(detail or {})
                logger.info(
                    "chat_send: panel dispatch mode=%s agent=%s sk=%s",
                    panel_dispatch or "-",
                    code,
                    (detail or {}).get("sessionKey") or sk,
                )
            else:
                panel_dispatch_detail = {
                    "ok": False,
                    "error": (env or {}).get("error") if isinstance(env, dict) else "panel_request_failed",
                }
                logger.info(
                    "chat_send: panel CDP unavailable (%s); frontend will pendingSend",
                    panel_dispatch_detail.get("error"),
                )
        except Exception as exc:  # noqa: BLE001
            panel_dispatch_detail = {"ok": False, "error": str(exc)}
            logger.warning("chat_send: panel dispatch failed agent=%s err=%s", code, exc)

    # auto：面板驱到了就到此为止（真流式）；驱不到（面板没开 / CDP 不在 / 手机端）
    # 才回落后台 wake —— 那段没有流是物理事实，但用户至少有来有回，不是静默无反应。
    # pane-busy = 面板在但正在跑别的一轮，handleSend 会静默丢消息 → 不许当送达。
    need_wake = raw_deliver == "wake" or (raw_deliver == "auto" and not panel_dispatch)
    if not need_wake:
        wake_result = {
            "skipped": True,
            "reason": "panel_dispatched" if panel_dispatch else "panel_delivery_requested",
        }
    if need_wake:
        try:
            wake_result = wake(
                code,
                goal=text[:800],
                from_agent=from_agent,
                task_id=tid,
                description=text[:2000],
                # source=chat_send → trigger_source dispatch.chat_send → turn-tail
                # 来源类型 employee（from_agent 仍承担「谁发起」归因）。
                source="chat_send",
                resume_round=bool(tid),
                # 【self-evolution-bot · 2026-11-20 · 第100轮 · 模型:deepseek-v4.1-flash-1017】
                # 改了什么：把上面辛苦算出来的 sk 交给 wake（旧代码算完就丢了，wake 恒空钉）。
                # 为什么：面板按 sk 打开（proactive:reviewer:chat:dept-…），服务端却因空钉落
                #   proactive:reviewer:task:2611…，同一句话两个桶、两张脸。20:07 实证：面板桶
                #   20:07:32/34 有来有回，服务端桶 20:07:31→47 另跑一轮还白建一张任务单。
                # pin_is_fresh：这个键是**当下刚算出来的**，不是注册时的旧快照，不许再被
                #   prefer_newest_human_session 协商换掉（否则新 mint 的屏必然被换成旧屏）。
                session_key=sk,
                pin_is_fresh=True,
            )
        except Exception as exc:
            wake_error = str(exc).strip() or type(exc).__name__
            logger.warning("chat_send: wake failed agent=%s err=%s", code, wake_error)

    skipped = bool(isinstance(wake_result, dict) and wake_result.get("skipped"))
    woke = bool(wake_result is not None and not skipped and not wake_error)
    panel_handled = bool(panel_dispatch)
    out: dict[str, Any] = {
        "ok": woke or skipped,
        "agent_code": code,
        "role_name": role.role_name,
        "session_key": sk,
        "task_id": (wake_result or {}).get("task_id") or tid or None,
        "message": text,
        "source": src,
        "client_effect": "employee_chat_send",
        # Only claim queued when a real wake was accepted (not client-effect theater).
        "queued": woke,
        "busy": woke,
        "wake": wake_result,
        # 【self-evolution-bot · 2026-11-21 · 第108轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：明确告诉前端「这一句话该由面板本地发」。
        # 为什么：前端 employee-chat-send-sync.js 现在只看 queued 决定要不要 pendingSend；
        #   加了这条标记后，「谁真正发送」由调用方一次性说清，不靠前端反推。
        # 【self-evolution-bot · 2026-11-21 · 第109轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：panel_delivery 从「调用方想要面板」改成「面板这一腿真的接住了 /
        #   或强制 panel 模式下必须由前端补发」。
        # 为什么：auto 模式下若面板驱不到、已回落 wake（queued=true），此时再说
        #   panel_delivery=true，前端会照 pendingSend 再发一遍 —— 同一句话两遍，
        #   正是第100轮踩过的坑。判据必须是实况，不是意图。
        "panel_delivery": bool(panel_dispatch) or raw_deliver == "panel",
        # 【self-evolution-bot · 2026-11-21 · 第109轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：回 `panel_dispatch` —— 本轮是否**已由服务端经 CDP 驱动面板发送**。
        #   取值 `pane-live`（面板已在自己 chatSend → live SSE）
        #     / `pending-open`（面板刚被拉开，首发排队中）/ 空（CDP 不可用，前端须自己发）。
        # 为什么：第108轮只回标记不驱动，调用方若不是走 agui 工具结果同步的前端，
        #   标记永远没人消费 → 面板里还是啥也看不到。谁发必须一次说清，不能靠消费方猜。
        # 判据：panel_dispatch 非空 → 前端不得再 pendingSend（否则同一句话发两遍）；
        #   为空 → 前端必须 pendingSend（保住有来有回）。
        "panel_dispatch": panel_dispatch,
    }
    # 【self-evolution-bot · 2026-11-22 · 第125轮 · 模型:deepseek-v4.1-flash】
    # 改了什么：自动选会话时若因「目标正在跑」而另开了新会话，把被避开的键显式回给调用方。
    # 为什么：静默换桶会让调用方以为「消息进了那条正在跑的对话」，实际进了新的一条 ——
    #   与第112轮「回执虚报 sk」同一类缺陷（判据：回执里的 sk 必须能读到本次 user 消息）。
    # 判据：busy_avoided_session_key 非空 → 本次是新开的会话，调用方要按新 key 去读。
    if busy_avoided_sk:
        out["busy_avoided_session_key"] = busy_avoided_sk
        out["busy_avoided_reason"] = "target_session_running_new_conversation_minted"
    if panel_dispatch_detail:
        out["panel_dispatch_detail"] = panel_dispatch_detail
    if panel_handled:
        out["ok"] = True
        out["busy"] = True
        out["streaming"] = panel_dispatch == "pane-live"
    # 【self-evolution-bot · 2026-11-21 · 第112轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：回执 session_key 优先取面板真实发送者的 sk（panel_dispatch_detail.sessionKey），
    #   与预计算 sk 不一致时显式暴露 requested_session_key + hint，不许静默虚报。
    # 为什么（真机 21:20）：服务端 list_employee_conversation_sessions 挑出
    #   chat:dept-4de7e33a602b，面板签是 ui.show 开的、自己 mint 了
    #   chat:2026-11-21T13-20-20.208Z；桥按 code 兜底命中 → 消息进后者，回执却回前者。
    # 判据：employees.messages(回执.session_key) 必须能读到本次 user 消息；
    #   sessionKeyMatched=false 时 hint 必有，不得静默。
    if isinstance(panel_dispatch_detail, dict):
        actual_sk = str(panel_dispatch_detail.get("sessionKey") or "").strip()
        matched_raw = panel_dispatch_detail.get("sessionKeyMatched")
        matched_by = panel_dispatch_detail.get("sessionKeyMatchedBy")
        requested_sk = str(sk or "").strip()
        if actual_sk and _employee_owns_session_key(actual_sk, code):
            out["session_key"] = actual_sk
            mismatched = matched_raw is False or (
                bool(requested_sk) and requested_sk != actual_sk
            )
            if mismatched:
                out["requested_session_key"] = requested_sk or None
                out["session_key_matched"] = False
                if matched_by is not None:
                    out["session_key_matched_by"] = matched_by
                # 【self-evolution-bot · 2026-11-22 · 第126轮 · 模型:deepseek-v4.1-flash】
                # 改了什么：pending-open-switch 分支不许说「消息已写入面板当前会话」——
                #   那条消息此刻只是排队，面板要切到新会话才会发。
                # 为什么：本轮实证 19:46:57 旧文案就是这么说的，而真实情况是
                #   code-fallback 把话塞进了正在跑的旧会话。文案必须描述实际路径。
                if panel_dispatch == "pending-open-switch":
                    out["hint"] = (
                        f"面板当前挂的是别的会话，已改为在新会话 {actual_sk or requested_sk} "
                        f"重新打开后再发；本条消息此刻**尚未发送**。"
                        f"请用回执 session_key 查 messages，若为空说明面板未接住。"
                    )
                else:
                    out["hint"] = (
                        f"消息已写入面板当前会话 {actual_sk}；"
                        f"你请求的是 {requested_sk or '（空）'}，二者不同。"
                        "请用回执里的 session_key 查 messages，不要用请求时预计算的键。"
                    )
            elif matched_raw is True:
                out["session_key_matched"] = True
                if matched_by is not None:
                    out["session_key_matched_by"] = matched_by
    if skipped:
        out["skipped"] = True
        out["skip_reason"] = str((wake_result or {}).get("reason") or (wake_result or {}).get("message") or "")
    if wake_error:
        out["ok"] = False
        out["queued"] = False
        out["busy"] = False
        out["error"] = wake_error
        out["hint"] = (
            "chat_send 未能叫醒员工（服务端 wake 失败）。"
            "请改用 employees.dispatch / employees.wake，或检查对方是否 active / 上游交工是否待审。"
        )
    if ignored_caller_session:
        out["ignored_caller_session_key"] = raw_sk

    init_sk_icon = (
        str(initiator_session_key or "").strip()
        or caller_ambient_sk
        or (raw_sk if ignored_caller_session else "")
    )

    # Collab completion callback (desktop toast + hidden task-notification resume).
    # Default on when initiator screen is known; explicit False wins.
    try:
        from evoflow.authz.agent_actor import resolve_invoker_stamp
        from evoflow.collab.chat_callback import register_collab_chat_call

        stamp = resolve_invoker_stamp()
        init_sk = init_sk_icon or str(stamp.get("session_key") or "").strip()
        init_agent = (
            str(stamp.get("raised_by") or "").strip()
            or str(from_agent or "").strip()
        )
        init_pid = str(stamp.get("principal_id") or stamp.get("created_by") or "").strip()
        notify = True if notify_on_complete is None else bool(notify_on_complete)
        resume = True if auto_resume is None else bool(auto_resume)
        target_sk = str(out.get("session_key") or sk or "").strip()
        duty_run_id = ""
        if isinstance(wake_result, dict):
            duty_run_id = str(
                wake_result.get("duty_run_id") or wake_result.get("run_id") or ""
            ).strip()
        call = register_collab_chat_call(
            target_agent=code,
            target_session_key=target_sk,
            target_duty_run_id=duty_run_id,
            initiator_agent=init_agent,
            initiator_session_key=init_sk,
            initiator_principal_id=init_pid,
            notify_on_complete=notify,
            auto_resume=resume,
            source="chat_send",
            goal_preview=text[:240],
        )
        if call.get("call_id"):
            out["collab_chat_call_id"] = call["call_id"]
            out["collab_chat_call_status"] = call.get("status")
            out["notify_on_complete"] = bool(call.get("notify_on_complete"))
    except Exception:
        logger.debug("chat_send: collab callback register failed agent=%s", code, exc_info=True)

    # Bottom-dock avatar on the caller chat.
    try:
        _maybe_register_origin_employee_icon(
            out if isinstance(out, dict) else {},
            agent_code=code,
            role_name=str(role.role_name or ""),
            origin_session_key=init_sk_icon,
            employee_session_key=str(out.get("session_key") or sk or "").strip(),
            task_id=tid,
            duty_run_id=str(
                (wake_result or {}).get("duty_run_id")
                or (wake_result or {}).get("run_id")
                or ""
            ).strip()
            if isinstance(wake_result, dict)
            else "",
            source="chat_send",
            goal_preview=text,
            from_agent=from_agent,
            register_collab=False,
        )
    except Exception:
        logger.debug("chat_send: origin employee icon failed agent=%s", code, exc_info=True)

    return out


def list_chat_messages(
    agent_code: str,
    *,
    session_key: str = "",
    task_id: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    """Return recent transcript rows for Xiaomi / platform to inspect results."""
    from evoflow.persistence.chat_message_repositories import list_messages_for_display_all
    from evoflow.proactive.chat_session import (
        list_employee_conversation_sessions,
        proactive_session_key,
        proactive_task_session_key,
    )

    code = str(agent_code or "").strip()
    if not code:
        raise ValidationError("agent_code is required")
    role = ProactiveRepository.get_role(code)
    if not role:
        raise NotFoundError(f"Role '{code}' not found")

    lim = max(1, min(int(limit or 20), 100))
    tid = str(task_id or "").strip()
    sk = str(session_key or "").strip()
    # 同 chat_send：忽略注入进来的主聊 / 非本岗 session_key
    if sk and not _employee_owns_session_key(sk, code):
        sk = ""
    if not sk:
        if tid:
            sk = proactive_task_session_key(code, tid)
        else:
            convs = list_employee_conversation_sessions(code, limit=20)
            preferred = next(
                (
                    c
                    for c in convs
                    if str(c.get("kind") or "") in {"chat", "task", "duty"}
                    and _employee_owns_session_key(str(c.get("session_key") or ""), code)
                ),
                None,
            )
            sk = (
                str((preferred or {}).get("session_key") or "").strip()
                or proactive_session_key(code)
            )

    raw = list_messages_for_display_all(sk, max_rows=max(lim * 3, 60), include_hidden=False)
    rows = list(raw.get("messages") or []) if isinstance(raw, dict) else []
    if not isinstance(rows, list):
        rows = []

    def _extract_text(row: dict[str, Any]) -> str:
        direct = str(row.get("content") or row.get("text") or row.get("body") or "").strip()
        if direct:
            return direct
        payload = row.get("content_json")
        if isinstance(payload, str):
            return payload.strip()
        if isinstance(payload, dict):
            for key in ("text", "content", "body"):
                v = payload.get(key)
                if isinstance(v, str) and v.strip():
                    return v.strip()
            parts = payload.get("parts") or payload.get("content")
            if isinstance(parts, list):
                bits: list[str] = []
                for p in parts:
                    if isinstance(p, str) and p.strip():
                        bits.append(p.strip())
                    elif isinstance(p, dict):
                        t = str(p.get("text") or p.get("content") or "").strip()
                        if t:
                            bits.append(t)
                return "\n".join(bits).strip()
        if isinstance(payload, list):
            bits = []
            for p in payload:
                if isinstance(p, str) and p.strip():
                    bits.append(p.strip())
                elif isinstance(p, dict):
                    t = str(p.get("text") or p.get("content") or "").strip()
                    if t:
                        bits.append(t)
            return "\n".join(bits).strip()
        return ""

    # Keep last N user/assistant only; slim for tool consumption
    def _row_ts(row: dict[str, Any]) -> str | None:
        """Prefer explicit ISO strings; else format ``created_at_ms``.

        【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
        改了什么：取值链补 ``timestamp``（display 行的原生 ISO 键）。
        为什么：``rows`` 来自 ``list_messages_for_display_all`` → ``_row_to_display_dict``，
        那一层的 ISO 时间键就叫 ``timestamp``，既不叫 ``created_at`` 也不叫 ``createdAt``
        ⇒ 现网实测每条 ``created_at: null``，「最近几条对话」看不出先后。
        现在 display 行也补了原始 ``created_at_ms``，两条路都留。
        """
        for key in ("created_at", "createdAt", "created_at_iso", "timestamp"):
            v = str(row.get(key) or "").strip()
            if v:
                return v
        ms = row.get("created_at_ms")
        if ms is None:
            return None
        try:
            from datetime import datetime, timedelta, timezone

            ts = datetime.fromtimestamp(float(ms) / 1000.0, tz=timezone(timedelta(hours=8)))
            return ts.strftime("%Y-%m-%dT%H:%M:%S+08:00")
        except (TypeError, ValueError, OSError):
            return None

    slim: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        role_name = str(row.get("role") or "").strip().lower()
        if role_name not in {"user", "assistant", "human", "ai"}:
            continue
        content = _extract_text(row)
        if not content:
            continue
        slim.append(
            {
                "role": "user" if role_name in {"user", "human"} else "assistant",
                "content": content[:4000],
                "created_at": _row_ts(row),
            }
        )
    slim = slim[-lim:]
    last_assistant = ""
    for row in reversed(slim):
        if str(row.get("role") or "") == "assistant":
            last_assistant = str(row.get("content") or "")
            break
    return {
        "ok": True,
        "agent_code": code,
        "role_name": role.role_name,
        "session_key": sk,
        "task_id": tid or None,
        "count": len(slim),
        "messages": slim,
        "last_assistant_text": last_assistant[:2000] if last_assistant else "",
    }
