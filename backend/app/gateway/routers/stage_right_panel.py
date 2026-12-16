"""右栏面板类型清单 + 当前状态接口 —— 前端与模型共用同一份真源。

状态读写（内存 + 落盘）已迁到 ``evoflow.stage.right_stage_state``，
以便 harness / LangGraph 工具进程在不 import ``app.*`` 的前提下读到同一份快照（R1）。
本模块只保留 FastAPI 路由，并 re-export 核心 API 供既有测试与兼容导入。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body

from evoflow.stage.right_stage_state import (  # noqa: F401 — re-export for tests/compat
    _STATE,
    _STATE_LOCK,
    _clean_payload,
    _pid_alive,
    _process_start_epoch,
    _win_process_create_epoch,
    _write_state_file,
    read_right_stage_state,
    store_right_stage_state,
)
from evoflow.stage import right_stage_state as _rss


def right_stage_state_path():
    """Forward so monkeypatch on ``evoflow.stage.right_stage_state`` is visible here too."""
    return _rss.right_stage_state_path()


router = APIRouter(prefix="/api/stage/right-stage", tags=["stage-right-panel"])


def _audit_state(phase: str, saved: dict[str, Any]) -> None:
    """把一次上报/读回写进右栏审计日志（失败静默，绝不影响接口）。"""
    try:
        from evoflow.stage.right_stage_audit_log import right_stage_log

        tabs = saved.get("tabs") or []
        keys = [str((t or {}).get("key") or "-") for t in tabs]
        right_stage_log(
            "web-state",
            f"{phase} activeKey={saved.get('activeKey')} kind={saved.get('activeKind')} "
            f"collapsed={saved.get('collapsed')} tabs={len(tabs)} keys={keys} "
            f"keysRepairable={saved.get('keysRepairable')} rev={saved.get('rev')}",
        )
    except Exception:  # noqa: BLE001 - 审计绝不冒泡
        pass


@router.post("/state")
def post_right_stage_state(payload: dict[str, Any] = Body(default_factory=dict)) -> dict:
    """前端每次右栏状态变化上报一份（只含身份字段，不含预览载荷）。"""
    saved = store_right_stage_state(payload)
    _audit_state("report", saved)
    return {"ok": True, "activeKey": saved.get("activeKey"), "tabs": len(saved.get("tabs") or [])}


@router.get("/state")
def get_right_stage_state() -> dict:
    """模型/调试读回用户当前右栏停在哪一页。"""
    return read_right_stage_state()


@router.get("/current")
def get_right_stage_current(sessionKey: str | None = None) -> dict:
    """读 SQLite 实时表：已开签、顺序、当前激活页。

    - 不传 ``sessionKey`` → ``__live__``（用户此刻 UI）
    - 传了 → 该会话冻结/上报过的最后一份
    """
    try:
        from evoflow.persistence.right_stage_tables import LIVE_SCOPE, read_right_stage_current

        scope = str(sessionKey or "").strip() or LIVE_SCOPE
        row = read_right_stage_current(scope)
        if not row:
            return {"ok": True, "known": False, "reason": "no_db_row"}
        return {"ok": True, "known": True, **row}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "known": False, "error": str(exc)}


@router.get("/trail")
def get_right_stage_trail(sessionKey: str | None = None, limit: int = 100) -> dict:
    """读 SQLite 轨迹表：open/close/activate/collapse/expand/reorder。"""
    try:
        from evoflow.persistence.right_stage_tables import read_right_stage_trail

        rows = read_right_stage_trail(session_key=sessionKey, limit=limit)
        return {"ok": True, "count": len(rows), "events": rows}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "count": 0, "events": [], "error": str(exc)}


@router.get("/kinds")
def get_right_stage_kinds() -> dict:
    """返回右栏支持的面板类型、必需字段与触发语义。"""
    try:
        from evoflow.stage.right_panel_kinds import (
            AUTO_OPEN_ACTIONS,
            READ_ONLY_ACTIONS,
            kind_specs,
            should_auto_open,
        )

        kinds = [spec for spec in kind_specs() if spec.get("kind") != "artifacts"]
        return {
            "ok": True,
            "count": len(kinds),
            "kinds": kinds,
            "autoOpenActions": sorted(AUTO_OPEN_ACTIONS),
            "readOnlyActions": sorted(READ_ONLY_ACTIONS),
            "samples": {
                "tasks.list": should_auto_open("tasks.list"),
                "employees.wake": should_auto_open("employees.wake"),
            },
        }
    except Exception as exc:  # pragma: no cover - 契约表异常不应拖垮前端
        return {"ok": False, "error": str(exc), "kinds": []}
