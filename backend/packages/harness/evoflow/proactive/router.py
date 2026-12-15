"""Proactive AI API Router.

REST endpoints for managing embodied AI roles, viewing initiatives,
processing approval decisions, and querying engine status.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Body, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator

from evoflow.authz.http_guard import require_org_admin
from evoflow.proactive.models import (
    InitiativeRiskLevel,
    ProactiveAutonomyLevel,
    ProactiveRole,
    ProactiveRoleConfig,
    normalize_role_status,
)
from evoflow.proactive.repositories import ProactiveRepository
from evoflow.timeutil import utc_now_iso_z

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/proactive", tags=["proactive"])


def _get_proactive_runner():
    """Lazy: runner pulls in the proactive engine; keep router import light for startup."""
    from evoflow.proactive.runner import get_proactive_runner

    return get_proactive_runner()


def _require_role_agent(request: Request, agent_code: str) -> None:
    """ACL gate: caller must be allowed to see the underlying agent for this duty role.

    Missing in 0.5.8 ACL wiring — call sites were added without this helper, so
    resume/pause/heartbeat raised NameError (surfaced to Panel as opaque HTTP errors).
    """
    from evoflow.authz.http_guard import require_agent_visible

    code = str(agent_code or "").strip()
    if not code:
        raise HTTPException(status_code=422, detail="agent_code required")
    require_agent_visible(request, code)


def _filter_roles_for_request(request: Request, roles: list[Any]) -> list[Any]:
    """Return roles whose underlying agents are visible to the caller (anti-IDOR)."""
    from evoflow.authz.http_guard import resolve_authz_from_request
    from evoflow.persistence import config_repositories as cfg_repo

    authz = resolve_authz_from_request(request)
    if authz.get("is_admin") or not str(authz.get("principal_id") or "").strip():
        return list(roles)
    out: list[Any] = []
    for role in roles:
        code = str(getattr(role, "agent_code", "") or "").strip().lower()
        if not code or code == "main":
            out.append(role)
            continue
        if cfg_repo.agent_visible_to_principal(
            code,
            str(authz.get("principal_id") or ""),
            is_admin=False,
            personal_scope=authz.get("personal_scope"),
            org_scope=authz.get("org_scope"),
        ):
            out.append(role)
    return out


# ═══════════════════════════════════════════════════════════════════════
#  Request / Response models
# ═══════════════════════════════════════════════════════════════════════


class CreateRoleRequest(BaseModel):
    agent_code: str = Field(..., description="Unique agent code (links to evoflow_agents)")
    role_name: str = Field(..., description="Role display name")
    department: str = Field("", description="Department name")
    responsibilities: list[str] = Field(default_factory=list)
    workspace_path: str = Field("", description="Bound local workspace absolute path")
    knowledge_vault_ids: list[str] = Field(
        default_factory=list,
        description="Bound knowledge base ids (owned KBs only; Obsidian vault support removed)",
    )
    kpis: list[Any] = Field(
        default_factory=list,
        description="KPI 条目：字符串或 {name,target,probe}；probe=eslint_count|build_ok|file_exists",
    )
    autonomy_level: str = Field(
        "approval_for_all",
        description="full_auto|approval_for_risky|approval_for_all — default requires approval before execute",
    )
    max_initiatives_per_cycle: int = Field(3)
    risk_threshold: str = Field("medium", description="low|medium|high|critical")
    risk_threshold_enabled: bool = Field(
        False,
        description="是否启用 risk_threshold 参与审批判定（默认关闭＝沿用 autonomy_level）",
    )
    approval_channels: list[str] = Field(default_factory=lambda: ["desktop"])
    approval_timeout_minutes: int = Field(30)
    heartbeat_rrule: str = Field(
        "",
        description="Legacy RRULE; prefer heartbeat_schedule (5-field cron)",
    )
    heartbeat_schedule: str = Field(
        "off",
        description="5-field cron, or 'off' = 关闭巡检（新建默认；有活再开频率）",
    )
    soul_md: str = Field("")
    think_mode: str = Field("agent_loop", description="agent_loop|prompt_only")
    model_name: str = Field("", description="Override model for this role; empty uses agent/app default")
    max_turns: int = Field(10, description="Agent loop max turns")
    timeout_seconds: int = Field(0, description="Single think timeout (s); 0/empty = unlimited")
    skills: list[str] = Field(default_factory=list)
    # 巡检时段 — 默认 09:00~20:00，该时段外不自动巡检
    work_schedule_enabled: bool = Field(True, description="是否启用巡检时段限制")
    work_start_hour: int = Field(9, ge=0, le=23, description="巡检开始时（本地小时，含）")
    work_end_hour: int = Field(20, ge=0, le=23, description="巡检结束时（本地小时，不含）")
    approval_timeout_by_type: dict[str, int] = Field(
        default_factory=dict,
        description="按action_type设置审批超时(分钟)，如 {'code_change': 1440}；空=用approval_timeout_minutes",
    )
    daily_budget_usd: float = Field(0.0, description="每日成本预算(USD)，0=不限")
    per_run_budget_usd: float = Field(0.0, description="单次巡检预算(USD)，0=不限")
    budget_exceed_policy: str = Field(
        "skip_patrol",
        description="超额策略: skip_patrol|pause_role|notify_only",
    )
    reports_to: str = Field(
        "",
        description="直属上级 agent_code；空=顶层/未设置",
    )
    status: str = Field(
        "active",
        description="active|paused|draft — draft=未上岗（不巡检）",
    )


class UpdateRoleRequest(BaseModel):
    role_name: str | None = None
    department: str | None = None
    responsibilities: list[str] | None = None
    workspace_path: str | None = None
    knowledge_vault_ids: list[str] | None = None
    kb_injection: dict[str, Any] | None = None
    kpis: list[Any] | None = None
    autonomy_level: str | None = None
    max_initiatives_per_cycle: int | None = None
    risk_threshold: str | None = None
    risk_threshold_enabled: bool | None = None
    approval_channels: list[str] | None = None
    approval_timeout_minutes: int | None = None
    heartbeat_rrule: str | None = None
    heartbeat_schedule: str | None = None
    soul_md: str | None = None
    think_mode: str | None = None
    thinking_enabled: bool | None = None  # None=跟随默认, True=启用思考, False=禁用思考
    vision_enabled: bool | None = None  # None=跟随模型, True=启用识图, False=关闭识图
    model_name: str | None = None
    max_turns: int | None = None
    timeout_seconds: int | None = None
    skills: list[str] | None = None
    status: str | None = None
    dnd_enabled: bool | None = None
    dnd_start_hour: int | None = None
    dnd_end_hour: int | None = None
    work_schedule_enabled: bool | None = None
    work_start_hour: int | None = None
    work_end_hour: int | None = None
    approval_timeout_by_type: dict[str, int] | None = None
    daily_budget_usd: float | None = None
    per_run_budget_usd: float | None = None
    budget_exceed_policy: str | None = None
    reports_to: str | None = Field(
        None,
        description="直属上级 agent_code；传空字符串清除",
    )
    new_agent_code: str | None = Field(
        None,
        description="Rebind this duty role to another Agent (must exist and not already hired)",
    )
    # Memory gate (canonical) + remaining prompt injection toggles
    memory_enabled: bool | None = None  # 记忆总闸（默认 True）
    inject_user_profile: bool | None = None  # 用户画像注入
    inject_memory: bool | None = None  # deprecated → memory_enabled
    inject_assets: bool | None = None  # deprecated → memory_enabled
    inject_skills: bool | None = None  # 技能描述注入
    inject_kb: bool | None = None  # 知识库检索结果注入
    inject_soul: bool | None = None  # SOUL.md 人设注入


class ApprovalDecisionRequest(BaseModel):
    decision: str = Field(..., description="approved|rejected")
    decided_by: str = Field("user")
    comment: str = Field("")
    rejection_reason: str = Field("", description="用户拒绝时的理由，用于优化AI提案质量")


class HeartbeatRequest(BaseModel):
    """Optional body for「立即开工」."""

    focus: str = Field(
        "",
        description="本轮事项/关注点（可选）；空则按岗位职责正常巡检",
    )


class DispatchTaskRequest(BaseModel):
    goal: str = Field(..., description="用户指定的任务目标（必填），员工本轮必须围绕它工作")
    description: str = Field("", description="补充说明（可选）")
    priority: str = Field("normal", description="low|normal|high|urgent")
    source: str = Field(
        "manual",
        description="chat_mention|employee_page|manual|role|xiaomi",
    )
    from_agent: str = Field(
        "",
        description="叫醒/派发方 agent_code（同事跨岗或小V）；写入 Task.raised_by / woken_by",
    )
    related_task_id: str = Field(
        "",
        description="已有看板 Task id；有则复用该行，不再新建包装单",
    )
    round_id: str = Field(
        "",
        description="沿用已有值班 round_id（续跑同一工作轨迹）；空则新开 dispatch:…",
    )
    resume_round: bool = Field(
        False,
        description="为 true 且未传 round_id 时，从 related_task 的 round_id/source_ref 续跑",
    )
    fresh_round: bool = Field(
        False,
        description="强制新开一轮（忽略 resume_round / 任务上旧 round_id）",
    )
    skip_done_guard: bool = Field(
        False,
        description="下游回执等系统叫醒：即使 goal 引用已结案 Task 也仍派发",
    )
    interrupt: bool = Field(
        False,
        description="为 true 时中断员工当前轮次再派发；默认忙碌则排队",
    )
    # 【self-evolution-bot · 2026-11-17 · 第28轮】把本轮投回调用方指定的那一屏对话。
    #   为什么：装完机自验证要回到用户正看着的那个对话，而 resolve_work_session_key
    #   只产 task/duty 两支，真人对话键 proactive:{code}:chat:{stamp} 永远选不到 ——
    #   wake 只能另起值班会话，用户那句"续不上当前对话"就是这个。
    #   第17轮已把 pinned_session_key 接进 engine/runner，但接口层没这个字段，
    #   键传不进来，等于白接。空值 = 原行为（自动分桶），不影响任何现有调用方。
    #   所有权校验在 normalize_pinned_session_key（别人的键/老键/ambient 键一律丢弃）。
    session_key: str = Field(
        "",
        description="把本轮投回指定真人会话键（proactive:{code}:chat:{stamp}）；空则按 task/duty 自动分桶",
    )

    @field_validator("priority")
    @classmethod
    def _validate_priority(cls, v: str) -> str:
        valid = {"low", "normal", "high", "urgent"}
        s = str(v or "normal").strip().lower() or "normal"
        if s not in valid:
            raise ValueError(f"Invalid priority: {v!r} (expected one of: {', '.join(sorted(valid))})")
        return s


class EventEmitRequest(BaseModel):
    event_type: str = Field(
        ...,
        description="git_push|ci_failed|pr_created|pr_updated",
    )
    agent_code: str = Field(..., description="Target proactive role")
    goal: str = Field("", description="Override default event goal")
    description: str = Field("", description="Event detail for the duty brief")


class OverlapCheckRequest(BaseModel):
    agent_code: str = Field("", description="Candidate agent_code (excluded from compare when editing)")
    responsibilities: list[str] = Field(
        default_factory=list,
        description="Legacy duty lines; prefer system_prompt when present",
    )
    system_prompt: str = Field("", description="Agent system prompt (preferred overlap source)")
    role_name: str = Field("")
    exclude_agent_code: str = Field("", description="Skip this role when editing self")


# ═══════════════════════════════════════════════════════════════════════
#  Role endpoints
# ═══════════════════════════════════════════════════════════════════════


def _list_roles_payload(status: str | None) -> dict[str, Any]:
    """List + serialize off the event loop (``_role_to_dict`` may touch disk/cache)."""
    roles = ProactiveRepository.list_roles(status=status)
    return {
        "roles": [_role_to_dict(r) for r in roles],
        "count": len(roles),
    }


@router.get("/roles")
async def list_roles(
    status: str | None = Query(None, description="Filter by status: active|paused|draft"),
) -> dict[str, Any]:
    if status is not None:
        try:
            status = normalize_role_status(status)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    return await asyncio.to_thread(_list_roles_payload, status)


@router.get("/org-tree")
async def get_org_tree(
    status: str | None = Query(
        None,
        description=(
            "Optional status filter. Default empty = fixed org chart (all active + paused + draft roles). "
            "Pass active|paused|draft to filter. "
        ),
    ),
) -> dict[str, Any]:
    """Organization chart forest based on ``config.reports_to``.

    Default is the **fixed** reporting graph (active + paused + draft): 在岗/请假
    does not reshape the tree — status is metadata only.

    When an explicit status filter is set, missing managers on the reporting
    path are kept as ``is_bridge`` nodes so the tree does not flatten.
    """
    from evoflow.proactive.org import (
        build_org_forest,
        reports_to_code,
        with_reporting_bridges,
    )

    st = str(status or "").strip() or None
    if st is not None:
        try:
            st = normalize_role_status(st)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    full = await asyncio.to_thread(ProactiveRepository.list_roles, status=None)
    if st is None:
        roles = full
    else:
        visible = [r for r in full if str(r.status or "").strip() == st]
        roles = with_reporting_bridges(visible, full)
    forest = build_org_forest(roles)
    flat = [
        {
            "agent_code": r.agent_code,
            "role_name": r.role_name,
            "department": r.department or "",
            "reports_to": reports_to_code(r),
            "status": r.status,
            "is_bridge": bool(st) and str(r.status or "").strip() != st,
        }
        for r in roles
    ]
    primary_count = sum(1 for r in roles if not st or str(r.status or "").strip() == st)
    return {
        "forest": forest,
        "roles": flat,
        "count": primary_count,
        "filter_status": st,
    }


class DepartmentCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    avatar: str | None = Field(
        None,
        description="部门头像预设 id（见 /departments/avatar-presets）；空/不传则随机分配",
    )


class DepartmentUpdateRequest(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=64)
    head_agent_code: str | None = Field(
        None,
        description="Department head agent_code; empty string clears",
    )
    avatar: str | None = Field(
        None,
        description="部门头像：预设 id（见 /departments/avatar-presets）、`image`（已上传的自定义图），或空字符串清除",
    )
    align_unmanaged: bool = Field(
        False,
        description="When setting a head, point members with empty reports_to at the head",
    )


class DepartmentMembersRequest(BaseModel):
    agent_codes: list[str] = Field(default_factory=list)


@router.get("/departments")
async def list_departments(request: Request) -> dict[str, Any]:
    """Managed department catalog (synced from role.department labels on read)."""
    require_org_admin(request)
    from evoflow.proactive.departments import DepartmentRepository

    items = await asyncio.to_thread(DepartmentRepository.list_departments, with_members=True)
    return {"departments": items, "count": len(items)}


@router.post("/departments")
async def create_department(request: Request, body: DepartmentCreateRequest) -> dict[str, Any]:
    require_org_admin(request)
    from evoflow.proactive.departments import DepartmentRepository

    try:
        row = await asyncio.to_thread(DepartmentRepository.create, name=body.name, avatar=body.avatar)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {
        "ok": True,
        "department": {
            **row,
            "member_count": 0,
            "members": [],
            "head_agent_code": "",
            "head_role_name": "",
        },
    }


@router.get("/departments/avatar-presets")
async def list_department_avatar_presets() -> dict[str, Any]:
    """Built-in department cutouts for the org board / dept info panel."""
    from evoflow.config.dept_avatar_presets import list_presets

    # Keep in sync with evopanel DEPT_AVATAR_PRESET_ASSET_REV when replacing PNGs.
    asset_rev = "cool-slate-v1"
    presets = [
        {
            "id": row["id"],
            "label": row["label"],
            "url": f"/api/proactive/departments/avatar-presets/{row['id']}?v={asset_rev}",
        }
        for row in list_presets()
    ]
    return {"presets": presets, "count": len(presets)}


@router.get("/departments/avatar-presets/{preset_id}")
async def get_department_avatar_preset(preset_id: str):
    from evoflow.config.dept_avatar_presets import content_type_for_preset, preset_path

    path = preset_path(preset_id)
    if not path:
        raise HTTPException(status_code=404, detail=f"Department avatar preset '{preset_id}' not found")
    return FileResponse(path, media_type=content_type_for_preset(path))


@router.get(
    "/departments/{dept_id}/avatar",
    summary="Get Department Custom Avatar",
    description="Serve the uploaded department avatar image (404 when none).",
    responses={404: {"description": "No uploaded avatar file"}},
)
async def get_department_avatar(dept_id: str):
    from evoflow.config.dept_avatars import avatar_path_for, avatar_revision_for, content_type_for

    path = avatar_path_for(dept_id)
    if not path:
        raise HTTPException(status_code=404, detail="Department avatar not found")
    rev = avatar_revision_for(dept_id) or "0"
    return FileResponse(
        path,
        media_type=content_type_for(path),
        headers={
            "Cache-Control": "private, max-age=0, must-revalidate",
            "ETag": f'"{rev}"',
        },
    )


@router.post(
    "/departments/{dept_id}/avatar",
    summary="Upload Department Custom Avatar",
    description="Upload a WebP/PNG cutout; sets the department avatar to 'image'.",
)
async def upload_department_avatar(
    request: Request,
    dept_id: str,
    file: UploadFile = File(...),
):
    require_org_admin(request)
    from evoflow.config.dept_avatars import delete_avatar_file, save_avatar_bytes
    from evoflow.proactive.departments import DepartmentRepository

    if not await asyncio.to_thread(DepartmentRepository.get, dept_id):
        raise HTTPException(status_code=404, detail="部门不存在")
    data = await file.read()
    try:
        save_avatar_bytes(dept_id, data)
        row = await asyncio.to_thread(DepartmentRepository.set_avatar, dept_id, avatar="image")
    except ValueError as e:
        delete_avatar_file(dept_id)
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"ok": True, "department": row}


@router.delete(
    "/departments/{dept_id}/avatar",
    summary="Remove Department Custom Avatar File",
    description="Delete the uploaded file (does not change the avatar field).",
)
async def delete_department_avatar_file(request: Request, dept_id: str):
    require_org_admin(request)
    from evoflow.config.dept_avatars import delete_avatar_file

    delete_avatar_file(dept_id)
    return {"ok": True}


@router.put("/departments/{dept_id}")
async def update_department(request: Request, dept_id: str, body: DepartmentUpdateRequest) -> dict[str, Any]:
    require_org_admin(request)
    from evoflow.proactive.departments import DepartmentRepository

    try:
        row: dict[str, Any] | None = None
        if body.name is not None:
            row = await asyncio.to_thread(DepartmentRepository.rename, dept_id, name=body.name)
        if body.head_agent_code is not None:
            row = await asyncio.to_thread(
                DepartmentRepository.set_head,
                dept_id,
                head_agent_code=body.head_agent_code,
                align_unmanaged=bool(body.align_unmanaged),
            )
        if body.avatar is not None:
            row = await asyncio.to_thread(DepartmentRepository.set_avatar, dept_id, avatar=body.avatar)
        if row is None:
            raise HTTPException(status_code=400, detail="请提供 name、head_agent_code 或 avatar")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    items = await asyncio.to_thread(DepartmentRepository.list_departments, with_members=True)
    for d in items:
        if str(d.get("id")) == str(row.get("id")):
            return {"ok": True, "department": d}
    return {"ok": True, "department": row}


@router.delete("/departments/{dept_id}")
async def delete_department(request: Request, dept_id: str) -> dict[str, Any]:
    require_org_admin(request)
    from evoflow.proactive.departments import DepartmentRepository

    try:
        await asyncio.to_thread(DepartmentRepository.delete, dept_id, clear_members=True)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"ok": True}


@router.put("/departments/{dept_id}/members")
async def set_department_members(request: Request, dept_id: str, body: DepartmentMembersRequest) -> dict[str, Any]:
    """Replace the member roster for a department."""
    require_org_admin(request)
    from evoflow.proactive.departments import DepartmentRepository

    try:
        dept = await asyncio.to_thread(DepartmentRepository.set_members, dept_id, body.agent_codes or [])
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"ok": True, "department": dept}


@router.get("/roles/{agent_code}")
async def get_role(agent_code: str) -> dict[str, Any]:
    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    # Include recent initiatives
    initiatives = await asyncio.to_thread(
        ProactiveRepository.list_initiatives, role_agent_code=agent_code, limit=10
    )
    result = _role_to_dict(role)
    result["recent_initiatives"] = [_initiative_to_dict(i) for i in initiatives]
    try:
        from evoflow.proactive.org import org_chart_for_role

        result["org"] = org_chart_for_role(
            role,
            # 组织关系固定：用全员花名册，不因请假把上级/下级裁掉
            roster=list(await asyncio.to_thread(ProactiveRepository.list_roles, status=None)),
        )
    except Exception:
        result["org"] = None
    return result


class CreateEmployeeRequest(BaseModel):
    """One-step employee create: capability pack + duty contract."""

    role_name: str = Field(..., description="显示名（与 agent_name 同步）")
    agent_code: str = Field("", description="可选；空则自动生成")
    agent_name: str = Field("", description="智能体显示名；默认同 role_name")
    department: str = Field("")
    responsibilities: list[str] = Field(
        default_factory=list,
        description="兼容旧字段；会合并进 system_prompt 后清空",
    )
    system_prompt: str = Field("", description="智能体系统提示词（名称/提示词单源）")
    workspace_path: str = Field("")
    knowledge_vault_ids: list[str] = Field(default_factory=list)
    autonomy_level: str = Field("approval_for_all")
    heartbeat_schedule: str = Field("off", description="新建默认关闭巡检；或 5-field cron")
    think_mode: str = Field("agent_loop")
    model_name: str = Field("")
    reports_to: str = Field("")
    status: str = Field("active")
    description: str = Field("")
    soul: str = Field("")
    soul_md: str = Field("")


@router.post("/employees")
async def create_employee_endpoint(request: Request, req: CreateEmployeeRequest) -> dict[str, Any]:
    """Create employee without requiring a prior Agents-page create."""
    require_org_admin(request)
    from evoflow.admin.employees import create_employee
    from evoflow.admin.errors import ConflictError, NotFoundError, ValidationError

    payload = req.model_dump()
    try:
        detail = create_employee(payload)
    except ConflictError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except NotFoundError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except Exception as e:
        logger.exception("create_employee failed")
        raise HTTPException(status_code=500, detail=str(e)) from e
    return {"ok": True, **detail}


@router.post("/roles")
async def create_role(request: Request, req: CreateRoleRequest) -> dict[str, Any]:
    agent_code = str(req.agent_code or "").strip()
    if agent_code:
        _require_role_agent(request, agent_code)
    if not agent_code:
        raise HTTPException(status_code=400, detail="agent_code is required")

    existing = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if existing:
        raise HTTPException(status_code=409, detail=f"Role '{agent_code}' already exists")

    # Must bind to an existing Agent (智能体) — employee is a duty contract, not a new agent
    try:
        from evoflow.admin.agents import get_agent
        from evoflow.admin.errors import NotFoundError, ValidationError

        agent_row = get_agent(agent_code)
        agent_code = str(agent_row.get("agent_code") or agent_code).strip()
    except NotFoundError as e:
        raise HTTPException(
            status_code=400,
            detail=f"智能体「{agent_code}」不存在，请使用「加人」或先到「智能体」页创建",
        ) from e
    except ValidationError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    try:
        autonomy = ProactiveAutonomyLevel(req.autonomy_level)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid autonomy_level: {req.autonomy_level}")
    try:
        risk = InitiativeRiskLevel(req.risk_threshold)
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Invalid risk_threshold: {req.risk_threshold}")

    role_name = str(req.role_name or "").strip()
    # 岗位名必须是职位标题；禁止默认成智能体名或英文 agent_code（空则前端显示「未命名岗位」）
    if role_name == agent_code:
        role_name = ""

    from evoflow.proactive.prompt import validate_agent_knowledge_ids

    try:
        vault_ids = validate_agent_knowledge_ids(list(req.knowledge_vault_ids or []))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    config = ProactiveRoleConfig(
        responsibilities=req.responsibilities,
        workspace_path=str(req.workspace_path or "").strip(),
        knowledge_vault_ids=vault_ids,
        kpis=req.kpis,
        autonomy_level=autonomy,
        max_initiatives_per_cycle=req.max_initiatives_per_cycle,
        risk_threshold=risk,
        risk_threshold_enabled=bool(req.risk_threshold_enabled),
        approval_channels=req.approval_channels,
        approval_timeout_minutes=req.approval_timeout_minutes,
        soul_md=req.soul_md,
        think_mode=req.think_mode,
        model_name=str(req.model_name or "").strip(),
        max_turns=req.max_turns,
        timeout_seconds=req.timeout_seconds,
        skills=req.skills,
        work_schedule_enabled=req.work_schedule_enabled,
        work_start_hour=req.work_start_hour,
        work_end_hour=req.work_end_hour,
        approval_timeout_by_type=req.approval_timeout_by_type or {},
        daily_budget_usd=req.daily_budget_usd or 0.0,
        per_run_budget_usd=req.per_run_budget_usd or 0.0,
        budget_exceed_policy=str(req.budget_exceed_policy or "skip_patrol").strip() or "skip_patrol",
    )
    # Validate reports_to after config shell exists (needs roster lookup).
    reports_raw = str(req.reports_to or "").strip()
    if reports_raw:
        from evoflow.proactive.org import would_create_cycle

        if reports_raw == agent_code:
            raise HTTPException(status_code=400, detail="reports_to cannot be yourself")
        mgr = await asyncio.to_thread(ProactiveRepository.get_role, reports_raw)
        if not mgr:
            raise HTTPException(status_code=400, detail=f"reports_to role '{reports_raw}' not found")
        roster = await asyncio.to_thread(ProactiveRepository.list_roles)
        # Include the new role shell for cycle check once saved; for hire, only check mgr exists.
        if would_create_cycle(agent_code, reports_raw, roster):
            raise HTTPException(status_code=400, detail=f"reports_to '{reports_raw}' would create a cycle")
        config.reports_to = reports_raw
    try:
        initial_status = normalize_role_status(req.status or "active")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e

    now = utc_now_iso_z()
    from evoflow.proactive.schedule import apply_schedule_input, compute_next_duty_iso

    role = ProactiveRole(
        agent_code=agent_code,
        role_name=role_name,
        department=req.department,
        config=config,
        heartbeat_rrule="",
        heartbeat_schedule="",
        status=initial_status,
        next_heartbeat_at=(
            None  # set below after role exists
        ),
        created_at=now,
        updated_at=now,
    )
    apply_schedule_input(
        role,
        heartbeat_schedule=req.heartbeat_schedule,
        heartbeat_rrule=req.heartbeat_rrule or None,
    )
    if initial_status == "active":
        role.next_heartbeat_at = compute_next_duty_iso(role)
    await asyncio.to_thread(ProactiveRepository.save_role, role)
    logger.info(
        "proactive.role.created agent_code=%s name=%s status=%s",
        agent_code,
        role_name,
        initial_status,
    )
    return _role_to_dict(role)


@router.put("/roles/{agent_code}")
async def update_role(request: Request, agent_code: str, req: UpdateRoleRequest) -> dict[str, Any]:
    _require_role_agent(request, agent_code)
    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")

    new_code = str(req.new_agent_code or "").strip()
    if new_code and new_code != agent_code:
        from evoflow.admin.agents import get_agent
        from evoflow.admin.errors import NotFoundError, ValidationError

        try:
            agent_row = get_agent(new_code)
            new_code = str(agent_row.get("agent_code") or new_code).strip()
        except NotFoundError as e:
            raise HTTPException(
                status_code=400,
                detail=f"智能体「{new_code}」不存在，请先到「智能体」页创建",
            ) from e
        except ValidationError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        runner = _get_proactive_runner()
        await runner.cancel_role(agent_code)
        try:
            role = await asyncio.to_thread(ProactiveRepository.rebind_role, agent_code, new_code)
        except ValueError as e:
            raise HTTPException(status_code=409, detail=str(e)) from e
        except KeyError as e:
            raise HTTPException(status_code=404, detail=str(e)) from e
        agent_code = new_code

    if req.role_name is not None:
        next_name = str(req.role_name or "").strip()
        # Reject empty/"None" so a bad client cannot collapse the Chinese title to agent_code.
        if next_name and next_name.casefold() not in {"none", "null", "undefined"}:
            role.role_name = next_name
    if req.department is not None:
        role.department = req.department
    if req.status is not None:
        try:
            role.status = normalize_role_status(req.status)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    schedule_changed = False
    if req.heartbeat_schedule is not None or req.heartbeat_rrule is not None:
        from evoflow.proactive.schedule import apply_schedule_input

        schedule_changed = apply_schedule_input(
            role,
            heartbeat_schedule=req.heartbeat_schedule,
            heartbeat_rrule=req.heartbeat_rrule,
        )

    cfg = role.config
    if req.responsibilities is not None:
        cfg.responsibilities = req.responsibilities
    if req.workspace_path is not None:
        cfg.workspace_path = str(req.workspace_path or "").strip()
    if req.knowledge_vault_ids is not None:
        from evoflow.proactive.prompt import validate_agent_knowledge_ids

        try:
            cfg.knowledge_vault_ids = validate_agent_knowledge_ids(list(req.knowledge_vault_ids or []))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
    if req.kb_injection is not None:
        from evoflow.config.agents_config import KbInjectionConfig

        cfg.kb_injection = KbInjectionConfig.from_dict(dict(req.kb_injection or {})).to_dict()
    if req.kpis is not None:
        cfg.kpis = req.kpis
    if req.autonomy_level is not None:
        try:
            cfg.autonomy_level = ProactiveAutonomyLevel(req.autonomy_level)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid autonomy_level: {req.autonomy_level}")
    if req.max_initiatives_per_cycle is not None:
        cfg.max_initiatives_per_cycle = req.max_initiatives_per_cycle
    if req.risk_threshold is not None:
        try:
            cfg.risk_threshold = InitiativeRiskLevel(req.risk_threshold)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid risk_threshold: {req.risk_threshold}")
    if req.risk_threshold_enabled is not None:
        cfg.risk_threshold_enabled = bool(req.risk_threshold_enabled)
    if req.approval_channels is not None:
        cfg.approval_channels = req.approval_channels
    if req.approval_timeout_minutes is not None:
        cfg.approval_timeout_minutes = req.approval_timeout_minutes
    if req.soul_md is not None:
        cfg.soul_md = req.soul_md
    if req.think_mode is not None:
        cfg.think_mode = req.think_mode
    # thinking_enabled / vision_enabled: allow explicit null to clear back to「跟随」
    fields_set_early = getattr(req, "model_fields_set", None) or set()
    if "thinking_enabled" in fields_set_early:
        cfg.thinking_enabled = None if req.thinking_enabled is None else bool(req.thinking_enabled)
    if "vision_enabled" in fields_set_early:
        cfg.vision_enabled = None if req.vision_enabled is None else bool(req.vision_enabled)
    if req.model_name is not None:
        cfg.model_name = str(req.model_name or "").strip()
    if req.max_turns is not None:
        cfg.max_turns = req.max_turns
    if req.timeout_seconds is not None:
        cfg.timeout_seconds = req.timeout_seconds
    if req.skills is not None:
        cfg.skills = req.skills
    if req.work_schedule_enabled is not None:
        cfg.work_schedule_enabled = req.work_schedule_enabled
    if req.work_start_hour is not None:
        cfg.work_start_hour = req.work_start_hour
    if req.work_end_hour is not None:
        cfg.work_end_hour = req.work_end_hour
    if req.approval_timeout_by_type is not None:
        cfg.approval_timeout_by_type = req.approval_timeout_by_type
    if req.daily_budget_usd is not None:
        cfg.daily_budget_usd = req.daily_budget_usd
    if req.per_run_budget_usd is not None:
        cfg.per_run_budget_usd = float(req.per_run_budget_usd or 0.0)
    if req.budget_exceed_policy is not None:
        pol = str(req.budget_exceed_policy or "skip_patrol").strip().lower() or "skip_patrol"
        if pol not in ("skip_patrol", "pause_role", "notify_only"):
            raise HTTPException(
                status_code=400,
                detail="budget_exceed_policy must be skip_patrol|pause_role|notify_only",
            )
        cfg.budget_exceed_policy = pol
    if req.reports_to is not None:
        from evoflow.proactive.org import would_create_cycle

        mgr = str(req.reports_to or "").strip()
        if mgr and mgr == agent_code:
            raise HTTPException(status_code=400, detail="reports_to cannot be yourself")
        if mgr:
            target = await asyncio.to_thread(ProactiveRepository.get_role, mgr)
            if not target:
                raise HTTPException(status_code=400, detail=f"reports_to role '{mgr}' not found")
            roster = await asyncio.to_thread(ProactiveRepository.list_roles)
            # Apply candidate on a copy of this role for cycle detection
            cfg.reports_to = mgr
            role.config = cfg
            if would_create_cycle(agent_code, mgr, roster):
                raise HTTPException(
                    status_code=400,
                    detail=f"reports_to '{mgr}' would create a reporting cycle",
                )
        else:
            cfg.reports_to = ""
    # Backward compat: old dnd_* fields map to work_schedule_*
    if req.dnd_enabled is not None:
        cfg.work_schedule_enabled = req.dnd_enabled
    if req.dnd_start_hour is not None:
        # dnd_start_hour=20 → work_end_hour=20 (inverted semantics)
        cfg.work_end_hour = req.dnd_start_hour
    if req.dnd_end_hour is not None:
        # dnd_end_hour=9 → work_start_hour=9 (inverted semantics)
        cfg.work_start_hour = req.dnd_end_hour

    # Memory gate + remaining prompt injection toggles
    if req.memory_enabled is not None:
        cfg.memory_enabled = bool(req.memory_enabled)
    elif req.inject_memory is not None or req.inject_assets is not None:
        # Legacy clients: either false turns the unified gate off.
        legacy_off = req.inject_memory is False or req.inject_assets is False
        legacy_on = req.inject_memory is True or req.inject_assets is True
        if legacy_off:
            cfg.memory_enabled = False
        elif legacy_on:
            cfg.memory_enabled = True
    # Allow explicit null to clear opt-in toggles back to "follow default".
    fields_set = getattr(req, "model_fields_set", None) or set()
    if "inject_user_profile" in fields_set:
        cfg.inject_user_profile = None if req.inject_user_profile is None else bool(req.inject_user_profile)
    if "inject_skills" in fields_set:
        cfg.inject_skills = None if req.inject_skills is None else bool(req.inject_skills)
    if "inject_kb" in fields_set:
        cfg.inject_kb = None if req.inject_kb is None else bool(req.inject_kb)
    if "inject_soul" in fields_set:
        cfg.inject_soul = None if req.inject_soul is None else bool(req.inject_soul)

    role.config = cfg
    if schedule_changed:
        from evoflow.proactive.schedule import compute_next_duty_iso

        role.next_heartbeat_at = compute_next_duty_iso(role)
    await asyncio.to_thread(ProactiveRepository.save_role, role)

    # Mirror vaults / kb_injection onto the agent row so live chat middleware
    # sees them immediately (without waiting for startup backfill / restart).
    try:
        from evoflow.admin.employees import (
            _persist_agent_kb_injection,
            _persist_agent_kb_vault_ids,
        )

        if req.knowledge_vault_ids is not None:
            _persist_agent_kb_vault_ids(agent_code, list(cfg.knowledge_vault_ids or []))
        if req.kb_injection is not None:
            _persist_agent_kb_injection(agent_code, dict(cfg.kb_injection or {}))
    except Exception:
        logger.exception(
            "proactive update_role: failed to mirror kb bindings agent=%s",
            agent_code,
        )
    try:
        from evoflow.admin.agents import refresh_agent_runtime_after_capability_change

        refresh_agent_runtime_after_capability_change(agent_code)
    except Exception:
        logger.exception(
            "proactive update_role: runtime refresh failed agent=%s",
            agent_code,
        )

    return _role_to_dict(role)


@router.delete("/roles/{agent_code}")
async def delete_role(request: Request, agent_code: str) -> dict[str, Any]:
    """Hard-delete an employee contract (duty role), not the underlying Agent."""
    _require_role_agent(request, agent_code)
    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    try:
        from evoflow.agents.xiaomi.identity import XIAOMI_PROTECTED_DETAIL_ZH, is_xiaomi_agent

        if is_xiaomi_agent(agent_code):
            raise HTTPException(status_code=400, detail=XIAOMI_PROTECTED_DETAIL_ZH)
    except HTTPException:
        raise
    except Exception:
        logger.debug("xiaomi protect check skipped", exc_info=True)
    runner = _get_proactive_runner()
    # Idle roles skip LangGraph cancel; never drain the wake queue into a new
    # dispatch right before the row is deleted.
    await runner.cancel_role(agent_code, drain_queue=False)
    try:
        from evoflow.proactive.feishu_binding import remove_role_account_from_channel

        remove_role_account_from_channel(agent_code)
    except Exception:
        logger.debug("proactive.role.delete feishu account cleanup skipped", exc_info=True)
    try:
        await asyncio.to_thread(ProactiveRepository.delete_role, agent_code)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        logger.exception("proactive.role.delete failed agent_code=%s", agent_code)
        raise HTTPException(
            status_code=500,
            detail=f"删除岗位失败：{e}",
        ) from e
    logger.info("proactive.role.deleted agent_code=%s name=%s", agent_code, role.role_name)
    return {"ok": True, "agent_code": agent_code, "deleted": True}


@router.post("/roles/{agent_code}/feishu/registration/{session_id}/apply")
async def apply_role_feishu_registration(request: Request, agent_code: str, session_id: str) -> dict[str, Any]:
    """Apply a completed Feishu QR registration to this employee (PersonalAgent bot).

    Reuses ``/api/channels/feishu/registration/begin|poll``; credentials are stored
    on the role and synced to ``channels.feishu.accounts[<agent_code>]``.
    """
    _require_role_agent(request, agent_code)
    from evoflow.proactive.feishu_binding import apply_registration_to_role
    from evoflow.runtime.ports import get_feishu_registration_client

    client = get_feishu_registration_client()
    if client is None:
        raise HTTPException(status_code=503, detail="Feishu registration client not available")
    session = client.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Registration session not found")
    if session.status != "completed":
        msg = {
            "expired": "Registration session expired. Please start a new registration.",
            "failed": f"Registration failed: {session.error or 'unknown error'}",
        }.get(session.status, f"Registration is not complete (status={session.status})")
        raise HTTPException(status_code=400, detail=msg)
    if not session.app_id or not session.app_secret:
        raise HTTPException(status_code=500, detail="Registration completed but credentials are missing")

    try:
        return await apply_registration_to_role(
            agent_code,
            app_id=session.app_id,
            app_secret=session.app_secret,
            open_id=str(session.open_id or ""),
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.delete("/roles/{agent_code}/feishu/binding")
async def unbind_role_feishu(request: Request, agent_code: str) -> dict[str, Any]:
    """Remove this employee's Feishu PersonalAgent binding."""
    _require_role_agent(request, agent_code)
    from evoflow.proactive.feishu_binding import unbind_role_feishu as _unbind

    try:
        return await _unbind(agent_code)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.get("/roles/{agent_code}/feishu/binding")
