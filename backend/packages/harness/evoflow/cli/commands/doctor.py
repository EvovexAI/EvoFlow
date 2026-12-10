"""evoflow doctor — 本机环境自检（卡死 / DB 锁 / 技能装了不生效 / 残留进程排查）。"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from evoflow.cli.common import add_output_flags

_STALE_PYTHON_WARN_THRESHOLD = 15


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "doctor",
        help="Diagnose local environment (DB locks, stale processes, skills roots)",
        description=(
            "本机环境自检：SQLite 锁/-wal 残留、python 残留进程、技能根目录错位、"
            "EVOFLOW_* 环境变量、库路径漂移（数据散落多份）、代码索引语义向量健康度、"
            "gateway 运行时信息。用于排查 CLI 卡死、技能装了不生效、数据散落、"
            "向量检索静默降级等问题。"
        ),
    )
    add_output_flags(parser)
    parser.set_defaults(handler=_run)


def _check_env() -> dict[str, Any]:
    relevant = [
        "EVOFLOW_HOME",
        "EVOFLOW_SKILLS_PATH",
        "EVOFLOW_CONFIG_DIR",
        "EVOFLOW_CONFIG_PATH",
        "EVOFLOW_DB_PATH",
        "EVOFLOW_PROFILE",
        "EVOFLOW_GATEWAY_URL",
        "EVOFLOW_SQLITE_BUSY_TIMEOUT_MS",
    ]
    detail: dict[str, Any] = {
        "python": sys.version.split()[0],
        "executable": str(sys.executable),
        "frozen": bool(getattr(sys, "frozen", False)),
        "envs": {k: os.getenv(k, "") for k in relevant},
    }
    try:
        from evoflow.config.data_paths import prefer_profile_base_dir, resolve_active_profile_id
        from evoflow.config.paths import get_paths

        paths = get_paths()
        shared = Path.home() / ".evoflow"
        detail["resolved_base_dir"] = str(paths.base_dir)
        detail["active_profile"] = resolve_active_profile_id(shared) if shared.is_dir() else None
        detail["profile_aware_home"] = str(prefer_profile_base_dir(shared)) if shared.is_dir() else None
        if shared.is_dir():
            root_db = shared / "data" / "app" / "evoflow.db"
            profile_home = Path(str(detail["profile_aware_home"] or ""))
            env_home_raw = (os.getenv("EVOFLOW_HOME") or "").strip()
            # Flag both: unresolved bare CLI, and env that still names the shared
            # root while we remapped to profiles/<id> (post-normalize heal).
            if profile_home.is_dir() and paths.base_dir.resolve() != profile_home.resolve():
                detail["home_mismatch"] = {
                    "cli_base": str(paths.base_dir),
                    "panel_profile": str(profile_home),
                    "root_db_exists": root_db.is_file(),
                    "EVOFLOW_HOME": env_home_raw,
                }
            elif env_home_raw:
                try:
                    env_resolved = Path(env_home_raw).expanduser().resolve()
                except OSError:
                    env_resolved = None
                if (
                    env_resolved is not None
                    and env_resolved == shared.resolve()
                    and paths.base_dir.resolve() == profile_home.resolve()
                ):
                    detail["home_remapped"] = {
                        "EVOFLOW_HOME": env_home_raw,
                        "resolved_base_dir": str(paths.base_dir),
                        "hint": "EVOFLOW_HOME 指向共享根，已自动落到 active profile",
                    }
    except Exception as exc:
        detail["resolve_error"] = str(exc)
    return {
        "name": "env",
        "ok": True,
        "detail": detail,
    }


def _check_media_credentials() -> dict[str, Any]:
    """Surface whether panel MiniMax/etc. credentials are visible to this process."""
    try:
        from evoflow.community.media_generation.config_helpers import available_media_providers
        from evoflow.config.paths import get_paths
        from evoflow.persistence.db import resolve_evolflow_db_path
        from evoflow.persistence.media_settings import get_enabled_vendors, get_media_credentials

        creds = get_media_credentials()
        enabled = get_enabled_vendors()
        mk = str(creds.get("minimaxMediaApiKey") or "").strip()
        detail = {
            "db_path": str(resolve_evolflow_db_path()),
            "base_dir": str(get_paths().base_dir),
            "enabledVendors": {
                k: bool(enabled.get(k))
                for k in ("volcengine", "minimax", "dashscope", "openai-image", "kling")
            },
            "has_minimaxMediaApiKey": bool(mk),
            "minimaxMediaBaseUrl": str(creds.get("minimaxMediaBaseUrl") or ""),
            "preferredVideoProvider": str(creds.get("preferredVideoProvider") or ""),
            "available_providers": available_media_providers(),
        }
        ok = True
        hint = None
        if enabled.get("minimax") and not mk:
            ok = False
            hint = "MiniMax 已启用但未读到 API Key：确认 CLI 的 base_dir 与面板 profile 一致（见 env.resolved_base_dir）"
        elif not enabled.get("minimax") and not (detail["available_providers"].get("video") or []):
            hint = (
                "当前进程看不到可用视频渠道。若面板已配置 MiniMax，请确认 "
                "EVOFLOW_HOME 指向 ~/.evoflow/profiles/<id>（或升级后让 CLI 自动解析 profile）"
            )
        out: dict[str, Any] = {"name": "media_credentials", "ok": ok, "detail": detail}
        if hint:
            out["hint"] = hint
        return out
    except Exception as exc:
        return {
            "name": "media_credentials",
            "ok": False,
            "detail": {"error": str(exc)},
            "hint": "无法读取 media.credentials；检查 EVOFLOW_HOME / 数据库路径",
        }


def _probe_sidecar_locks(db_path: Path) -> list[str]:
    """检查 -wal/-shm 是否被其他进程占用（Windows 上会让新进程打不开库）。"""
    locked: list[str] = []
    for suffix in ("-wal", "-shm"):
        sidecar = Path(str(db_path) + suffix)
        if not sidecar.is_file():
            continue
        try:
            with open(sidecar, "ab"):
                pass
        except (PermissionError, OSError) as exc:
            locked.append(f"{sidecar.name} ({exc})")
    return locked


def _check_database() -> dict[str, Any]:
    detail: dict[str, Any] = {}
    ok = True
    try:
        from evoflow.persistence.db import resolve_evolflow_db_path

        db_path = Path(resolve_evolflow_db_path())
    except Exception as exc:
        return {
            "name": "database",
            "ok": False,
            "detail": {"error": f"解析 DB 路径失败: {exc}"},
            "hint": "检查 config.yaml 的 storage.sqlite_path 与 EVOFLOW_DB_PATH/EVOFLOW_HOME 设置",
        }
    detail["path"] = str(db_path)
    try:
        detail["size_mb"] = round(db_path.stat().st_size / (1024 * 1024), 1)
    except OSError:
        detail["size_mb"] = None
    locked = _probe_sidecar_locks(db_path)
    detail["locked_sidecars"] = locked
    if locked:
        ok = False
        detail["error"] = "SQLite sidecar 被其他进程占用"
    else:
        conn: sqlite3.Connection | None = None
        t0 = time.perf_counter()
        try:
            conn = sqlite3.connect(str(db_path), timeout=3.0)
            conn.execute("PRAGMA busy_timeout=2000")
            rows = conn.execute("PRAGMA quick_check").fetchall()
            result = str(rows[0][0]) if rows else "no result"
            detail["quick_check"] = result
            detail["connect_ms"] = round((time.perf_counter() - t0) * 1000, 1)
            if result != "ok":
                ok = False
                detail["error"] = f"quick_check 异常: {result[:200]}"
        except sqlite3.OperationalError as exc:
            ok = False
            detail["error"] = f"打开/查询 DB 失败: {exc}"
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    hint = None
    if locked:
        hint = (
            "有残留的 evoflow/python 进程占着 -wal/-shm：在任务管理器结束对应进程后重试；"
            "确认无进程运行时可手动删除列出的 sidecar 文件"
        )
    elif not ok:
        hint = "DB 打不开/校验不过：先停掉所有 evoflow 进程，必要时备份后重建库"
    out: dict[str, Any] = {"name": "database", "ok": ok, "detail": detail}
    if hint:
        out["hint"] = hint
    return out


def _check_skills() -> dict[str, Any]:
    try:
        from evoflow.skills.loader import describe_skills_root_context

        ctx = describe_skills_root_context()
    except Exception as exc:
        return {"name": "skills", "ok": False, "detail": {"error": str(exc)}}
    warnings = list(ctx.get("warnings") or [])
    out: dict[str, Any] = {
        "name": "skills",
        "ok": not warnings,
        "detail": {
            "active_root": ctx.get("active"),
            "active_source": ctx.get("active_source"),
            "candidates": ctx.get("candidates"),
        },
        "warnings": warnings,
    }
    if warnings:
        out["hint"] = "技能只从生效根加载；把目录里的技能移动/复制到生效根的 skills/custom/ 下，或用面板技能页安装"
    return out


def _check_db_paths() -> dict[str, Any]:
    """扫描候选库路径，暴露「同一份数据散落在哪几个文件」（相对路径漂移问题）。

    【self-evolution-bot · 2026-12-09 · 第149轮 · 模型:Xing4.1-Preview】
    改了什么：doctor 新增 db_paths 检查——枚举 profile 库 / 共享根库两类 base 下的
    app 与 observability 库，把「存在但不是当前解析目标（跨 base）」的列出来并判 not ok。
    为什么：storage.sqlite_path 是相对路径，锚定 base_dir；历史上 cwd 不同时曾生成过
    多份库（实测 profile 下曾躺 0 字节空壳、backend/ 下 1.6MB 陈旧库）。这类漂移
    平时不可见，只有 doctor 这种巡检入口能一次看清。
    """
    try:
        from evoflow.config.data_paths import (
            app_db_path,
            observability_db_path,
            prefer_profile_base_dir,
            resolve_data_base_dir,
        )
        from evoflow.persistence.db import resolve_evolflow_db_path

        resolved = resolve_evolflow_db_path()
        resolved_base = Path(resolved).resolve().parent.parent  # <base>/data/app
        bases: list[Path] = []
        try:
            bases.append(Path(resolve_data_base_dir()))
        except Exception:
            pass
        try:
            shared = Path.home() / ".evoflow"
            if shared.is_dir():
                bases.append(Path(prefer_profile_base_dir(shared)))
        except Exception:
            pass
        seen: set[Path] = set()
        extras: list[dict[str, Any]] = []
        for base in bases:
            for kind, make in (("app", app_db_path), ("observability", observability_db_path)):
                try:
                    p = make(base).resolve()
                except Exception:
                    continue
                if p in seen or not p.is_file():
                    continue
                seen.add(p)
                # 只判「同类库散落在别的 base」或 legacy 扁平名——observability 与 app
                # 本就是两张独立的表，跨类比较会把合法的分库误报成漂移。
                if p.parent.parent == resolved_base:
                    continue
                try:
                    size_mb = round(p.stat().st_size / (1024 * 1024), 1)
                except OSError:
                    size_mb = None
                extras.append({"path": str(p), "kind": kind, "size_mb": size_mb})
        detail: dict[str, Any] = {
            "resolved": str(resolved),
            "resolved_exists": resolved.is_file(),
            "extra_dbs": extras,
        }
        return {
            "name": "db_paths",
            "ok": not extras,
            "detail": detail,
            "hint": (
                "检测到当前解析目标之外的库文件：数据可能散落多份。"
                "确认哪份是现役（面板 profile 目录下那份），其余可备份后删除；"
                "或设 EVOFLOW_DB_PATH/EVOFLOW_HOME 固定锚点"
            ) if extras else None,
        }
    except Exception as exc:
        return {
            "name": "db_paths",
            "ok": True,
            "detail": {"error": str(exc)},
        }


def _check_code_index_vectors() -> dict[str, Any]:
    """验证代码索引库的 sqlite-vec 扩展与 code_vec 行数（语义检索健康度）。

    【self-evolution-bot · 2026-12-09 · 第149轮 · 模型:Xing4.1-Preview】
    改了什么：doctor 新增 code_index_vectors 检查——对当前工作区的索引库
    （<root>/.evoflow/code_index/index.db）实测加载 sqlite-vec，报 vector_available
    与 code_vec 行数；加载失败判 not ok 并给出 pip install sqlite-vec 的下一步。
    为什么：store.py 只在进程内 WARNING 一次（重启后日志里找不到），静默降级
    长期无人察觉；doctor 是巡检入口，把「语义向量到底在不在」变成可执行命令。
    """
    try:
        from evoflow.code_index.store import _load_sqlite_vec_extension, index_db_path

        # doctor 可能在子目录里跑：从 cwd 向上找最近一个已构建的索引库
        # （索引库按 workspace root 存，<root>/.evoflow/code_index/index.db）。
        root = Path.cwd().resolve()
        db_path = index_db_path(str(root))
        if not db_path.is_file():
            probe = root
            for _ in range(8):
                if probe.parent == probe:
                    break
                probe = probe.parent
                candidate = index_db_path(str(probe))
                if candidate.is_file():
                    db_path = candidate
                    break
        detail: dict[str, Any] = {"db_path": str(db_path), "db_exists": db_path.is_file()}
        if not db_path.is_file():
            return {
                "name": "code_index_vectors",
                "ok": True,
                "detail": detail,
                "hint": "代码索引库尚未构建（首次搜索会自动构建）",
            }
        conn = sqlite3.connect(str(db_path), timeout=3.0)
        try:
            _load_sqlite_vec_extension(conn)
            detail["vector_available"] = True
            try:
                detail["code_vec_rows"] = conn.execute(
                    "SELECT count(*) FROM code_vec"
                ).fetchone()[0]
            except sqlite3.OperationalError:
                detail["code_vec_rows"] = 0
                detail["vector_available"] = False
        except Exception as exc:
            detail["vector_available"] = False
            detail["error"] = str(exc)
        finally:
            try:
                conn.close()
            except Exception:
                pass
        ok = bool(detail.get("vector_available"))
        return {
            "name": "code_index_vectors",
            "ok": ok,
            "detail": detail,
            "hint": (
                "sqlite-vec 扩展加载失败：语义向量检索已静默降级为关键词。"
                "下一步：pip install sqlite-vec（或 backend/.venv 里补装）后重跑 doctor"
            ) if not ok else None,
        }
    except Exception as exc:
        return {
            "name": "code_index_vectors",
            "ok": True,
            "detail": {"error": str(exc)},
        }


def _count_stale_python_processes() -> dict[str, Any] | None:
    """统计 python 进程数（残留堆积会让 venv python 启动极慢甚至挂起）。"""
    try:
        if sys.platform == "win32":
            output = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq python.exe", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            lines = [ln for ln in (output.stdout or "").splitlines() if ln.strip().startswith('"')]
            count = len(lines)
        else:
            output = subprocess.run(
                ["pgrep", "-c", "python"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            count = int((output.stdout or "0").strip() or 0)
    except Exception:
        return None
    return {"name": "processes", "ok": count < _STALE_PYTHON_WARN_THRESHOLD, "detail": {"python_process_count": count}}


def _find_gateway_runtime() -> dict[str, Any]:
    """尽力读取面板写的 backend-runtime.json（profile 目录下）。"""
    candidates: list[Path] = []
    home = os.getenv("EVOFLOW_HOME", "").strip()
    if home:
        candidates.append(Path(home) / "backend-runtime.json")
    for base in (Path.home() / ".evoflow", Path.home() / ".evoflow-dev"):
        profiles = base / "profiles"
        if profiles.is_dir():
            try:
                candidates.extend(p / "backend-runtime.json" for p in sorted(profiles.iterdir()) if p.is_dir())
            except OSError:
                pass
    for candidate in candidates:
        try:
            if candidate.is_file():
                data = json.loads(candidate.read_text(encoding="utf-8"))
                return {
                    "path": str(candidate),
                    "baseUrl": data.get("baseUrl"),
                    "port": data.get("port"),
                    "status": data.get("status"),
                    "pid": data.get("pid"),
                }
        except Exception:
            continue
    return {"path": None}


def _run(args: argparse.Namespace) -> dict[str, Any]:
    checks: list[dict[str, Any]] = [
        _check_env(),
        _check_database(),
        _check_db_paths(),
        _check_media_credentials(),
        _check_skills(),
        _check_code_index_vectors(),
    ]
    proc_check = _count_stale_python_processes()
    if proc_check is not None:
        if not proc_check["ok"]:
            proc_check["hint"] = (
                f"检测到 {proc_check['detail']['python_process_count']} 个 python 进程：残留堆积可能导致 "
                "venv python 启动极慢甚至挂起（CLI 卡死的常见根因）。清理不需要的 python 进程后重试"
            )
        checks.append(proc_check)
    runtime = _find_gateway_runtime()

    hints: list[str] = []
    for check in checks:
        hints.extend(check.get("warnings") or [])
        if check.get("hint"):
            hints.append(check["hint"])
    hints.append(
        "CLI 长时间无响应时的替代通道：EvoPanel/gateway HTTP API"
        + (f"（当前 gateway: {runtime.get('baseUrl')}）" if runtime.get("baseUrl") else "（端口见 profile 目录下 backend-runtime.json）")
    )

    return {
        "command": "doctor",
        "ok": all(bool(c.get("ok")) for c in checks),
        "checks": checks,
        "gateway_runtime": runtime,
        "hints": hints,
    }