async def get_role_feishu_binding(request: Request, agent_code: str) -> dict[str, Any]:
    """Return UI-safe Feishu binding status for an employee."""
    _require_role_agent(request, agent_code)
    from evoflow.proactive.feishu_binding import feishu_binding_public

    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    return {"agent_code": agent_code, "binding": feishu_binding_public(role.config)}


# ── Per-employee WeCom (Enterprise WeChat) binding endpoints ────────────
# Mirror the Feishu endpoints above so the panel needs only parameterise
# ``channel`` instead of duplicating glue per platform. See
# :mod:`evoflow.proactive.wecom_binding` for the storage / channel-sync
# semantics (including the 1-bot-per-employee invariant).


@router.post("/roles/{agent_code}/wecom/registration/{session_id}/apply")
async def apply_role_wecom_registration(request: Request, agent_code: str, session_id: str) -> dict[str, Any]:
    """Apply a completed WeCom QR registration to this employee AI bot."""
    _require_role_agent(request, agent_code)
    from evoflow.proactive.wecom_binding import apply_registration_to_role
    from evoflow.runtime.ports import get_wecom_registration_client

    client = get_wecom_registration_client()
    if client is None:
        raise HTTPException(status_code=503, detail="WeCom registration client not available")
    session = client.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Registration session not found")
    if session.status != "completed":
        msg = {
            "expired": "Registration session expired. Please start a new registration.",
            "failed": f"Registration failed: {session.error or 'unknown error'}",
        }.get(session.status, f"Registration is not complete (status={session.status})")
        raise HTTPException(status_code=400, detail=msg)
    if not session.bot_id or not session.secret:
        raise HTTPException(status_code=500, detail="Registration completed but credentials are missing")

    try:
        return await apply_registration_to_role(
            agent_code,
            bot_id=session.bot_id,
            secret=session.secret,
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.delete("/roles/{agent_code}/wecom/binding")
async def unbind_role_wecom(request: Request, agent_code: str) -> dict[str, Any]:
    """Remove this employee's WeCom AI bot binding."""
    _require_role_agent(request, agent_code)
    from evoflow.proactive.wecom_binding import unbind_role_wecom as _unbind

    try:
        return await _unbind(agent_code)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.get("/roles/{agent_code}/wecom/binding")
async def get_role_wecom_binding(request: Request, agent_code: str) -> dict[str, Any]:
    """Return UI-safe WeCom binding status for an employee."""
    _require_role_agent(request, agent_code)
    from evoflow.proactive.wecom_binding import wecom_binding_public

    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    return {"agent_code": agent_code, "binding": wecom_binding_public(role.config)}


# ── Per-employee Weixin (personal WeChat, iLink) binding endpoints ──────
# weixin slots are keyed by the iLink account_id (NOT agent_code) because many
# bindings may share the empty agent_code = 主智能体; the employee code lives on
# the binding row. See :mod:`evoflow.proactive.weixin_binding`.


@router.post("/roles/{agent_code}/weixin/registration/{session_id}/apply")
async def apply_role_weixin_registration(request: Request, agent_code: str, session_id: str) -> dict[str, Any]:
    """Apply a completed WeChat (iLink) QR registration to this employee AI bot."""
    _require_role_agent(request, agent_code)
    from evoflow.proactive.weixin_binding import apply_registration_to_role
    from evoflow.runtime.ports import get_weixin_registration_client

    client = get_weixin_registration_client()
    if client is None:
        raise HTTPException(status_code=503, detail="Weixin registration client not available")
    session = client.get_session(session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="Registration session not found")
    if session.status != "completed":
        msg = {
            "expired": "Registration session expired. Please start a new registration.",
            "failed": f"Registration failed: {session.error or 'unknown error'}",
        }.get(session.status, f"Registration is not complete (status={session.status})")
        raise HTTPException(status_code=400, detail=msg)
    if not session.account_id or not session.token:
        raise HTTPException(status_code=500, detail="Registration completed but credentials are missing")

    try:
        return await apply_registration_to_role(
            agent_code,
            account_id=session.account_id,
            token=session.token,
            base_url=str(getattr(session, "confirmed_base_url", "") or ""),
        )
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e


@router.delete("/roles/{agent_code}/weixin/binding")
async def unbind_role_weixin(request: Request, agent_code: str) -> dict[str, Any]:
    """Remove this employee's WeChat bot binding."""
    _require_role_agent(request, agent_code)
    from evoflow.proactive.weixin_binding import unbind_role_weixin as _unbind

    try:
        return await _unbind(agent_code)
    except LookupError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


@router.get("/roles/{agent_code}/weixin/binding")
async def get_role_weixin_binding(request: Request, agent_code: str) -> dict[str, Any]:
    """Return UI-safe WeChat binding status for an employee."""
    _require_role_agent(request, agent_code)
    from evoflow.persistence.config_repositories import get_bot_binding
    from evoflow.proactive.weixin_binding import weixin_binding_public

    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    account_id = str(getattr(role.config, "weixin_account_id", "") or "").strip()
    binding = await asyncio.to_thread(get_bot_binding, "weixin", account_id) if account_id else None
    return {"agent_code": agent_code, "binding": weixin_binding_public(binding)}


@router.post("/roles/{agent_code}/heartbeat")
async def trigger_heartbeat(
    request: Request,
    agent_code: str,
    req: HeartbeatRequest | None = Body(None),
) -> dict[str, Any]:
    """Manually trigger a think cycle for a role.

    Optional JSON body: ``{ "focus": "本轮事项（可空）" }``.
    """
    _require_role_agent(request, agent_code)
    code = str(agent_code or "").strip()
    focus = str((req.focus if req else "") or "").strip()
    try:
        from evoflow.config.agents_config import load_agent_config, materialize_builtin_agent_if_missing

        try:
            load_agent_config(code)
        except FileNotFoundError:
            if not materialize_builtin_agent_if_missing(code):
                raise HTTPException(
                    status_code=400,
                    detail=(f"底层智能体「{code}」不存在。请先到「智能体」页创建同编码智能体，或删除该员工后雇佣其他智能体。"),
                ) from None
            load_agent_config(code)
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("proactive.heartbeat agent preflight failed code=%s: %s", code, e)
        raise HTTPException(
            status_code=400,
            detail=(f"底层智能体「{code}」配置不可用（{e}）。请到「智能体」页确认该编码存在、配置完整后重试。"),
        ) from e

    runner = _get_proactive_runner()
    try:
        result = await runner.trigger_heartbeat(code, focus=focus)
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        msg = str(e)
        if "Agent config not found" in msg or "FileNotFoundError" in msg:
            raise HTTPException(
                status_code=400,
                detail=(f"底层智能体「{code}」配置不可用：{msg}。请到「智能体」页确认该编码存在后重试。"),
            ) from e
        if "Recursion limit" in msg or "GraphRecursionError" in msg:
            raise HTTPException(
                status_code=400,
                detail=("本轮巡检工具步数已达上限，未能写完工作汇报。请缩短巡检范围，或在员工设置中提高 max_turns / timeout 后重试。"),
            ) from e
        raise
    # 【self-evolution-bot · 2026-11-17 · 第28轮】已排队 ≠ 失败。
    #   runner 忙时会返回 ok=True / busy=True / queued_behind_busy=True（本次叫醒已入队，
    #   当前轮结束后自动续跑同一任务），目标与会话键都记住了。原来这里只要 busy 就一律 409，
    #   于是「叫醒已被接受」被报成「请稍候或查看进度」——调用方（CLI / 看门狗 / 我自己）
    #   只能翻代码才知道没丢，实测为这一句多绕三四个回合。
    #   现在：真入了队的按成功返回（带 queue_depth），只有没入队的 busy 才 409。
    if result.get("busy") and not result.get("queued_behind_busy"):
        raise HTTPException(
            status_code=409,
            detail=result.get("error") or "该员工正在执行任务，请稍候或打开工作轨迹查看进度",
        )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "Unknown error"))
    return result


@router.post("/debug/push-test-approval")
async def debug_push_test_approval(
    request: Request,
    agent_code: str = Query("project-debugger", description="Role to attribute the test card to"),
) -> dict[str, Any]:
    """Dev helper: create a pending approval and push the Feishu interactive card now.

    Use this to verify card buttons / deep link without waiting for a duty round.
    """
    _require_role_agent(request, agent_code)
    from evoflow.proactive.decision_gate import DecisionGate
    from evoflow.proactive.models import (
        Initiative,
        InitiativeActionType,
        InitiativeRiskLevel,
        InitiativeStatus,
    )

    code = str(agent_code or "").strip()
    role = await asyncio.to_thread(ProactiveRepository.get_role, code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{code}' not found")
    if role.status != "active":
        raise HTTPException(status_code=400, detail=f"Role '{code}' is not active")

    now = utc_now_iso_z()
    init = Initiative(
        id=await asyncio.to_thread(ProactiveRepository.new_initiative_id),
        role_agent_code=code,
        title="【验证】飞书审批卡片一键操作",
        description=("这是一条用于验证飞书审批卡片的测试事项。请在飞书里点「同意」或「拒绝」，或点「在面板查看」打开待审批页。验证完可随意拒绝，不会影响真实业务。"),
        action_type=InitiativeActionType.ANALYSIS,
        risk_level=InitiativeRiskLevel.MEDIUM,
        status=InitiativeStatus.PROPOSED,
        rationale="手动触发 debug/push-test-approval，用于验证卡片回调与深链。",
        expected_outcome="飞书卡片可一键同意/拒绝，并可选跳转面板高亮该条。",
        created_at=now,
        updated_at=now,
    )
    await asyncio.to_thread(ProactiveRepository.save_initiative, init)

    gate = DecisionGate()
    approval = await gate.request_approval(role, init)
    return {
        "ok": True,
        "initiative_id": init.id,
        "approval_id": approval.id,
        "role_agent_code": code,
        "feishu_message_id": approval.feishu_message_id,
        "status": "pending_approval",
        "hint": "请到飞书默认推送群查看审批卡片；面板 #/proactive?tab=approvals",
    }


@router.post("/approvals/{approval_id}/push-feishu")
async def push_feishu_for_approval(request: Request, approval_id: str) -> dict[str, Any]:
    """Re-push Feishu interactive card for an existing pending approval."""
    try:
        _ap = await asyncio.to_thread(ProactiveRepository.get_approval, approval_id)
        _code = str(getattr(_ap, "role_agent_code", None) or getattr(_ap, "agent_code", None) or "").strip() if _ap else ""
        if _code:
            _require_role_agent(request, _code)
        else:
            require_org_admin(request)
    except HTTPException:
        raise
    except Exception:
        require_org_admin(request)
    from evoflow.proactive.decision_gate import DecisionGate
    from evoflow.proactive.work_items import load_work_item_task, task_to_bridge_initiative

    aid = str(approval_id or "").strip()
    approval = await asyncio.to_thread(ProactiveRepository.get_approval, aid)
    if not approval:
        raise HTTPException(status_code=404, detail=f"Approval '{approval_id}' not found")
    if str(getattr(approval.status, "value", approval.status) or "").lower() != "pending":
        raise HTTPException(status_code=400, detail="Only pending approvals can be re-pushed")

    role = await asyncio.to_thread(ProactiveRepository.get_role, approval.role_agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{approval.role_agent_code}' not found")

    initiative = None
    if approval.initiative_id:
        initiative = await asyncio.to_thread(ProactiveRepository.get_initiative, approval.initiative_id)
    if initiative is None and approval.task_id:
        task = load_work_item_task(approval.task_id)
        if task:
            initiative = task_to_bridge_initiative(task)
    if initiative is None:
        raise HTTPException(status_code=404, detail="No initiative/task bridge for this approval")

    gate = DecisionGate()
    await gate._push_feishu(role, initiative, approval, triggered_by="manual_repush")
    refreshed = await asyncio.to_thread(ProactiveRepository.get_approval, aid) or approval
    push_log: list[dict] = []
    try:
        from evoflow.persistence.channel_push_repositories import list_by_approval

        push_log = await asyncio.to_thread(list_by_approval, aid, limit=20)
    except Exception:
        push_log = []
    return {
        "ok": True,
        "approval_id": aid,
        "feishu_message_id": refreshed.feishu_message_id,
        "push_log": push_log,
        "hint": "若仍为空，看 Gateway 日志里 Feishu interactive create / 230002；或查 push_log",
    }


@router.post("/roles/check-overlap")
async def check_role_overlap(req: OverlapCheckRequest) -> dict[str, Any]:
    """O5.3: detect duty/domain overlap with existing employees."""
    from evoflow.proactive.overlap import find_overlaps

    roles = await asyncio.to_thread(ProactiveRepository.list_roles)
    overlaps = find_overlaps(
        {
            "agent_code": req.agent_code,
            "responsibilities": req.responsibilities,
            "system_prompt": req.system_prompt,
            "role_name": req.role_name,
        },
        roles,
        exclude_agent_code=req.exclude_agent_code or req.agent_code,
        min_overlap=0.5,
    )
    return {
        "ok": True,
        "has_overlap": bool(overlaps),
        "overlaps": overlaps,
        "warning": overlaps[0]["message"] if overlaps else "",
    }


@router.get("/roles/{agent_code}/performance")
async def get_role_performance(
    request: Request,
    agent_code: str,
    days: int = Query(7, ge=1, le=90),
    run_probes: bool = Query(
        False,
        description="True=立即跑内置 KPI 探针（eslint_count/build_ok/file_exists）",
    ),
) -> dict[str, Any]:
    """O6.2: duty performance snapshot + KPI probes (builtin allowlist)."""
    _require_role_agent(request, agent_code)
    from evoflow.proactive.kpi_checker import build_performance_report

    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    report = build_performance_report(role, days=days, run_probes=run_probes)
    return {"ok": True, **report.to_dict()}


@router.get("/collab-chat-calls")
async def list_collab_chat_calls(
    request: Request,
    initiator_agent: str = Query(""),
    target_agent: str = Query(""),
    status: str = Query(""),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    """Audit list: who called whom, status, whether delivered/processed."""
    _ = request
    from evoflow.persistence import collab_chat_call_repositories as repo

    rows = await asyncio.to_thread(
        repo.list_calls,
        initiator_agent=initiator_agent,
        target_agent=target_agent,
        status=status,
        limit=limit,
    )
    return {"ok": True, "calls": rows, "count": len(rows)}


@router.get("/collab-chat-calls/{call_id}")
async def get_collab_chat_call(request: Request, call_id: str) -> dict[str, Any]:
    """Single call + append-only event trail."""
    _ = request
    from evoflow.collab.chat_callback import get_call_with_trail

    doc = await asyncio.to_thread(get_call_with_trail, call_id)
    if not doc:
        raise HTTPException(status_code=404, detail="collab chat call not found")
    return {"ok": True, **doc}


@router.post("/collab-chat-calls/{call_id}/processed")
async def mark_collab_chat_call_processed(request: Request, call_id: str) -> dict[str, Any]:
    """Mark that the initiator actually handled the receipt."""
    _ = request
    from evoflow.collab.chat_callback import mark_call_processed

    body = {}
    try:
        body = await request.json()
    except Exception:
        body = {}
    who = str((body or {}).get("processed_by") or (body or {}).get("processedBy") or "").strip()
    doc = await asyncio.to_thread(mark_call_processed, call_id, processed_by=who)
    if not doc:
        raise HTTPException(status_code=404, detail="collab chat call not found")
    return {"ok": True, **doc}


@router.get("/roles/{agent_code}/growth")
async def get_role_growth(
    request: Request,
    agent_code: str,
    limit: int = Query(30, ge=1, le=100),
) -> dict[str, Any]:
    """Person Kernel: identity + lessons + person_memory + proposals + craft."""
    _require_role_agent(request, agent_code)
    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    from evoflow.person_kernel import get_growth_snapshot

    snap = get_growth_snapshot(role.agent_code, changelog_limit=limit)
    return {"ok": True, "role_name": role.role_name, **snap}


@router.post("/roles/{agent_code}/proposals/{proposal_id}/approve")
async def approve_role_proposal(request: Request, agent_code: str, proposal_id: str) -> dict[str, Any]:
    _require_role_agent(request, agent_code)
    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    from evoflow.persistence.person_metabolism_repositories import get_evolution_proposal
    from evoflow.person_kernel import approve_evolution_proposal

    prop = await asyncio.to_thread(get_evolution_proposal, proposal_id)
    if not prop or str(prop.get("agent_code") or "").lower() != role.agent_code.lower():
        raise HTTPException(status_code=404, detail="proposal not found for role")
    result = approve_evolution_proposal(proposal_id, resolved_by="user")
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "approve failed")
    return result


@router.post("/roles/{agent_code}/proposals/{proposal_id}/reject")
async def reject_role_proposal(request: Request, agent_code: str, proposal_id: str) -> dict[str, Any]:
    _require_role_agent(request, agent_code)
    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    from evoflow.persistence.person_metabolism_repositories import get_evolution_proposal
    from evoflow.person_kernel import reject_evolution_proposal

    prop = await asyncio.to_thread(get_evolution_proposal, proposal_id)
    if not prop or str(prop.get("agent_code") or "").lower() != role.agent_code.lower():
        raise HTTPException(status_code=404, detail="proposal not found for role")
    result = reject_evolution_proposal(proposal_id, resolved_by="user")
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error") or "reject failed")
    return result


@router.post("/events")
async def emit_proactive_event(request: Request, req: EventEmitRequest) -> dict[str, Any]:
    """O3.1: emit an external event that may trigger a debounced duty round.

    Intended for git hooks / CI webhooks / internal automation.
    """
    code = str(getattr(req, "agent_code", None) or "").strip()
    if code:
        _require_role_agent(request, code)
    from evoflow.proactive.triggers import _DEBOUNCE_DELAYS, get_event_bus

    event_type = str(req.event_type or "").strip().lower()
    code = str(req.agent_code or "").strip()
    if not code:
        raise HTTPException(status_code=400, detail="agent_code is required")
    if event_type not in _DEBOUNCE_DELAYS:
        raise HTTPException(
            status_code=400,
            detail=f"event_type must be one of: {', '.join(sorted(_DEBOUNCE_DELAYS))}",
        )
    role = await asyncio.to_thread(ProactiveRepository.get_role, code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{code}' not found")
    if role.status != "active":
        raise HTTPException(status_code=400, detail=f"Role '{code}' is not active")

    bus = get_event_bus()
    await bus.emit(
        event_type,
        code,
        goal=str(req.goal or "").strip(),
        description=str(req.description or "").strip(),
    )
    return {
        "ok": True,
        "event_type": event_type,
        "agent_code": code,
        "debounce_seconds": _DEBOUNCE_DELAYS.get(event_type, 60),
        "pending_triggers": bus.pending_count,
    }


@router.post("/roles/{agent_code}/dispatch")
async def dispatch_task(request: Request, agent_code: str, req: DispatchTaskRequest) -> dict[str, Any]:
    """Dispatch a user-specified task to an employee.

    Unlike ``heartbeat`` (self-selected patrol), the caller pins the *goal* the
    employee must pursue this round. Triggered by main-chat ``@员工`` or the
    employee roster「派发任务」button.
    """
    _require_role_agent(request, agent_code)
    code = str(agent_code or "").strip()
    goal = str(req.goal or "").strip()
    if not goal:
        raise HTTPException(status_code=400, detail="goal is required")

    # Reuse the same agent-config preflight as heartbeat so a stale employee
    # (underlying agent removed) gives a friendly message instead of 500.
    # Bug M6: Do NOT swallow preflight exceptions — raise HTTP 400 immediately
    # so the caller gets a clear error instead of a cryptic failure mid-execution.
    try:
        from evoflow.config.agents_config import load_agent_config, materialize_builtin_agent_if_missing

        try:
            load_agent_config(code)
        except FileNotFoundError:
            if not materialize_builtin_agent_if_missing(code):
                raise HTTPException(
                    status_code=400,
                    detail=(f"底层智能体「{code}」不存在。请先到「智能体」页创建同编码智能体，或删除该员工后雇佣其他智能体。"),
                ) from None
            load_agent_config(code)
    except HTTPException:
        raise
    except Exception as e:
        logger.warning("proactive.dispatch agent preflight failed code=%s: %s", code, e)
        raise HTTPException(
            status_code=400,
            detail=(f"底层智能体「{code}」配置不可用（{e}）。请到「智能体」页确认该编码存在、配置完整后重试。"),
        ) from e

    runner = _get_proactive_runner()
    try:
        result = await runner.dispatch_task_fire_and_forget(
            code,
            goal,
            description=str(req.description or "").strip(),
            priority=str(req.priority or "normal").strip(),
            source=str(req.source or "manual").strip(),
            from_agent=str(req.from_agent or "").strip(),
            related_task_id=str(req.related_task_id or "").strip(),
            round_id=str(req.round_id or "").strip(),
            resume_round=bool(getattr(req, "resume_round", False)),
            fresh_round=bool(getattr(req, "fresh_round", False)),
            skip_done_guard=bool(getattr(req, "skip_done_guard", False)),
            interrupt=bool(getattr(req, "interrupt", False)),
            # 【self-evolution-bot · 2026-11-17 · 第28轮】把调用方钉的真人会话键透传下去。
            # 原来这里没传，第17轮在 engine/runner 接好的 pinned_session_key 永远收不到值，
            # 于是 wake 只能另起 duty/task 会话 —— 这就是"装完机回不到同一屏"的真正断点。
            pinned_session_key=str(getattr(req, "session_key", "") or "").strip(),
        )
    except FileNotFoundError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    except Exception as e:
        msg = str(e)
        if "Agent config not found" in msg or "FileNotFoundError" in msg:
            raise HTTPException(
                status_code=400,
                detail=(f"底层智能体「{code}」配置不可用：{msg}。请到「智能体」页确认该编码存在后重试。"),
            ) from e
        if "Recursion limit" in msg or "GraphRecursionError" in msg:
            raise HTTPException(
                status_code=400,
                detail=("本轮派发任务工具步数已达上限，未能写完工作汇报。请缩短任务范围，或在员工设置中提高 max_turns / timeout 后重试。"),
            ) from e
        raise
    # 【self-evolution-bot · 2026-11-17 · 第28轮】已排队 ≠ 失败。
    #   runner 忙时会返回 ok=True / busy=True / queued_behind_busy=True（本次叫醒已入队，
    #   当前轮结束后自动续跑同一任务），目标与会话键都记住了。原来这里只要 busy 就一律 409，
    #   于是「叫醒已被接受」被报成「请稍候或查看进度」——调用方（CLI / 看门狗 / 我自己）
    #   只能翻代码才知道没丢，实测为这一句多绕三四个回合。
    #   现在：真入了队的按成功返回（带 queue_depth），只有没入队的 busy 才 409。
    if result.get("busy") and not result.get("queued_behind_busy"):
        raise HTTPException(
            status_code=409,
            detail=result.get("error") or "该员工正在执行任务，请稍候或打开工作轨迹查看进度",
        )
    if not result.get("ok"):
        raise HTTPException(status_code=400, detail=result.get("error", "Unknown error"))
    return result


@router.get("/roles-busy")
async def roles_busy_batch(
    request: Request,
    codes: str = Query("", description="Comma-separated role agent codes (max 64)"),
) -> dict[str, Any]:
    """Busy state for many employees in one round-trip.

    The home dashboard used to fan out one ``/roles/{code}/busy`` request per
    employee every 15s tick (16 employees = 60+ requests/min). This returns the
    same shape per code in a single response; only busy roles pay the
    conversation-session lookup.
    """
    requested = [c.strip() for c in str(codes or "").split(",") if c.strip()][:64]
    if not requested:
        return {"busy": {}}
    runner = _get_proactive_runner()
    busy_roles = {str(r.get("agent_code") or ""): r for r in runner.busy_roles()}
    out: dict[str, Any] = {}
    for code in requested:
        role = await asyncio.to_thread(ProactiveRepository.get_role, code)
        if not role:
            out[code] = {
                "agent_code": code,
                "busy": False,
                "missing": True,
            }
            continue
        busy = runner.is_role_busy(code)
        started = str(busy_roles.get(code, {}).get("started_at") or "")
        current_round_id = ""
        current_session_key = None
        if busy:
            try:
                from evoflow.proactive.chat_session import list_employee_conversation_sessions

                convs = await asyncio.to_thread(list_employee_conversation_sessions, code, limit=20)
                running = [
                    c
                    for c in convs
                    if str(c.get("run_status") or "").strip().lower() in {"running", "pending"}
                ]

                def _rank(c: dict[str, Any]) -> tuple[int, str]:
                    kind = str(c.get("kind") or "").strip().lower()
                    order = {"task": 0, "duty": 1, "chat": 2, "legacy": 3}.get(kind, 4)
                    return (order, str(c.get("updated_at") or ""))

                pick = sorted(running, key=_rank)[0] if running else None
                if pick:
                    current_session_key = str(pick.get("session_key") or "").strip() or None
                    try:
                        from evoflow.persistence import session_repositories as sess_repo

                        # 【self-evolution-bot · 2026-11-18 · 第52轮 · 模型:deepseek-v4.1-flash-1017】
                        # 只取 context.proactive_round_id，改用专用单行函数
                        # （原 load_session_map() 为 1 个字段重建 547 行，冷 6976ms）。
                        current_round_id = (
                            await asyncio.to_thread(
                                sess_repo.get_proactive_round_id, current_session_key or ""
                            )
                            or ""
                        )
                    except Exception:
                        current_round_id = ""
            except Exception:
                current_round_id = ""
                current_session_key = None
        out[code] = {
            "agent_code": code,
            "role_name": role.role_name,
            "busy": busy,
            "started_at": started,
            "current_round_id": current_round_id or None,
            "current_session_key": current_session_key,
            "watch_path": f"/proactive/{code}?live=1",
        }
    return {"busy": out}


@router.get("/roles/{agent_code}/busy")
async def role_busy(request: Request, agent_code: str) -> dict[str, Any]:
    """Whether this employee currently has an in-flight patrol."""
    _require_role_agent(request, agent_code)
    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    runner = _get_proactive_runner()
    busy = runner.is_role_busy(agent_code)
    started = ""
    for row in runner.busy_roles():
        if row.get("agent_code") == agent_code:
            started = str(row.get("started_at") or "")
            break
    current_round_id = ""
    current_session_key = None
    # Only surface a "live" conversation when the runner actually holds the
    # busy slot. Sticky SQLite run_status without inflight work must not look
    # like the employee is still running (zombie sweeper clears these; this
    # keeps /busy honest in the meantime).
    if busy:
        try:
            from evoflow.proactive.chat_session import list_employee_conversation_sessions

            convs = await asyncio.to_thread(list_employee_conversation_sessions, agent_code, limit=20)
            running = [c for c in convs if str(c.get("run_status") or "").strip().lower() in {"running", "pending"}]

            # Prefer task/duty over legacy when reporting the live conversation.
            def _rank(c: dict[str, Any]) -> tuple[int, str]:
                kind = str(c.get("kind") or "").strip().lower()
                order = {"task": 0, "duty": 1, "chat": 2, "legacy": 3}.get(kind, 4)
                return (order, str(c.get("updated_at") or ""))

            pick = sorted(running, key=_rank)[0] if running else None
            # Do NOT fall back to an idle legacy session — that made busy look stuck
            # on old chat: round ids after interrupt.
            if pick:
                current_session_key = str(pick.get("session_key") or "").strip() or None
                try:
                    from evoflow.persistence import session_repositories as sess_repo

                    # 【self-evolution-bot · 2026-11-18 · 第52轮 · 模型:deepseek-v4.1-flash-1017】
                    # 同上：只要一个 proactive_round_id，别重建 547 行会话表。
                    current_round_id = (
                        await asyncio.to_thread(
                            sess_repo.get_proactive_round_id, current_session_key or ""
                        )
                        or ""
                    )
                except Exception:
                    current_round_id = ""
        except Exception:
            current_round_id = ""
            current_session_key = None
    return {
        "agent_code": agent_code,
        "role_name": role.role_name,
        "busy": busy,
        "started_at": started,
        "current_round_id": current_round_id or None,
        "current_session_key": current_session_key,
        "watch_path": f"/proactive/{agent_code}?live=1",
    }


# ═══════════════════════════════════════════════════════════════════════
#  Initiative endpoints
# ═══════════════════════════════════════════════════════════════════════


def _list_initiatives_payload(
    role_agent_code: str | None,
    status: str | None,
    limit: int,
    offset: int,
) -> dict[str, Any]:
    inits = ProactiveRepository.list_initiatives(
        role_agent_code=role_agent_code,
        status=status,
        limit=limit,
        offset=offset,
    )
    return {
        "initiatives": [_initiative_to_dict(i) for i in inits],
        "count": len(inits),
    }


@router.get("/initiatives")
async def list_initiatives(
    role_agent_code: str | None = Query(None),
    status: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    return await asyncio.to_thread(
        _list_initiatives_payload,
        role_agent_code,
        status,
        limit,
        offset,
    )


@router.get("/roles/{agent_code}/work-board")
async def get_role_work_board(
    request: Request,
    agent_code: str,
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, Any]:
    """Employee page aggregate: duty-run trail index + 岗位工作项 Tasks.

    「巡检记录」SSOT is ``evoflow_duty_runs`` (every heartbeat / dispatch fire).
    Tasks remain the actionable work items nested under rounds. Initiative
    journals are not returned for the Panel work log.
    """
    _require_role_agent(request, agent_code)
    code = str(agent_code or "").strip()
    role = await asyncio.to_thread(ProactiveRepository.get_role, code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{code}' not found")

    tasks: list[dict[str, Any]] = []
    try:
        from evoflow.admin import tasks as admin_tasks

        listed = admin_tasks.list_tasks(role=role.role_name, include_subtasks=True)
        tasks = list(listed.get("tasks") or [])
    except Exception:
        # Fall back to raw storage scan (list_tasks validates role name strictly)
        try:
            from evoflow.collab.storage import get_project_storage

            rn = str(role.role_name or "").strip().lower()
            storage = get_project_storage()
            for p in storage.list_projects():
                proj = storage.load_project(p["id"])
                if not proj:
                    continue
                for t in proj.get("tasks") or []:
                    if str(t.get("assigned_role") or "").strip().lower() != rn:
                        continue
                    tid = str(t.get("id") or "")
                    tasks.append(
                        {
                            "task_id": tid,
                            "id": tid,
                            "name": t.get("name"),
                            "description": t.get("description"),
                            "status": t.get("status"),
                            "assigned_to": t.get("assigned_to"),
                            "assigned_role": t.get("assigned_role"),
                            "source": t.get("source"),
                            "source_ref": t.get("source_ref"),
                            "raised_by": t.get("raised_by"),
                            "parent_task_id": t.get("parent_task_id"),
                            "risk_level": t.get("risk_level"),
                            "action_type": t.get("action_type"),
                            "round_id": t.get("round_id"),
                            "progress": t.get("progress"),
                            "created_at": t.get("created_at"),
                            "updated_at": t.get("updated_at"),
                            "result": t.get("result"),
                        }
                    )
                    for st in t.get("subtasks") or []:
                        if str(st.get("assigned_role") or "").strip().lower() != rn:
                            continue
                        tasks.append(
                            {
                                "task_id": tid,
                                "subtask_id": st.get("id"),
                                "id": st.get("id"),
                                "name": st.get("name"),
                                "description": st.get("description"),
                                "status": st.get("status"),
                                "assigned_to": st.get("assigned_to"),
                                "assigned_role": st.get("assigned_role"),
                                "source": st.get("source"),
                                "source_ref": st.get("source_ref"),
                                "is_subtask": True,
                                "progress": st.get("progress"),
                                "created_at": st.get("created_at"),
                                "updated_at": st.get("updated_at"),
                            }
                        )
        except Exception:
            tasks = []

    # Duty-run index (trigger → trail). Fall back to chat synth for pre-index history.
    try:
        from evoflow.proactive.duty_runs import list_duty_rounds_for_board

        rounds = await asyncio.to_thread(list_duty_rounds_for_board, code, limit=min(limit, 80))
    except Exception:
        rounds = []
    if not rounds:
        # 同步扫 chat 表：必须离事件循环，否则整条 Gateway 跟着堵
        rounds = await asyncio.to_thread(
            _synthesize_round_journals_from_chat, code, limit=min(limit, 40)
        )

    def _pending_and_enrich_tasks() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        pending = [
            _approval_to_dict(a, enrich=True)
            for a in ProactiveRepository.list_pending_approvals()
            if a.role_agent_code == code
        ]
        # ``_enrich_work_board_task`` may ``get_role`` — keep off the event loop
        enriched_tasks = tasks
        try:
            enriched_tasks = [_enrich_work_board_task(t) for t in tasks]
        except Exception:
            logger.debug("work-board task enrich failed", exc_info=True)
        return pending, enriched_tasks

    pending_approvals, tasks = await asyncio.to_thread(_pending_and_enrich_tasks)

    return {
        "agent_code": code,
        "role_name": role.role_name,
        "rounds": rounds,
        "tasks": tasks,
        # Panel merges rounds + tasks into worklog; keep initiatives empty.
        "legacy_initiatives": [],
        "initiatives": [],
        "pending_approvals": pending_approvals,
        "counts": {
            "rounds": len(rounds),
            "tasks": len(tasks),
            "legacy": 0,
            "pending_approvals": len(pending_approvals),
        },
    }


@router.post("/migrate-work-items")
async def migrate_work_items(
    request: Request,
    dry_run: bool = Query(False),
    role_agent_code: str | None = Query(None),
) -> dict[str, Any]:
    """Migrate actionable initiatives → Tasks (idempotent)."""
    require_org_admin(request)
    from evoflow.proactive.migrate_initiatives import migrate_actionable_initiatives_to_tasks

    return migrate_actionable_initiatives_to_tasks(
        dry_run=dry_run,
        role_agent_code=role_agent_code,
    )


@router.get("/initiatives/{initiative_id}")
async def get_initiative(initiative_id: str) -> dict[str, Any]:
    init = await asyncio.to_thread(ProactiveRepository.get_initiative, initiative_id)
    if not init:
        raise HTTPException(status_code=404, detail=f"Initiative '{initiative_id}' not found")
    result = _initiative_to_dict(init)
    # Include approval if exists
    approval = await asyncio.to_thread(ProactiveRepository.get_approval_by_initiative, initiative_id)
    if approval:
        result["approval"] = _approval_to_dict(approval)
    return result


# ═══════════════════════════════════════════════════════════════════════
#  Approval endpoints
# ═══════════════════════════════════════════════════════════════════════


def _list_approvals_payload(status: str | None, limit: int) -> dict[str, Any]:
    """List + enrich off the event loop.

    ``_approval_to_dict(..., enrich=True)`` does sync SQLite (role/initiative/task/
    push_log). Running that on the asyncio thread used to stall concurrent
    ``/roles`` / ``/collab-chat-calls`` / ``/initiatives`` for the same ~7–18s
    window (desktop hang signature 2026-12-10/11).
    """
    approvals = ProactiveRepository.list_approvals(status=status, limit=limit)
    items = [_approval_to_dict(a, enrich=True) for a in approvals]
    return {"approvals": items, "count": len(items)}


@router.get("/approvals")
async def list_approvals(
    status: str | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
) -> dict[str, Any]:
    return await asyncio.to_thread(_list_approvals_payload, status, limit)


# ── Safe background execution helpers ──────────────────────────────


def _log_create_task_result(fut: asyncio.Future) -> None:
    """Done callback for background asyncio tasks — log exceptions."""
    try:
        exc = fut.exception()
        if exc:
            logger.error("Background execution task failed: %s", exc, exc_info=exc)
    except asyncio.CancelledError:
        logger.warning("Background execution task was cancelled")
    except Exception as e:
        logger.error("Unexpected error in background task callback: %s", e)


async def _safe_execute_approved_work_item(tid: str, role_agent_code: str) -> str:
    """Execute an approved work-item with status tracking and error handling.

    Sets the task to ``executing``, runs the engine, and on failure marks
    the task as ``failed`` with the error reason.
    """
    from evoflow.proactive.engine import ProactiveEngine
    from evoflow.proactive.work_items import set_work_item_status

    try:
        set_work_item_status(tid, "executing", progress=5)
        engine = ProactiveEngine()
        result = await engine.execute_work_item(tid)
        logger.info(
            "Approved work item %s completed (role=%s): %s",
            tid,
            role_agent_code,
            result,
        )
        return result
    except asyncio.CancelledError:
        logger.warning("Execution of work item %s was cancelled", tid)
        set_work_item_status(tid, "failed", result="任务执行被取消")
        raise
    except Exception as exc:
        logger.error(
            "Execution of approved work item %s failed (role=%s): %s",
            tid,
            role_agent_code,
            exc,
            exc_info=exc,
        )
        set_work_item_status(
            tid,
            "failed",
            result=f"执行失败: {exc!s}"[:500],
        )
        return f"error: {exc}"


async def _safe_execute_approved_initiative(engine: Any, initiative: Any) -> str:
    """Execute an approved initiative with error handling.

    On failure, sets the initiative status to ``failed``.
    """
    from evoflow.proactive.models import InitiativeStatus
    from evoflow.proactive.repositories import ProactiveRepository

    try:
        result = await engine.execute_initiative(initiative)
        logger.info(
            "Approved initiative %s completed (role=%s)",
            initiative.id,
            initiative.role_agent_code,
        )
        return result
    except asyncio.CancelledError:
        logger.warning("Execution of initiative %s was cancelled", initiative.id)
        try:
            initiative.status = InitiativeStatus.FAILED
            await asyncio.to_thread(ProactiveRepository.save_initiative, initiative)
        except Exception:
            pass
        raise
    except Exception as exc:
        logger.error(
            "Execution of approved initiative %s failed (role=%s): %s",
            initiative.id,
            initiative.role_agent_code,
            exc,
            exc_info=exc,
        )
        try:
            initiative.status = InitiativeStatus.FAILED
            await asyncio.to_thread(ProactiveRepository.save_initiative, initiative)
        except Exception:
            pass
        return f"error: {exc}"


@router.post("/approval/{item_id}")
async def process_approval(
    request: Request,
    item_id: str,
    req: ApprovalDecisionRequest,
) -> dict[str, Any]:
    """Process a human decision on an initiative or work-item Task.

    ``item_id`` may be an initiative id or a collab task id (岗位工作项).
    """
    from evoflow.proactive.decision_gate import DecisionGate
    from evoflow.proactive.models import InitiativeStatus
    from evoflow.proactive.work_items import load_work_item_task

    _code = ""
    try:
        _ap = (
            await asyncio.to_thread(ProactiveRepository.get_approval, item_id)
            or await asyncio.to_thread(ProactiveRepository.get_approval_by_initiative, item_id)
            or await asyncio.to_thread(ProactiveRepository.get_approval_by_task, item_id)
        )
        if _ap:
            _code = str(getattr(_ap, "role_agent_code", None) or "").strip()
        if not _code:
            _init = await asyncio.to_thread(ProactiveRepository.get_initiative, item_id)
            if _init:
                _code = str(getattr(_init, "role_agent_code", None) or "").strip()
        if not _code:
            _task = load_work_item_task(item_id)
            if _task:
                _code = str(_task.get("assigned_to") or "").strip()
    except Exception:
        _code = ""
    if _code:
        _require_role_agent(request, _code)
    else:
        require_org_admin(request)

    if req.decision not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="decision must be approved|rejected")

    reject_reason = (req.rejection_reason or req.comment or "").strip()
    if req.decision == "rejected" and not reject_reason:
        # Feishu card reject often has no free-text field — allow a default.
        if str(req.decided_by or "").lower().startswith("feishu"):
            reject_reason = "飞书驳回（未填写原因）"
        else:
            raise HTTPException(
                status_code=400,
                detail="驳回须填写原因（rejection_reason），便于员工下一轮改进",
            )

    raw_id = str(item_id or "").strip()
    if raw_id.startswith("task:"):
        raw_id = raw_id[5:]

    init = await asyncio.to_thread(ProactiveRepository.get_initiative, raw_id)
    task = None if init else load_work_item_task(raw_id)

    if not init and not task:
        raise HTTPException(status_code=404, detail=f"Work item '{item_id}' not found")

    from evoflow.proactive.models import Approval, ApprovalStatus

    gate = DecisionGate()

    if task:
        tid = str(task.get("id") or raw_id).strip()
        approval = await asyncio.to_thread(ProactiveRepository.get_approval_by_task, tid)
        if not approval:
            role = await asyncio.to_thread(ProactiveRepository.get_role, str(task.get("assigned_to") or "").strip())
            if not role:
                roles_roster = await asyncio.to_thread(ProactiveRepository.list_roles)
                role = await asyncio.to_thread(
                    ProactiveRepository.get_role,
                    next(
                        (r.agent_code for r in roles_roster if str(r.role_name or "").strip().lower() == str(task.get("assigned_role") or "").strip().lower()),
                        "",
                    ),
                )
            if not role:
                raise HTTPException(status_code=404, detail="Role for work item not found")
            approval = await gate.request_approval_for_task(role, task)

        # Snapshot before decision: handoff parents are already done and only
        # need downstream dispatch (handled inside process_decision).
        pre_status = str(task.get("status") or "").strip().lower()
        is_handoff_gate = pre_status in {"completed", "reviewed", "awaiting_close"} or bool(task.get("handlers_pending_approval"))

        updated = await gate.process_decision(
            approval.id,
            decision=req.decision,
            decided_by=req.decided_by,
            comment=req.comment,
            rejection_reason=reject_reason if req.decision == "rejected" else "",
        )

        if updated and req.decision == "approved" and not is_handoff_gate:
            # Start-of-work approval: parent still needs to run.
            role_agent_code = str(approval.role_agent_code or "").strip()
            if not role_agent_code:
                # Fallback: derive from the task's assigned_to role.
                try:
                    role = await asyncio.to_thread(ProactiveRepository.get_role, str(task.get("assigned_to") or "").strip())
                    if role:
                        role_agent_code = role.agent_code
                except Exception:
                    pass

            if role_agent_code and _get_proactive_runner().is_role_busy(role_agent_code):
                logger.info(
                    "Role %s is busy on patrol; deferring approved work item %s to pending",
                    role_agent_code,
                    tid,
                )
                from evoflow.proactive.work_items import set_work_item_status

                set_work_item_status(tid, "pending", result="角色忙，暂缓执行")
            else:
                # 【self-evolution-bot · 2026-11-20 · 第98轮 · 模型:deepseek-v4.1-flash-1017】
                # 删掉函数内这行 `import asyncio`：它让 asyncio 在本函数内成为局部名，
                # 使前面第 2090/2091/2092/2097/2129/2141/2143/2145/2146/2176 共 10 处
                # `await asyncio.to_thread(...)` / `asyncio.create_task(...)` 抛
                # UnboundLocalError —— 即「审批通过 → 执行工作项」这条路进来就崩。
                # 模块顶部第 9 行已有 import asyncio。
                safe_task = asyncio.create_task(_safe_execute_approved_work_item(tid, role_agent_code or ""))
                safe_task.add_done_callback(_log_create_task_result)

        if req.decision != "approved":
            new_status = "cancelled" if not is_handoff_gate else pre_status or "completed"
        elif is_handoff_gate:
            # Parent stays completed; children were woken by dispatch.
            new_status = "dispatched"
        else:
            new_status = "executing"

        return {
            "ok": True,
            "task_id": tid,
            "initiative_id": None,
            "approval_id": approval.id,
            "decision": req.decision,
            "new_status": new_status,
            "handoff": is_handoff_gate,
        }

    # ── Legacy initiative path ──
    if init.status not in (InitiativeStatus.PENDING_APPROVAL, InitiativeStatus.PROPOSED):
        raise HTTPException(
            status_code=400,
            detail=f"Initiative is in status '{init.status.value}', not pending approval",
        )

    approval = await asyncio.to_thread(ProactiveRepository.get_approval_by_initiative, raw_id)
    if not approval:
        # Orphaned pending_approval (pre-fix) or early approve of PROPOSED:
        # create the Approval row silently so the decision can proceed.
        role = await asyncio.to_thread(ProactiveRepository.get_role, init.role_agent_code)
        if not role:
            raise HTTPException(status_code=404, detail="Role for initiative not found")
        if init.status == InitiativeStatus.PROPOSED:
            approval = await gate.request_approval(role, init)
        else:
            approval = Approval(
                id=await asyncio.to_thread(ProactiveRepository.new_approval_id),
                initiative_id=init.id,
                role_agent_code=init.role_agent_code,
                channel="desktop",
                status=ApprovalStatus.PENDING,
                created_at=utc_now_iso_z(),
                updated_at=utc_now_iso_z(),
            )
            await asyncio.to_thread(ProactiveRepository.save_approval, approval)
            init.approval_id = approval.id
            await asyncio.to_thread(ProactiveRepository.save_initiative, init)

    updated_init = await gate.process_decision(
        approval.id,
        decision=req.decision,
        decided_by=req.decided_by,
        comment=req.comment,
        rejection_reason=reject_reason if req.decision == "rejected" else "",
    )

    # If approved, trigger execution
    if updated_init and req.decision == "approved":
        role_agent_code = str(updated_init.role_agent_code or "").strip()
        if role_agent_code and _get_proactive_runner().is_role_busy(role_agent_code):
            logger.info(
                "Role %s is busy on patrol; deferring approved initiative %s to pending",
                role_agent_code,
                raw_id,
            )
            updated_init.status = InitiativeStatus.PENDING
            await asyncio.to_thread(ProactiveRepository.save_initiative, updated_init)
        else:
            from evoflow.proactive.engine import ProactiveEngine

            engine = ProactiveEngine()
            updated_init.status = InitiativeStatus.EXECUTING
            await asyncio.to_thread(ProactiveRepository.save_initiative, updated_init)
            # Execute in background (non-blocking)
            # 【self-evolution-bot · 2026-11-20 · 第98轮 · 模型:deepseek-v4.1-flash-1017】
            # 同上：删掉函数内 `import asyncio`，否则本函数前面第 2273 行
            # `await asyncio.to_thread(ProactiveRepository.save_initiative, ...)` 必崩。
            task = asyncio.create_task(_safe_execute_approved_initiative(engine, updated_init))
            task.add_done_callback(_log_create_task_result)

    return {
        "ok": True,
        "initiative_id": raw_id,
        "approval_id": approval.id,
        "decision": req.decision,
        "new_status": updated_init.status.value if updated_init else None,
    }


@router.get("/push-log")
async def list_channel_push_log(
    approval_id: str | None = Query(None),
    task_id: str | None = Query(None),
    channel: str | None = Query(None),
    direction: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    """Audit trail for Feishu/desktop proactive pushes and user callbacks."""
    from evoflow.persistence.channel_push_repositories import list_by_approval, list_recent

    aid = str(approval_id or "").strip()
    if aid:
        items = await asyncio.to_thread(list_by_approval, aid, limit=limit)
    else:
        items = await asyncio.to_thread(
            list_recent,
            limit=limit,
            channel=channel,
            task_id=str(task_id or "").strip(),
            direction=str(direction or "").strip(),
        )
    return {"items": items, "count": len(items)}


@router.post("/approval/callback")
async def feishu_approval_callback(body: dict = Body(...)) -> dict[str, Any]:
    """Feishu interactive card callback endpoint (HTTP / legacy webhook).

    Preferred path is Feishu WS ``card.action.trigger`` → ``FeishuChannel._on_card_action``.
    Card button ``value`` uses ``action`` (approved|rejected); ``decision`` is also accepted.
    """
    # Formats:
    # - {"action": {"value": {"initiative_id": "...", "action": "approved"}}}
    # - {"value": {"initiative_id": "...", "decision": "approved"}}
    action = body.get("action") or body.get("event") or {}
    if not isinstance(action, dict):
        action = {}
    value = action.get("value") or body.get("value") or {}
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except Exception:
            value = {}
    if not isinstance(value, dict):
        value = {}

    initiative_id = str(value.get("initiative_id") or "").strip()
    decision = str(value.get("decision") or value.get("action") or "").strip()
    rejection_reason = str(value.get("rejection_reason") or value.get("comment") or body.get("rejection_reason") or "").strip()

    if not initiative_id or not decision:
        raise HTTPException(
            status_code=400,
            detail="Missing initiative_id or decision/action in callback",
        )
    if decision not in ("approved", "rejected"):
        raise HTTPException(status_code=400, detail="decision/action must be approved|rejected")

    return await process_approval(
        initiative_id,
        ApprovalDecisionRequest(
            decision=decision,
            decided_by="feishu",
            rejection_reason=rejection_reason,
        ),
    )


# ═══════════════════════════════════════════════════════════════════════
#  Memory endpoints
# ═══════════════════════════════════════════════════════════════════════


@router.get("/memory/{agent_code}")
async def get_memory(request: Request, agent_code: str) -> dict[str, Any]:
    _require_role_agent(request, agent_code)
    from evoflow.proactive.repositories import ProactiveMemoryRepository

    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")

    mem = await asyncio.to_thread(ProactiveMemoryRepository.get, agent_code)
    return {
        "role_agent_code": agent_code,
        "observations": mem.observations,
        "strategies": mem.strategies,
        "focus_areas": mem.focus_areas,
        "completed_initiatives": mem.completed_initiatives,
        "failed_initiatives": mem.failed_initiatives,
        "last_think_at": mem.last_think_at,
        "last_think_summary": mem.last_think_summary,
    }


@router.get("/sessions/{agent_code}/conversations")
async def list_role_conversations(
    request: Request,
    agent_code: str,
    kind: str | None = Query(
        None,
        description="Filter: duty|task|chat|legacy (comma-separated ok)",
    ),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    """List conversation sessions under an employee workspace."""
    _require_role_agent(request, agent_code)
    from evoflow.proactive.chat_session import list_employee_conversation_sessions

    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    kinds = [k.strip() for k in str(kind or "").split(",") if k.strip()] or None
    rows = await asyncio.to_thread(list_employee_conversation_sessions, agent_code, limit=limit, kinds=kinds)
    return {
        "agent_code": agent_code,
        "role_name": role.role_name,
        "conversations": rows,
        "count": len(rows),
    }


@router.get("/sessions/{agent_code}/messages")
async def get_role_messages(
    request: Request,
    agent_code: str,
    round_id: str | None = Query(None, description="Filter transcript to one duty round"),
    session_key: str | None = Query(
        None,
        description="Explicit conversation session_key (duty/task/chat); default legacy contact",
    ),
    include_hidden: bool = Query(
        False,
        description="Include hidden duty briefs / context user rows (debug)",
    ),
) -> dict[str, Any]:
    """Return the conversation transcript for a proactive role session.

    When ``session_key`` is omitted, uses legacy ``proactive:{code}`` (back-compat).
    Prefer passing the workspace conversation key from ``/conversations``.
    When ``round_id`` is set, only that duty round's messages are returned
    (aligned with work-log grouping).
    """
    _require_role_agent(request, agent_code)
    from evoflow.persistence.chat_message_repositories import list_messages_for_display_all
    from evoflow.proactive.chat_session import (
        parse_proactive_session_key,
        proactive_session_key,
        resolve_transcript_round_id,
    )

    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")

    sk = str(session_key or "").strip() or proactive_session_key(agent_code)
    parsed = parse_proactive_session_key(sk)
    if parsed.get("agent_code") and parsed["agent_code"] != str(agent_code).strip():
        raise HTTPException(status_code=400, detail="session_key does not belong to this agent")
    requested = str(round_id or "").strip() or None
    rid = resolve_transcript_round_id(sk, requested) if requested else None
    result = await asyncio.to_thread(
        list_messages_for_display_all,
        sk,
        max_rows=200,
        round_id=rid,
        include_hidden=bool(include_hidden),
    )
    cost_info: dict[str, Any] = {}
    try:
        from evoflow.proactive.repositories import ProactiveCostRepository

        if rid:
            cost_info = await asyncio.to_thread(ProactiveCostRepository.get_round_cost, agent_code, rid)
        else:
            today = await asyncio.to_thread(ProactiveCostRepository.get_daily_cost, agent_code)
            today_tokens = await asyncio.to_thread(ProactiveCostRepository.get_daily_tokens, agent_code)
            cost_info = {
                "role_agent_code": agent_code,
                "round_id": "",
                "cost_usd": round(float(today), 6),
                "total_tokens": int(today_tokens or 0),
                "scope": "today",
            }
    except Exception:
        logger.debug("proactive.messages: cost lookup failed", exc_info=True)
        cost_info = {}
    return {
        "role_agent_code": agent_code,
        "session_key": sk,
        "workspace_kind": parsed.get("kind"),
        "round_id": rid,
        "requested_round_id": requested,
        "messages": result.get("messages") or [],
        "has_more": result.get("has_more", False),
        "oldest_seq": result.get("oldest_seq"),
        "cost": cost_info,
    }


# ═══════════════════════════════════════════════════════════════════════
#  Status endpoint
# ═══════════════════════════════════════════════════════════════════════


@router.get("/status")
async def get_status() -> dict[str, Any]:
    runner = _get_proactive_runner()
    return runner.status()


@router.get("/roles/{agent_code}/cost")
async def get_role_cost(request: Request, agent_code: str, days: int = Query(7, ge=1, le=90)) -> dict[str, Any]:
    """Cost summary for a role over the last N days (O2.2)."""
    _require_role_agent(request, agent_code)
    from evoflow.proactive.repositories import ProactiveCostRepository

    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")

    summary = await asyncio.to_thread(ProactiveCostRepository.get_cost_summary, agent_code, days=days)
    today_cost = await asyncio.to_thread(ProactiveCostRepository.get_daily_cost, agent_code)
    today_tokens = await asyncio.to_thread(ProactiveCostRepository.get_daily_tokens, agent_code)
    return {
        "ok": True,
        "agent_code": agent_code,
        "role_name": role.role_name,
        "today_cost_usd": round(today_cost, 6),
        "today_tokens": today_tokens,
        "daily_budget_usd": role.config.daily_budget_usd,
        "budget_remaining_usd": round(
            max(0, role.config.daily_budget_usd - today_cost) if role.config.daily_budget_usd > 0 else -1,
            6,
        ),
        **summary,
    }


@router.get("/dashboard")
async def get_dashboard(request: Request) -> dict[str, Any]:
    """Proactive health dashboard - aggregated metrics for all roles (O4.1).

    Returns per-role: today cost, 7-day trend, approval stats, zombie count,
    and recent initiative outcome distribution.
    """
    from evoflow.proactive.repositories import (
        ProactiveCostRepository,
        ProactiveMemoryRepository,
        ProactiveRepository,
    )

    roles = _filter_roles_for_request(request, await asyncio.to_thread(ProactiveRepository.list_roles))
    role_summaries: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []

    for role in roles:
        code = role.agent_code
        today_cost = await asyncio.to_thread(ProactiveCostRepository.get_daily_cost, code)
        today_tokens = await asyncio.to_thread(ProactiveCostRepository.get_daily_tokens, code)
        cost_7d = await asyncio.to_thread(ProactiveCostRepository.get_cost_summary, code, days=7)

        # Initiative stats (last 50)
        inits = await asyncio.to_thread(ProactiveRepository.list_initiatives, role_agent_code=code, limit=50)
        status_counts: dict[str, int] = {}
        no_op_count = 0
        for init in inits:
            st = init.status.value
            status_counts[st] = status_counts.get(st, 0) + 1
            if init.status.value == "completed":
                outcome = init.outcome or ""
                if any(kw in outcome for kw in ("无事", "无变化", "无新", "一致", "无异常", "健康")):
                    no_op_count += 1

        completed = status_counts.get("completed", 0)
        no_op_pct = round(100 * no_op_count / completed, 1) if completed else 0.0

        # Stale executing (zombie) count
        stale = await asyncio.to_thread(ProactiveRepository.list_stale_executing, max_age_minutes=45, limit=200)
        zombie_count = sum(1 for s in stale if s.role_agent_code == code)

        # Approval stats
        all_approvals = await asyncio.to_thread(ProactiveRepository.list_approvals, limit=200)
        role_approvals = [a for a in all_approvals if a.role_agent_code == code]
        appr_total = len(role_approvals)
        appr_approved = sum(1 for a in role_approvals if a.status.value == "approved")
        appr_timeout = sum(1 for a in role_approvals if a.status.value == "timeout")
        appr_rejected = sum(1 for a in role_approvals if a.status.value == "rejected")
        timeout_rate = round(100 * appr_timeout / appr_total, 1) if appr_total else 0.0

        consecutive_noop = 0
        try:
            mem = await asyncio.to_thread(ProactiveMemoryRepository.get, code)
            consecutive_noop = int((mem.extra or {}).get("consecutive_noop_count", 0) or 0)
        except Exception:
            consecutive_noop = 0

        idle_suspected = consecutive_noop >= 3
        budget = float(role.config.daily_budget_usd or 0)
        budget_warn = budget > 0 and today_cost >= budget * 0.8

        if zombie_count > 0:
            alerts.append(
                {
                    "level": "error" if zombie_count > 5 else "warn",
                    "kind": "zombie",
                    "agent_code": code,
                    "message": f"{role.role_name} 有 {zombie_count} 条卡住执行（超过 45 分钟仍未结束）",
                }
            )
        if timeout_rate > 80 and appr_total >= 5:
            alerts.append(
                {
                    "level": "error",
                    "kind": "timeout_rate",
                    "agent_code": code,
                    "message": f"{role.role_name} 审批超时率 {timeout_rate}%",
                }
            )
        if idle_suspected:
            alerts.append(
                {
                    "level": "warn",
                    "kind": "idle",
                    "agent_code": code,
                    "message": f"{role.role_name} 连续 {consecutive_noop} 轮疑似空转",
                }
            )
        if budget_warn:
            alerts.append(
                {
                    "level": "warn",
                    "kind": "budget",
                    "agent_code": code,
                    "message": f"{role.role_name} 今日成本接近/超过预算",
                }
            )

        role_summaries.append(
            {
                "agent_code": code,
                "role_name": role.role_name,
                "status": role.status,
                "today_cost_usd": round(today_cost, 6),
                "today_tokens": today_tokens,
                "cost_7d_total_usd": cost_7d.get("total_cost_usd", 0),
                "cost_7d_total_tokens": cost_7d.get("total_tokens", 0),
                "cost_7d_days": cost_7d.get("days", []),
                "daily_budget_usd": role.config.daily_budget_usd,
                "initiative_status_counts": status_counts,
                "no_op_pct": no_op_pct,
                "zombie_executing_count": zombie_count,
                "consecutive_noop_count": consecutive_noop,
                "idle_suspected": idle_suspected,
                "budget_warn": budget_warn,
                "approval_stats": {
                    "total": appr_total,
                    "approved": appr_approved,
                    "rejected": appr_rejected,
                    "timeout": appr_timeout,
                    "approval_rate": round(100 * appr_approved / appr_total, 1) if appr_total else 0.0,
                    "timeout_rate": timeout_rate,
                },
            }
        )

    # Global aggregates
    total_today_cost = sum(r["today_cost_usd"] for r in role_summaries)
    total_zombies = sum(r["zombie_executing_count"] for r in role_summaries)

    return {
        "ok": True,
        "timestamp": utc_now_iso_z(),
        "roles": role_summaries,
        "alerts": alerts,
        "global": {
            "total_today_cost_usd": round(total_today_cost, 6),
            "total_zombie_executing": total_zombies,
            "active_roles": sum(1 for r in role_summaries if r["status"] == "active"),
            "paused_roles": sum(1 for r in role_summaries if r["status"] == "paused"),
            "alert_count": len(alerts),
        },
    }


@router.post("/enable")
async def enable_runner(request: Request) -> dict[str, Any]:
    """Enable the proactive engine globally (runtime, bypasses env var)."""
    require_org_admin(request)
    runner = _get_proactive_runner()
    if runner.is_running:
        return {"ok": True, "already_running": True, **runner.status()}
    runner.enable()
    return {"ok": True, "running": runner.is_running, **runner.status()}


@router.post("/disable")
async def disable_runner(request: Request) -> dict[str, Any]:
    """Disable global auto duty: stop the tick loop and cancel in-flight patrols.

    After this, due heartbeats must not fire until ``/enable``. Preference is
    persisted across Gateway restart.
    """
    require_org_admin(request)
    runner = _get_proactive_runner()
    if not runner.is_running and not runner.busy_roles():
        # Still persist off in case restart preference drifted
        try:
            runner._persist_engine_enabled(False)
        except Exception:
            pass
        return {"ok": True, "already_stopped": True, **runner.status()}
    await runner.stop()
    return {"ok": True, "running": runner.is_running, **runner.status()}


@router.put("/roles/{agent_code}/pause")
async def pause_role(request: Request, agent_code: str) -> dict[str, Any]:
    """Pause a specific role (stops heartbeat + cancels in-flight patrol)."""
    _require_role_agent(request, agent_code)
    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    runner = _get_proactive_runner()
    was_busy = runner.is_role_busy(agent_code)
    role.status = "paused"
    role.config.auto_patrol_suspended = True
    role.next_heartbeat_at = None
    await asyncio.to_thread(ProactiveRepository.save_role, role)

    async def _cancel_in_background() -> None:
        try:
            await runner.cancel_role(agent_code)
        except Exception:
            logger.exception(
                "proactive.role.pause cancel_role failed agent_code=%s",
                agent_code,
            )

    asyncio.create_task(_cancel_in_background())
    logger.info(
        "proactive.role.paused agent_code=%s was_busy=%s (cancel scheduled)",
        agent_code,
        was_busy,
    )
    return {
        "ok": True,
        "agent_code": agent_code,
        "status": "paused",
        "was_busy": was_busy,
    }


@router.post("/roles/{agent_code}/stop")
async def stop_role_work(request: Request, agent_code: str) -> dict[str, Any]:
    """Stop in-flight work and suspend auto patrol until resume.

    Keeps ``status`` (often still ``active``) but sets ``auto_patrol_suspended``
    so due heartbeats will not fire.
    """
    _require_role_agent(request, agent_code)
    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    runner = _get_proactive_runner()
    cancel_info = await runner.cancel_role(agent_code)
    role.config.auto_patrol_suspended = True
    role.next_heartbeat_at = None
    await asyncio.to_thread(ProactiveRepository.save_role, role)
    logger.info(
        "proactive.role.stop agent_code=%s was_busy=%s status=%s auto_patrol_suspended=true",
        agent_code,
        cancel_info.get("was_busy"),
        role.status,
    )
    return {
        "ok": True,
        "agent_code": agent_code,
        "status": role.status,
        "stopped": True,
        "auto_patrol_suspended": True,
        **cancel_info,
    }


@router.put("/roles/{agent_code}/resume")
async def resume_role(request: Request, agent_code: str) -> dict[str, Any]:
    """Resume a paused / draft role back to active (上岗)."""
    _require_role_agent(request, agent_code)
    role = await asyncio.to_thread(ProactiveRepository.get_role, agent_code)
    if not role:
        raise HTTPException(status_code=404, detail=f"Role '{agent_code}' not found")
    prev = role.status
    role.status = "active"
    role.config.auto_patrol_suspended = False
    role.updated_at = utc_now_iso_z()
    if not role.next_heartbeat_at:
        from evoflow.proactive.schedule import compute_next_duty_iso

        role.next_heartbeat_at = compute_next_duty_iso(role)
    await asyncio.to_thread(ProactiveRepository.save_role, role)
    logger.info("proactive.role.resumed agent_code=%s from=%s", agent_code, prev)
    return {"ok": True, "agent_code": agent_code, "status": "active", "from_status": prev}


# ═══════════════════════════════════════════════════════════════════════
#  Helpers
# ═══════════════════════════════════════════════════════════════════════


def _feishu_binding_for_role(role: ProactiveRole) -> dict[str, Any]:
    from evoflow.proactive.feishu_binding import feishu_binding_public

    return feishu_binding_public(role.config)


def _role_to_dict(role: ProactiveRole) -> dict[str, Any]:
    from evoflow.proactive.schedule import (
        resolve_next_duty_display,
        schedule_summary_for_role,
        wire_role_schedule,
    )

    next_duty = resolve_next_duty_display(role)
    within_work_hours = True
    try:
        from evoflow.proactive.schedule import cron_matches_role_now

        if role.config.work_schedule_enabled:
            within_work_hours = cron_matches_role_now(role)
    except Exception:
        within_work_hours = True
    system_front_desk = False
    agent_name = ""
    agent_description = ""
    try:
        from evoflow.agents.xiaomi.identity import is_xiaomi_agent

        system_front_desk = is_xiaomi_agent(role.agent_code)
    except Exception:
        system_front_desk = False
    # List path: load_agent_config (TTL cache) only — never get_agent(include_soul=True).
    # Soul/identity materialize was the N× disk hit that made /roles (and 自动化首屏) crawl.
    try:
        from evoflow.config.agents_config import load_agent_config

        code_for_agent = str(role.agent_code or "").strip()
        agent_cfg = load_agent_config(code_for_agent) if code_for_agent else None
        if agent_cfg is not None:
            agent_name = str(getattr(agent_cfg, "agent_name", None) or "").strip()
            agent_description = str(getattr(agent_cfg, "description", None) or "").strip()
    except Exception:
        pass
    # 展示名单源 = agent_name；role_name 空/脏时用 agent_name 回填返回（兼容旧字段）。
    code = str(role.agent_code or "").strip()
    display_name = str(role.role_name or "").strip()
    if not display_name or display_name.casefold() in {"none", "null", "undefined"} or (code and display_name == code):
        display_name = agent_name or ""
    if not agent_name and display_name:
        agent_name = display_name
    feishu_binding = _feishu_binding_for_role(role)
    return {
        "agent_code": role.agent_code,
        "role_name": display_name,
        "agent_name": agent_name,
        "agent_description": agent_description,
        "department": role.department,
        "system_front_desk": system_front_desk,
        "config": {
            "responsibilities": role.config.responsibilities,
            "workspace_path": role.config.workspace_path,
            "knowledge_vault_ids": list(getattr(role.config, "knowledge_vault_ids", None) or []),
            "kpis": role.config.kpis,
            "autonomy_level": role.config.autonomy_level.value,
            "max_initiatives_per_cycle": role.config.max_initiatives_per_cycle,
            "risk_threshold": role.config.risk_threshold.value,
            "risk_threshold_enabled": bool(
                getattr(role.config, "risk_threshold_enabled", False)
            ),
            "approval_channels": role.config.approval_channels,
            "approval_timeout_minutes": role.config.approval_timeout_minutes,
            "soul_md": role.config.soul_md[:200] if role.config.soul_md else "",
            "think_mode": role.config.think_mode,
            "model_name": role.config.model_name or "",
            "max_turns": role.config.max_turns,
            "timeout_seconds": role.config.timeout_seconds,
            "skills": role.config.skills,
            "work_schedule_enabled": role.config.work_schedule_enabled,
            "work_start_hour": role.config.work_start_hour,
            "work_end_hour": role.config.work_end_hour,
            "approval_timeout_by_type": role.config.approval_timeout_by_type,
            "daily_budget_usd": role.config.daily_budget_usd,
            "per_run_budget_usd": float(getattr(role.config, "per_run_budget_usd", 0) or 0),
            "budget_exceed_policy": str(getattr(role.config, "budget_exceed_policy", None) or "skip_patrol"),
            "auto_patrol_suspended": bool(getattr(role.config, "auto_patrol_suspended", False)),
            "reports_to": str(getattr(role.config, "reports_to", "") or "").strip(),
            "memory_enabled": bool(getattr(role.config, "memory_enabled", True)),
            "thinking_enabled": getattr(role.config, "thinking_enabled", None),
            "vision_enabled": getattr(role.config, "vision_enabled", None),
            "inject_user_profile": getattr(role.config, "inject_user_profile", None),
            "inject_skills": getattr(role.config, "inject_skills", None),
            "inject_kb": getattr(role.config, "inject_kb", None),
            "inject_soul": getattr(role.config, "inject_soul", None),
            "feishu_binding": feishu_binding,
            "wecom_bot_id": getattr(role.config, "wecom_bot_id", "") or "",
            "wecom_secret": getattr(role.config, "wecom_secret", "") or "",
            "wecom_bound_at": getattr(role.config, "wecom_bound_at", "") or "",
        },
        "reports_to": str(getattr(role.config, "reports_to", "") or "").strip(),
        "feishu_binding": feishu_binding,
        "wecom_bot_id": getattr(role.config, "wecom_bot_id", "") or "",
        "wecom_secret": getattr(role.config, "wecom_secret", "") or "",
        "wecom_bound_at": getattr(role.config, "wecom_bound_at", "") or "",
        "heartbeat_rrule": role.heartbeat_rrule,
        "heartbeat_schedule": wire_role_schedule(role),
        "schedule_summary": schedule_summary_for_role(role),
        "status": role.status,
        "auto_patrol_suspended": bool(getattr(role.config, "auto_patrol_suspended", False)),
        "within_work_hours": within_work_hours,
        "last_heartbeat_at": role.last_heartbeat_at,
        "next_heartbeat_at": next_duty,
        "created_at": role.created_at,
        "updated_at": role.updated_at,
    }


def _initiative_result(status) -> str | None:
    """Terminal execution outcome — distinct from lifecycle ``status``.

    ``completed`` / ``failed`` are both "done", but result tells success vs failure.
    """
    from evoflow.proactive.models import InitiativeStatus

    if status == InitiativeStatus.COMPLETED:
        return "success"
    if status == InitiativeStatus.FAILED:
        return "failure"
    return None


def _initiative_to_dict(init) -> dict[str, Any]:
    return {
        "id": init.id,
        "role_agent_code": init.role_agent_code,
        "title": init.title,
        "description": init.description,
        "rationale": init.rationale,
        "action_type": init.action_type.value,
        "risk_level": init.risk_level.value,
        "action_plan": init.action_plan,
        "expected_outcome": init.expected_outcome,
        "status": init.status.value,
        # success | failure | null — 失败≠成功，勿与「流程已结束」混读 status
        "result": _initiative_result(init.status),
        "approval_id": init.approval_id,
        "approved_by": init.approved_by,
        "approved_at": init.approved_at,
        "approval_timeout_minutes": init.approval_timeout_minutes,
        "execution_thread_id": init.execution_thread_id,
        "execution_result": init.execution_result,
        "round_id": init.round_id,
        "goal": init.goal,
        "outcome": init.outcome,
        "created_at": init.created_at,
        "updated_at": init.updated_at,
    }


def _synthesize_round_journals_from_chat(
    agent_code: str,
    *,
    limit: int = 40,
) -> list[dict[str, Any]]:
    """Build synthetic round_log rows from duty/task/legacy chat sessions (fallback)."""
    code = str(agent_code or "").strip()
    if not code:
        return []
    legacy = f"proactive:{code}"
    duty_prefix = f"proactive:{code}:duty:"
    task_prefix = f"proactive:{code}:task:"
    try:
        from evoflow.persistence.db import get_db

        rows = (
            get_db()
            .execute(
                """
                SELECT round_id,
                       MIN(created_at) AS first_at,
                       MAX(created_at) AS last_at,
                       COUNT(*) AS msg_n,
                       SUM(CASE WHEN role = 'tool' THEN 1 ELSE 0 END) AS tool_n
                FROM evoflow_chat_messages
                WHERE (
                        session_key = ?
                     OR session_key LIKE ?
                     OR session_key LIKE ?
                      )
                  AND round_id IS NOT NULL
                  AND TRIM(round_id) != ''
                GROUP BY round_id
                ORDER BY last_at DESC
                LIMIT ?
                """,
                (
                    legacy,
                    f"{duty_prefix}%",
                    f"{task_prefix}%",
                    max(1, min(int(limit), 80)),
                ),
            )
            .fetchall()
        )
    except Exception:
        logger.debug(
            "proactive.work_board: synth rounds from chat failed role=%s",
            code,
            exc_info=True,
        )
        return []

    out: list[dict[str, Any]] = []
    for row in rows:
        rid = str(row["round_id"] or "").strip()
        if not rid:
            continue
        first_at = str(row["first_at"] or "").strip()
        last_at = str(row["last_at"] or "").strip() or first_at
        msg_n = int(row["msg_n"] or 0)
        tool_n = int(row["tool_n"] or 0)
        kind = "派发" if rid.startswith("dispatch:") else "值班"
        out.append(
            {
                "id": f"chat-round:{rid}",
                "role_agent_code": code,
                "title": f"{kind}轮次",
                "description": f"轨迹 {msg_n} 条 · 工具 {tool_n} 次",
                "rationale": "",
                "action_type": "report",
                "risk_level": "low",
                "action_plan": {
                    "kind": "round_log",
                    "phase": "wrap_up",
                    "synthetic": True,
                    "source": "chat",
                    "msg_count": msg_n,
                    "tool_count": tool_n,
                },
                "expected_outcome": "",
                "status": "completed",
                "result": "success",
                "approval_id": None,
                "approved_by": None,
                "approved_at": None,
                "approval_timeout_minutes": 0,
                "execution_thread_id": None,
                "execution_result": "",
                "round_id": rid,
                "goal": "",
                "outcome": f"本轮轨迹 {msg_n} 条（工具 {tool_n} 次）；细节见「工作轨迹」",
                "created_at": first_at,
                "updated_at": last_at,
            }
        )
    return out


_RISK_LEVEL_ZH = {
    "low": "低风险",
    "medium": "中风险",
    "med": "中风险",
    "high": "高风险",
    "critical": "严重",
}

_BUILTIN_AGENT_ZH = {
    "xiaomi": "小V",
    "main": "主对话",
    "lead_agent": "主对话",
    "executor": "执行器",
}


def _agent_display_name(code: str) -> str:
    """Resolve agent_code → 中文展示名（agent_name / role_name / 内置表）。"""
    c = str(code or "").strip()
    if not c:
        return ""
    try:
        from evoflow.config.agents_config import load_agent_config

        cfg = load_agent_config(c)
        name = str(getattr(cfg, "agent_name", None) or "").strip() if cfg is not None else ""
        if name and name.casefold() != c.casefold():
            return name
    except Exception:
        pass
    try:
        role = ProactiveRepository.get_role(c)
        if role is not None:
            for cand in (getattr(role, "agent_name", None), getattr(role, "role_name", None)):
                name = str(cand or "").strip()
                if name and name.casefold() != c.casefold():
                    return name
    except Exception:
        pass
    return _BUILTIN_AGENT_ZH.get(c.casefold(), c)


def _enrich_work_board_task(task: dict[str, Any]) -> dict[str, Any]:
    """Attach *_zh fields for Panel employee task rail."""
    if not isinstance(task, dict):
        return task
    out = dict(task)
    assignee = str(out.get("assigned_to") or "").strip()
    raised = str(out.get("raised_by") or "").strip()
    risk = str(out.get("risk_level") or "").strip()
    if assignee:
        out["assigned_to_zh"] = _agent_display_name(assignee)
    if raised:
        out["raised_by_zh"] = _agent_display_name(raised)
    if risk:
        out["risk_level_zh"] = _RISK_LEVEL_ZH.get(risk.casefold(), risk)
    # Prefer Chinese status when backend already stamped status_zh; else leave UI to map.
    if not str(out.get("status_zh") or "").strip():
        try:
            from evoflow.admin.tasks import _status_zh

            out["status_zh"] = _status_zh(str(out.get("status") or ""))
        except Exception:
            pass
    return out


def _approval_to_dict(appr, *, enrich: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": appr.id,
        "initiative_id": appr.initiative_id,
        "task_id": getattr(appr, "task_id", "") or "",
        "role_agent_code": appr.role_agent_code,
        "channel": appr.channel,
        "feishu_message_id": appr.feishu_message_id,
        "status": appr.status.value,
        "decided_by": appr.decided_by,
        "decided_at": appr.decided_at,
        "decision_comment": appr.decision_comment,
        "rejection_reason": appr.rejection_reason,
        "escalation_level": appr.escalation_level,
        "created_at": appr.created_at,
        "updated_at": appr.updated_at,
        "kind": "initiative",
        "orphan": False,
        "summary": "",
        "outputs": [],
        "handlers": [],
        "push_log": [],
    }
    if not enrich:
        return out
    try:
        from evoflow.persistence.channel_push_repositories import list_by_approval

        out["push_log"] = list_by_approval(str(appr.id or ""), limit=30)
    except Exception:
        out["push_log"] = []
    role = ProactiveRepository.get_role(appr.role_agent_code)
    init = ProactiveRepository.get_initiative(appr.initiative_id)
    out["role_name"] = (role.role_name if role else "") or appr.role_agent_code
    if init:
        risk = init.risk_level
        out["initiative_title"] = init.title
        out["initiative_description"] = (init.description or "")[:400]
        out["risk_level"] = risk.value if hasattr(risk, "value") else str(risk or "")
        out["action_type"] = init.action_type.value if hasattr(init.action_type, "value") else str(init.action_type or "")
        out["approval_timeout_minutes"] = int(init.approval_timeout_minutes or 30)
        out["goal"] = init.goal or ""
    else:
        out["initiative_title"] = ""
        out["initiative_description"] = ""
        out["risk_level"] = ""
        out["action_type"] = ""
        out["approval_timeout_minutes"] = 30
        out["goal"] = ""

    tid = str(out.get("task_id") or "").strip()
    if not tid and str(appr.initiative_id or "").startswith("task:"):
        tid = str(appr.initiative_id)[5:].strip()
        out["task_id"] = tid
    if tid:
        try:
            from evoflow.admin.tasks import task_summary_of
            from evoflow.collab.task_handlers import task_handlers_of
            from evoflow.collab.task_outputs import task_outputs_of
            from evoflow.proactive.work_items import load_work_item_task

            task = load_work_item_task(tid)
            if not task:
                out["orphan"] = True
                out["kind"] = "orphan"
                if not out.get("initiative_title"):
                    out["initiative_title"] = f"任务已删除 · {tid}"
            else:
                handlers = task_handlers_of(task)
                pending_handoff = task.get("handlers_pending_approval") in (
                    True,
                    "true",
                    "1",
                    1,
                )
                out["kind"] = "handoff" if (pending_handoff or handlers) else "task"
                name = str(task.get("name") or task.get("title") or "").strip()
                if name:
                    out["initiative_title"] = name
                summary = task_summary_of(task)
                out["summary"] = summary
                desc = str(task.get("description") or "").strip()
                # Prefer deliverable summary for the approval body.
                body = summary or desc
                if body:
                    out["initiative_description"] = body[:800]
                out["outputs"] = task_outputs_of(task)
                # Panel / Feishu approval cards: docs & media only (never source code).
                try:
                    from evoflow.collab.task_outputs import shareable_approval_outputs

                    out["outputs"] = shareable_approval_outputs(out["outputs"])
                except Exception:
                    pass
                out["handlers"] = handlers
                if not out.get("risk_level"):
                    out["risk_level"] = str(task.get("risk_level") or "").strip()
                if not out.get("action_type"):
                    out["action_type"] = str(task.get("action_type") or "").strip()
        except Exception:
            logger.debug(
                "proactive.approval enrich task failed task=%s",
                tid,
                exc_info=True,
            )
    return out
