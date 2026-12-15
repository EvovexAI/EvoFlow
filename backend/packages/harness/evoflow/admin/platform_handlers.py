"""platform tool domain handlers (side effects via evoflow.admin.*)."""

from __future__ import annotations

import asyncio
import concurrent.futures
import json
import logging
from typing import Any

from evoflow.admin.errors import ValidationError
from evoflow.models.credential_sanitize import is_masked_api_key

logger = logging.getLogger(__name__)


def _run_coro_sync(coro: Any) -> Any:
    """Run an async coroutine from sync platform handlers (may already be on a loop)."""

    def _run() -> Any:
        return asyncio.run(coro)

    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is not None and running.is_running():
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(_run).result(timeout=120)
    return _run()


def _arg_str(args: dict[str, Any], *keys: str) -> str:
    for k in keys:
        v = args.get(k)
        if v is not None and str(v).strip():
            return str(v).strip()
    return ""


def _arg_bool(args: dict[str, Any], key: str, default: bool = False) -> bool:
    if key not in args:
        return default
    v = args.get(key)
    if isinstance(v, bool):
        return v
    if isinstance(v, str):
        return v.strip().lower() not in {"0", "false", "no", "off", ""}
    return bool(v)


def _arg_json_value(args: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        v = args.get(k)
        if v is None:
            continue
        if isinstance(v, (dict, list)):
            return v
        if isinstance(v, str) and v.strip():
            try:
                return json.loads(v)
            except Exception:
                return v
    return None


def _workflow_app_result(data: dict[str, Any]) -> dict[str, Any]:
    app = data.get("app") if isinstance(data.get("app"), dict) else {}
    app_id = _arg_str(data, "appId", "app_id") or _arg_str(app, "id")
    out: dict[str, Any] = {"ok": True, **data}
    if app_id:
        out["appId"] = app_id
        out["app_id"] = app_id
    name = _arg_str(app, "name") or _arg_str(data, "name", "title")
    if name:
        out["name"] = name
        out["title"] = name
    status = _arg_str(app, "status") or _arg_str(data, "status")
    if status:
        out["status"] = status
    return out


# ── knowledge ──────────────────────────────────────────────────────────────


def knowledge_list(args: dict[str, Any]) -> dict[str, Any]:
    """列出平台自有知识库；默认去掉与 ``storageDir`` 逐字相同的 ``resolvedStorageDir``。

    【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：默认对每条库做去重（``resolvedStorageDir`` 与 ``storageDir`` 同值时删掉
    前者），``full=true`` 回 service 原文。
    为什么：现网 7 个库实测 **10235 字节**，其中 ``storageDir`` 686 + ``resolvedStorageDir``
    686，而 **7/7 两条逐字相同**——`resolvedStorageDir` 只在「存储根被重定向」时才有
    存在的必要。真正需要的是 ``id``（``platform_workflow_schema`` 明写
    ``knowledge.list → 知识库 id``），不是同一路径说两遍。
    注意：``owned_service.list_bases()`` 可能返回进程内缓存，**必须复制**后再删键，
    否则会把下游读到的对象一起改掉。
    """
    from evoflow.admin import knowledge as kn

    data = kn.list_bases()
    if _arg_bool(args, "full", False):
        return {"ok": True, **data}
    items: list[dict[str, Any]] = []
    for row in data.get("items") or []:
        copy = dict(row) if isinstance(row, dict) else row
        if isinstance(copy, dict) and copy.get("resolvedStorageDir") == copy.get("storageDir"):
            copy.pop("resolvedStorageDir", None)
        items.append(copy)
    return {
        "ok": True,
        **{k: v for k, v in data.items() if k != "items"},
        "items": items,
        "deduped": True,
        "note": "resolvedStorageDir 与 storageDir 相同时已省略；要原文传 full=true。",
    }


def knowledge_search(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import knowledge as kn

    query = _arg_str(args, "query")
    if not query:
        raise ValidationError("query is required")
    # Accept both legacy vaultId/vault_id and current kbId/kb_id spellings;
    # ``knowledge.recall`` now takes ``kb_id`` (owned KB), vault_id is optional/legacy.
    kb_id = _arg_str(args, "kbId", "kb_id", "vaultId", "vault_id") or None
    limit = int(args.get("top_k") or args.get("limit") or 8)
    # 默认 hybrid：与前小V专用检索一致（多库扇出 + 语义/关键词）；无向量时 recall 侧会退化
    mode = _arg_str(args, "mode") or "hybrid"
    category = _arg_str(args, "category") or None
    data = kn.recall(query, kb_id=kb_id, category=category, limit=limit, mode=mode)
    entries = data.get("entries") or data.get("results") or data.get("hits") or []
    if not isinstance(entries, list):
        entries = []
    return {
        "ok": True,
        **data,
        "hits": len(entries),
        "results": entries,
        "hint": "用片段口语回答；引用 title/path；无命中勿编造。",
    }


def knowledge_create(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import knowledge as kn
    from evoflow.admin.assistant_guides import build_knowledge_create_assistant_guide

    name = _arg_str(args, "name", "title")
    if not name:
        raise ValidationError("name is required")
    # Platform knowledge = owned KB. Legacy Obsidian vault APIs (vaultPath /
    # accessMode / legacy-vault create) were removed with the knowledge merge.
    data = kn.create_owned_base(
        name=name,
        description=_arg_str(args, "description", "desc"),
        embedding_model_ref=_arg_str(args, "embeddingModelRef", "embedding_model_ref") or None,
    )
    out = {
        "ok": True,
        **data,
        "hint": "已创建平台自有知识库；写入内容用 knowledge.ingest（vaultId/kbId 均可）。",
    }
    out["assistant_guide"] = build_knowledge_create_assistant_guide(out)
    return out


def knowledge_reindex(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import knowledge as kn

    kb_id = _arg_str(args, "kbId", "kb_id", "vaultId", "vault_id")
    if not kb_id:
        raise ValidationError("kbId is required")
    data = kn.reindex_owned_base(
        kb_id,
        embedding_model_ref=_arg_str(args, "embeddingModelRef", "embedding_model_ref") or None,
        # Default false: omit force → incremental/cheaper path; force=true rebuilds all (DEF-06).
        force=_arg_bool(args, "force", False),
    )
    return {
        "ok": True,
        **data,
        "kbId": kb_id,
        "vaultId": kb_id,
        "hint": "已排队重索引；全量重建请传 force=true；大文档切 local 时可传 embeddingModelRef=bge-small-zh。",
    }


def knowledge_requeue(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import knowledge as kn

    kb_id = _arg_str(args, "kbId", "kb_id", "vaultId", "vault_id") or None
    limit = int(args.get("limit") or 200)
    data = kn.requeue_owned_orphans(kb_id, limit=limit)
    return {
        "ok": True,
        **data,
        "hint": "已把卡住的 pending/processing 文档重新排队索引。",
    }


def knowledge_ingest(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import knowledge as kn

    title = _arg_str(args, "title")
    content = _arg_str(args, "content", "knowledge")
    if not title or not content:
        raise ValidationError("title and content are required")
    vault_id = _arg_str(args, "vaultId", "vault_id", "kbId", "kb_id") or None
    payload = {
        "title": title,
        "content": content,
        "inboxPath": _arg_str(args, "inboxPath", "inbox_path") or None,
    }
    data = kn.remember(payload, vault_id=vault_id)
    nested = data.get("result") if isinstance(data.get("result"), dict) else {}
    path = str(nested.get("path") or data.get("path") or data.get("note_path") or "")
    out = {"ok": True, **data}
    if path:
        out["path"] = path
        out["notePath"] = path
        out["note_path"] = path
    return out


def knowledge_notes(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import knowledge as kn

    vault_id = _arg_str(args, "vaultId", "vault_id", "kbId", "kb_id") or None
    prefix = _arg_str(args, "prefix", "path")
    limit = int(args.get("limit") or 80)
    return {"ok": True, **kn.list_knowledge(vault_id=vault_id, prefix=prefix, limit=limit)}


def knowledge_note_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import knowledge as kn

    path = _arg_str(args, "path")
    if not path:
        raise ValidationError("path is required")
    vault_id = _arg_str(args, "vaultId", "vault_id", "kbId", "kb_id") or None
    return {"ok": True, **kn.get_knowledge(path, vault_id=vault_id)}


def knowledge_note_delete(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import knowledge as kn

    path = _arg_str(args, "path")
    if not path:
        raise ValidationError("path is required")
    vault_id = _arg_str(args, "vaultId", "vault_id", "kbId", "kb_id") or None
    return {"ok": True, **kn.delete_knowledge(path, vault_id=vault_id)}


def knowledge_delete(args: dict[str, Any]) -> dict[str, Any]:
    """Delete an owned knowledge base (destructive; requires confirm)."""
    from evoflow.admin import knowledge as kn

    kb_id = _arg_str(args, "kbId", "kb_id", "vaultId", "vault_id", "id")
    if not kb_id:
        raise ValidationError("kbId is required")
    return {"ok": True, **kn.delete_owned_base(kb_id)}


# ── workflow ───────────────────────────────────────────────────────────────


def workflow_list(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    return {
        "ok": True,
        **apps_admin.list_apps(
            status=_arg_str(args, "status") or None,
            search=_arg_str(args, "search", "query") or None,
            limit=int(args.get("limit") or 50),
        ),
    }


def workflow_schema(_args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.platform_workflow_schema import build_workflow_platform_schema

    return {"ok": True, **build_workflow_platform_schema()}


def workflow_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    app_id = _arg_str(args, "appId", "app_id", "id")
    if not app_id:
        raise ValidationError("appId is required")
    data = apps_admin.get_app(app_id)
    # Avoid duplicating app fields at the top level (CORE-WF-06).
    return {
        "ok": True,
        "appId": app_id,
        "app_id": app_id,
        "app": data.get("app") if isinstance(data.get("app"), dict) else data,
    }


def workflow_run(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin
    from evoflow.authz.agent_actor import resolve_invoker_stamp

    app_id = _arg_str(args, "appId", "app_id", "id")
    if not app_id:
        raise ValidationError("appId is required")
    parameters = args.get("parameters") if isinstance(args.get("parameters"), dict) else {}
    # 责任人 = 运行时注入的 principal_id / proactive_agent_code（platform_tool 已绑 ambient）
    # 不是 session agent_id（agent:main:…）——那是频道标识，不是调用人身份
    invoker = resolve_invoker_stamp()
    # Chat session that invoked platform — workflow run itself stays
    # thread-unbound, but child_works icons need this origin for the bar.
    origin_session_key = _arg_str(args, "session_key", "sessionKey") or ""
    # Manual platform workflow.run → production (F-4). Explicit run_kind=debug
    # only when the caller asks for it (debug panel / lab).
    run_kind = _arg_str(args, "run_kind", "runKind") or None
    data = apps_admin.run_app(
        app_id,
        parameters=parameters,
        run_kind=run_kind,
        raised_by=invoker.get("raised_by"),
        created_by=invoker.get("created_by"),
        principal_id=invoker.get("principal_id"),
        operator_label=invoker.get("operator_label"),
        origin_session_key=origin_session_key or None,
    )
    run = data.get("run") if isinstance(data.get("run"), dict) else {}
    run_id = str(run.get("run_id") or data.get("run_id") or data.get("runId") or "")
    task_id = str(run.get("task_id") or data.get("task_id") or data.get("taskId") or "").strip()
    out = {"ok": True, **data}
    # Always hoist ids for platform_ui (右栏 collab-workflow + 避免落到 /apps 菜单)
    out["appId"] = app_id
    out["app_id"] = app_id
    if run_id:
        out["runId"] = run_id
        out["run_id"] = run_id
    if task_id:
        out["task_id"] = task_id
        out["taskId"] = task_id
    # 通知标题用应用名，勿回落到 task/run id
    app_blob = data.get("app") if isinstance(data.get("app"), dict) else {}
    app_name = str(
        run.get("app_name") or data.get("app_name") or app_blob.get("name") or ""
    ).strip()
    if not app_name:
        try:
            from evoflow.persistence import app_repositories

            loaded = app_repositories.load_app(app_id)
            if isinstance(loaded, dict):
                nested = loaded.get("app") if isinstance(loaded.get("app"), dict) else {}
                app_name = str(loaded.get("name") or nested.get("name") or "").strip()
        except Exception:
            app_name = ""
    if app_name:
        out["name"] = app_name
        out["app"] = {"id": app_id, "name": app_name}
    return out


def workflow_stop(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    run_id = _arg_str(args, "runId", "run_id")
    if not run_id:
        raise ValidationError("runId is required")
    reason = _arg_str(args, "reason") or "小V按用户要求停止"
    if _arg_bool(args, "pause", False):
        return {"ok": True, **apps_admin.pause_run(run_id, reason=reason)}
    return {"ok": True, **apps_admin.cancel_run(run_id, reason=reason)}


def workflow_run_status(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    run_id = _arg_str(args, "runId", "run_id")
    if not run_id:
        raise ValidationError("runId is required")
    data = apps_admin.get_run(run_id)
    run = data.get("run") if isinstance(data.get("run"), dict) else {}
    status = str(data.get("status") or run.get("status") or "")
    progress = run.get("progress") if "progress" in run else data.get("progress")
    steps = run.get("steps") if isinstance(run.get("steps"), list) else data.get("steps")
    # ``run`` is the object we already flatten below. Keeping a second copy of the
    # keys that are hoisted to the top level (and the full step list / plan /
    # subtasks_sync) is pure duplication, and it triples the longest strings in the
    # payload — an agent polling a 4-node run burns context on re-reads. Keep one
    # authoritative ``steps`` here; ``run`` retains only the non-duplicated detail
    # (parameters / outputs / timestamps) that top level does not carry.
    _hoisted = {"steps", "plan", "subtasks_sync", "status", "progress", "subtask_status", "result_summary", "task_id", "error"}
    run_slim = {k: v for k, v in run.items() if k not in _hoisted}
    out = {
        "ok": True,
        **{k: v for k, v in data.items() if k != "run"},
        "run": run_slim,
        "runId": run_id,
        "run_id": run_id,
        "progress": progress,
        "steps": steps if isinstance(steps, list) else [],
        "subtask_status": run.get("subtask_status") or data.get("subtask_status") or {},
        "result_summary": run.get("result_summary") or data.get("result_summary") or "",
        "task_id": run.get("task_id") or data.get("task_id"),
        "error": run.get("error") or data.get("error"),
    }
    if status:
        out["status"] = status
    # Compact trail = index over the steps above (verification ledgers poll this
    # every few seconds, so a second copy of each step's text is the fastest way to
    # blow an agent's context). ``description`` deliberately lives only in
    # ``steps`` / ``workflow.get``; ``result_summary`` is a glanceable head.
    trail = []
    for st in out["steps"] or []:
        if not isinstance(st, dict):
            continue
        entry = {
            "ref": st.get("ref"),
            "name": st.get("name"),
            "status": st.get("status"),
            "assigned_agent": st.get("assigned_agent"),
            "progress": st.get("progress"),
            "result_summary": (str(st.get("result_summary") or "")[:200]),
        }
        err = str(st.get("error_text") or "")[:200]
        if err:
            entry["error_text"] = err
        trail.append(entry)
    out["trail"] = trail
    return out


def workflow_create(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    name = _arg_str(args, "name", "title")
    if not name:
        raise ValidationError("name is required")
    steps = _arg_json_value(args, "steps")
    if not isinstance(steps, list):
        steps = []
    parameters = _arg_json_value(args, "parameters")
    if not isinstance(parameters, list):
        parameters = []
    plan = _arg_json_value(args, "plan")
    canvas = _arg_json_value(args, "canvas")
    tags = _arg_json_value(args, "tags")
    if not isinstance(tags, list):
        tags = []
    data = apps_admin.create_app(
        name=name,
        description=_arg_str(args, "description"),
        icon=_arg_str(args, "icon"),
        category=_arg_str(args, "category") or "general",
        parameters=parameters,
        steps=steps,
        goal_template=_arg_str(args, "goal", "goal_template"),
        execution_mode=_arg_str(args, "execution_mode", "executionMode") or "workflow",
        auto_run=_arg_bool(args, "auto_run", False),
        tags=tags,
        canvas=canvas if isinstance(canvas, dict) else None,
        plan=plan if isinstance(plan, dict) else None,
        # Top-level ``project_path`` was silently dropped: the parameter is
        # advertised in workflow.schema but create_app has no such kwarg, so
        # every step fell back to "no working dir" and workers picked their own
        # base. Accept both spellings and pass it through.
        project_path=_arg_str(args, "project_path", "projectPath"),
    )
    return _workflow_app_result({**data, "hint": "已创建草稿；发布前可用 workflow.publish。"})


def workflow_update(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    app_id = _arg_str(args, "appId", "app_id", "id")
    if not app_id:
        raise ValidationError("appId is required")
    patch = {k: v for k, v in args.items() if k not in {"appId", "app_id", "id", "confirm", "confirmed", "yes"} and v is not None}
    # Align with create: accept ``goal`` as alias of ``goal_template`` (CORE-WF-02).
    if "goal" in patch and "goal_template" not in patch:
        patch["goal_template"] = patch.pop("goal")
    elif "goal" in patch and "goal_template" in patch:
        patch.pop("goal", None)
    data = apps_admin.update_app(app_id, patch)
    return _workflow_app_result(data)


def workflow_delete(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    app_id = _arg_str(args, "appId", "app_id", "id")
    if not app_id:
        raise ValidationError("appId is required")
    data = apps_admin.delete_app(app_id)
    return {"ok": True, **data}


def workflow_publish(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    app_id = _arg_str(args, "appId", "app_id", "id")
    if not app_id:
        raise ValidationError("appId is required")
    data = apps_admin.publish_app(app_id)
    return _workflow_app_result({**data, "hint": "已发布，可 workflow.run 或创建 API Key。"})


def workflow_unpublish(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    app_id = _arg_str(args, "appId", "app_id", "id")
    if not app_id:
        raise ValidationError("appId is required")
    data = apps_admin.unpublish_app(app_id)
    return _workflow_app_result({**data, "hint": "已退回草稿，可继续 workflow.update 修改。"})


def workflow_generate(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    name = _arg_str(args, "name", "title")
    goal = _arg_str(args, "goal", "goal_template")
    if not name:
        raise ValidationError("name is required")
    if not goal:
        raise ValidationError("goal is required")
    steps = _arg_json_value(args, "steps")
    if not isinstance(steps, list):
        steps = []
    tags = _arg_json_value(args, "tags")
    if not isinstance(tags, list):
        tags = []
    canvas = _arg_json_value(args, "canvas")
    declared_parameters = _arg_json_value(args, "parameters")
    if not isinstance(declared_parameters, list):
        declared_parameters = None
    data = apps_admin.generate_app(
        name=name,
        goal=goal,
        steps=steps,
        description=_arg_str(args, "description"),
        icon=_arg_str(args, "icon") or "📋",
        category=_arg_str(args, "category") or "general",
        execution_mode=_arg_str(args, "execution_mode", "executionMode") or "workflow",
        auto_run=_arg_bool(args, "auto_run", False),
        auto_extract=_arg_bool(args, "auto_extract", True),
        max_params=int(args.get("max_params") or args.get("maxParams") or 5),
        tags=tags,
        canvas=canvas if isinstance(canvas, dict) else None,
        parameters=declared_parameters,
    )
    return _workflow_app_result({**data, "hint": "已从目标+步骤生成草稿应用。"})


def workflow_duplicate(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    app_id = _arg_str(args, "appId", "app_id", "id")
    if not app_id:
        raise ValidationError("appId is required")
    data = apps_admin.duplicate_app(app_id, name=_arg_str(args, "name", "title") or None)
    return _workflow_app_result({**data, "hint": "已复制为新的草稿应用。"})


def workflow_list_runs(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    app_id = _arg_str(args, "appId", "app_id", "id")
    if not app_id:
        raise ValidationError("appId is required")
    return {
        "ok": True,
        **apps_admin.list_app_runs(
            app_id,
            limit=int(args.get("limit") or 20),
            page=int(args.get("page") or 1),
        ),
    }


def workflow_resume(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    run_id = _arg_str(args, "runId", "run_id")
    if not run_id:
        raise ValidationError("runId is required")
    return {"ok": True, **apps_admin.resume_run(run_id)}


def workflow_recover(args: dict[str, Any]) -> dict[str, Any]:
    """Crash / failed-node recover from DB state (not pause-only resume)."""
    from evoflow.admin import apps as apps_admin

    run_id = _arg_str(args, "runId", "run_id")
    task_id = _arg_str(args, "taskId", "task_id")
    reason = _arg_str(args, "reason") or "platform"
    if run_id:
        return {"ok": True, **apps_admin.recover_run(run_id, reason=reason)}
    if task_id:
        return {"ok": True, **apps_admin.recover_task(task_id, reason=reason)}
    raise ValidationError("runId or taskId is required")


def workflow_revisions(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    app_id = _arg_str(args, "appId", "app_id", "id")
    if not app_id:
        raise ValidationError("appId is required")
    return {
        "ok": True,
        **apps_admin.list_app_revisions(app_id, limit=int(args.get("limit") or 50)),
    }


def workflow_restore_revision(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import apps as apps_admin

    app_id = _arg_str(args, "appId", "app_id", "id")
    version_raw = args.get("version")
    if not app_id:
        raise ValidationError("appId is required")
    if version_raw is None:
        raise ValidationError("version is required")
    data = apps_admin.restore_app_revision(
        app_id,
        int(version_raw),
        as_draft=_arg_bool(args, "as_draft", True),
    )
    return _workflow_app_result({**data, "hint": "已从历史版本恢复为当前草稿。"})


# ── settings / models ──────────────────────────────────────────────────────


# 【self-evolution-bot · 2026-11-19 · 第62轮 · 模型:deepseek-v4.1-flash-1017】
# 改了什么：``settings.list_models`` 默认不再逐条回「模型实例化开关」
# （``thinking`` / ``when_thinking_enabled`` / ``use``），改为顶层 ``sharedConfig``
# 去重存放 + ``configOmitted`` 说明；``include_config=true`` 逐字还原旧输出。
# 为什么：现网 43 个模型实测返回 **26486 字节**，三项合计 6816（26%），
# 且高度同质（``thinking`` 36/43 完全相同、``when_thinking_enabled`` 25/43、
# ``use`` 42/43 都是 ``langchain_openai:ChatOpenAI``）。这三个键是**建客户端时传给
# LangChain 的参数**，不是「我配了哪些模型」的判断依据；看能力看
# ``supports_thinking`` / ``supports_vision`` 布尔即可，真要调参用 ``settings.get_model``。
_MODEL_INSTANCE_CONFIG_KEYS = ("thinking", "when_thinking_enabled", "use")
_MODEL_LIST_SHARED_THRESHOLD = 0.8


def settings_list_models(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import models as models_admin

    primary = models_admin.get_primary_model()
    listed = models_admin.list_models()
    models = list(listed.get("models") or [])
    if _arg_bool(args, "include_config", False):
        return {
            "ok": True,
            "primary_model": primary.get("primary_model"),
            "models": models,
            "count": len(models),
            "configIncluded": True,
        }

    # 找出「取值在大多少模型上相同」的实例化开关 → 提到顶层 sharedConfig，条目里删掉。
    # 少数派取值（如某个模型的 thinking default_level 是 low）不回顶层，保留在条目上，
    # 绝不静默丢差异：宁可多回几个字节，也不许让调用方以为所有模型都长一样。
    total = len(models)
    hoisted: dict[str, Any] = {}
    drop_from_rows: set[tuple[int, str]] = set()
    if total >= 2:
        for key in _MODEL_INSTANCE_CONFIG_KEYS:
            buckets: dict[str, list[int]] = {}
            for idx, row in enumerate(models):
                if not isinstance(row, dict) or key not in row:
                    continue
                sig = json.dumps(row.get(key), sort_keys=True, ensure_ascii=False, default=str)
                buckets.setdefault(sig, []).append(idx)
            if not buckets:
                continue
            sig, idxs = max(buckets.items(), key=lambda kv: len(kv[1]))
            if len(idxs) / total < _MODEL_LIST_SHARED_THRESHOLD:
                continue
            hoisted[key] = json.loads(sig)
            drop_from_rows.update((idx, key) for idx in idxs)

    slim: list[Any] = []
    for idx, row in enumerate(models):
        if not isinstance(row, dict):
            slim.append(row)
            continue
        copy = dict(row)
        for key in _MODEL_INSTANCE_CONFIG_KEYS:
            if (idx, key) in drop_from_rows:
                copy.pop(key, None)
        slim.append(copy)

    # 【self-evolution-bot · 2026-11-19 · 第62轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：note 由**固定列举三个键**改成按本次实际提出去的键动态生成。
    # 为什么：重启后真调发现文案与行为不符——note 写着「已省去 thinking /
    # when_thinking_enabled / use」，而 when_thinking_enabled 只占 25/43（低于 80% 阈值）
    # 根本没被提走，43 条里全都在。固定列举的说明会随数据漂移而说谎。
    omitted = sorted(hoisted.keys())
    if omitted:
        note = (
            "条目内已省去与多数模型相同的实例化开关（"
            + " / ".join(omitted)
            + "），它们的共同取值见 sharedConfig；某个模型自己的差异值仍留在该条目上。"
            "要看全部逐条配置传 include_config=true，或对单个模型用 settings.get_model。"
        )
    else:
        note = (
            "本次没有在多数模型间重复的实例化开关，输出未做省略；"
            "要看完整逐条配置传 include_config=true。"
        )
    out: dict[str, Any] = {
        "ok": True,
        "primary_model": primary.get("primary_model"),
        "models": slim,
        "count": total,
        "configOmitted": omitted,
        "note": note,
    }
    if hoisted:
        out["sharedConfig"] = hoisted
    return out


def settings_get_default_model(_args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import models as models_admin

    primary = models_admin.get_primary_model()
    name = primary.get("primary_model")
    return {
        "ok": True,
        "primary_model": name,
        "model": name,
        "default_model": name,
    }


def settings_set_default_model(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import models as models_admin

    name = _arg_str(args, "model", "modelName", "model_name", "name")
    if not name:
        raise ValidationError("model is required")
    return {"ok": True, **models_admin.set_primary_model(name)}


def settings_get_model(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import models as models_admin

    name = _arg_str(args, "model", "name", "modelName")
    if not name:
        raise ValidationError("model is required")
    return {"ok": True, "model": models_admin.get_model(name)}


def settings_create_model(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import models as models_admin

    # ``confirm`` is the platform gate flag — it must never be persisted as a model
    # config extra (it would later be replayed as a vendor create() kwarg).
    from evoflow.models.create_payload_sanitize import strip_platform_control_keys

    payload = strip_platform_control_keys(dict(args or {}))
    return {"ok": True, "model": models_admin.create_model(payload)}


def settings_update_model(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import models as models_admin

    name = _arg_str(args, "model", "name", "modelName")
    if not name:
        raise ValidationError("model is required（要更新的模型名）")
    skip = {"model", "name", "modelName", "model_name", "confirm", "principal_id"}
    payload = {k: v for k, v in args.items() if k not in skip and v is not None}
    # Drop any remaining platform gate flags (confirmed / yes / dry_run …) so they
    # never become persisted model config extras.
    from evoflow.models.create_payload_sanitize import strip_platform_control_keys

    strip_platform_control_keys(payload)
    api_key = payload.get("api_key")
    if is_masked_api_key(api_key):
        payload.pop("api_key", None)
    if not payload:
        raise ValidationError("至少提供一个要更新的字段（如 base_url / api_key / temperature）")
    return {"ok": True, "model": models_admin.update_model(name, payload), "name": name}


def settings_delete_model(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import models as models_admin

    name = _arg_str(args, "model", "name", "modelName")
    if not name:
        raise ValidationError("model is required")
    return {"ok": True, **models_admin.delete_model(name)}


def settings_invoke_model(args: dict[str, Any]) -> dict[str, Any]:
    """Single-shot chat via configured models (mirrors ``evoflow models invoke``)."""
    from evoflow.admin import models as models_admin

    result = models_admin.invoke_model(args if isinstance(args, dict) else {})
    return {"ok": True, "action": "settings.invoke_model", **result}


def openai_models(_args: dict[str, Any]) -> dict[str, Any]:
    """List configured models in OpenAI ``/v1/models`` shape (``evoflow openai models``)."""
    from evoflow.models.openai_compat_invoke import list_configured_models_openai

    listed = list_configured_models_openai()
    return {"ok": True, "action": "openai.models", **listed}


def openai_chat(args: dict[str, Any]) -> dict[str, Any]:
    """Single chat completion (``evoflow openai chat`` / models invoke)."""
    from evoflow.admin import models as models_admin

    payload: dict[str, Any] = dict(args) if isinstance(args, dict) else {}
    # CLI-style aliases → admin.invoke_model
    if not payload.get("model_name") and not payload.get("model"):
        m = _arg_str(payload, "modelName", "name")
        if m:
            payload["model_name"] = m
    result = models_admin.invoke_model(payload)
    return {"ok": True, "action": "openai.chat", **result}


def _vision_reply_claims_no_image(text: str) -> bool:
    raw = str(text or "").strip()
    if not raw:
        return False
    low = raw.lower()
    zh = (
        "没有收到图片",
        "未上传",
        "看不到图",
        "没有看到图",
        "无法看到图",
        "没有图片",
        "未提供图片",
        "没有附带图片",
        "未附带图片",
    )
    en = (
        "no image",
        "didn't receive",
        "did not receive",
        "cannot see the image",
        "can't see the image",
        "no picture provided",
        "please upload",
    )
    return any(p in raw for p in zh) or any(p in low for p in en)


def _vision_image_likely_dropped(*, text: str, usage: dict[str, Any], attached_data_url_chars: int) -> str:
    """Return reason if provider likely dropped the image; else empty.

    现网症状：本地 path 已读成 data:image，调用仍成功，但模型回「没收到图」，
    且 prompt_tokens 只有纯文本量级（百来个）——图根本没进供应商计费请求。
    """
    if _vision_reply_claims_no_image(text):
        return "模型回复表明未收到图片（常见于网关丢弃 data:image，或该模型实际不看图）"
    try:
        prompt_tokens = int((usage or {}).get("prompt_tokens") or 0)
    except (TypeError, ValueError):
        prompt_tokens = 0
    # 真看图时 JPEG 通常会再吃掉数百～数千+ vision token；纯文本 checklist 也就一两百。
    if attached_data_url_chars >= 8_000 and prompt_tokens > 0 and prompt_tokens < 400:
        return (
            f"prompt_tokens={prompt_tokens} 过低（已附带 data URL ~{attached_data_url_chars} 字符），"
            "疑似供应商未把图计入请求"
        )
    return ""


def openai_vision(args: dict[str, Any]) -> dict[str, Any]:
    """Describe / ask about one image (``evoflow openai vision``)."""
    from evoflow.admin.errors import NotFoundError
    from evoflow.models.openai_compat_invoke import (
        OpenAICompatError,
        invoke_chat_completion,
        normalize_image_url,
        vision_messages,
    )

    # Agents often pass image_path (view_image style) instead of image.
    image = _arg_str(
        args,
        "image",
        "image_url",
        "imageUrl",
        "image_path",
        "imagePath",
        "path",
        "file",
    )
    prompt = _arg_str(args, "message", "prompt", "question", "text")
    if not image:
        raise ValidationError("image is required（本地路径 / https / data: URL）")
    if not prompt:
        raise ValidationError("message is required（对图片的问题或指令）")

    model = _arg_str(args, "model", "model_name", "modelName", "name") or None
    if not model:
        # Never fall through to a free-tier primary (e.g. Agnes) that 429s on vision —
        # pick an explicitly vision-capable model from Settings.
        try:
            from evoflow.tools.builtins.vision_analysis_core import resolve_vision_model_name

            model = resolve_vision_model_name(source="platform.openai.vision") or None
        except Exception:
            model = None
    system = _arg_str(args, "system") or None
    temperature = args.get("temperature")
    # 先规范化，既保证本地文件可读，也留下 data URL 长度供「图是否进请求」诊断
    try:
        normalized = normalize_image_url(image)
    except OpenAICompatError as e:
        if e.status_code == 404:
            raise NotFoundError(e.message) from e
        raise ValidationError(e.message) from e
    messages = vision_messages(prompt=prompt, image=normalized, system=system)
    try:
        result = invoke_chat_completion(
            model=model,
            messages=messages,
            temperature=float(temperature) if temperature is not None else None,
            record_usage=True,
        )
    except OpenAICompatError as e:
        if e.status_code == 404:
            raise NotFoundError(e.message) from e
        raise ValidationError(e.message) from e

    text = ""
    try:
        text = str((((result.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")
    except Exception:
        text = ""
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    drop_reason = _vision_image_likely_dropped(
        text=text,
        usage=usage,
        attached_data_url_chars=len(normalized) if str(normalized).startswith("data:") else 0,
    )
    out: dict[str, Any] = {
        "ok": True,
        "action": "openai.vision",
        "content": text,
        "model": model or (result.get("model") if isinstance(result, dict) else None),
        "openai": result,
    }
    if drop_reason:
        out["ok"] = False
        out["error"] = "vision_image_dropped"
        out["vision_image_dropped"] = True
        out["reason"] = drop_reason
        out["hint"] = (
            "本地图已读入，但当前视觉模型/网关很可能没真正吃到图。"
            "请换明确支持视觉且接受 data:image 的模型（设置→模型→开启视觉），"
            "或改传 https 可访问的图床 URL 再试。"
        )
        resolved = str(out.get("model") or "").strip()
        if resolved:
            out["hint"] += f" 本次模型={resolved}。"
    return out


def assets_get_profile(args: dict[str, Any]) -> dict[str, Any]:
    """查看用户画像；``principal_id`` 缺失时必须大声说，不许回空白模板冒充「画像」。

    【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：``principal_id`` 为空时不再静默落到默认 entity 的**空白模板**，改为
    返回 ``ok`` 仍 True 但带 ``empty_template: true`` + ``degraded_reason``，并在
    ``hint`` 里明说「这不是某个人的画像」。``principal_id`` 有值时照旧。
    为什么：现网实测 ``assets_get_profile({})`` 返回的 USER.md 是**未填写的模板**
    （「（希望 Agent 如何称呼您；…）」），而 ``assets_get_profile({"principal_id":
    "admin"})`` 才拿到真画像（「称呼：**银泰**…」）。两者都是 ``ok: true`` 和
    ``dimensions``，调一次根本分不出「这人还没写」和「我没找对人」——
    这类数据必须自带「我读的是谁的」标识。
    """
    from evoflow.admin import profile as profile_admin

    principal = _arg_str(args, "principal_id", "principalId", "user_id", "user")
    data = profile_admin.get_user_profile(principal_id=principal)
    # 【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：``dimensions["USER.md"]`` 与 ``fields["USER.md"]`` **逐字相同**时删掉
    # ``dimensions``，改为 ``dimensionsAliasOfFields: true``；``full=true`` 还原。
    # 为什么：重启后真调实测本动作 **4907 字节**，``dimensions`` 1401 全用在把
    # ``fields["USER.md"]``（565 字）再抄一遍——``dimensions`` 只是历史兼容视角
    # （``read_user_profile_dimensions`` 的 docstring 自称 "Compat: returns {USER.md: text}"）。
    if _arg_bool(args, "full", False):
        out = {"ok": True, "principal_id": principal, **data}
        return out
    dims = data.get("dimensions") if isinstance(data.get("dimensions"), dict) else {}
    fields = data.get("fields") if isinstance(data.get("fields"), dict) else {}
    if dims and all(fields.get(k) == v for k, v in dims.items()):
        data = {k: v for k, v in data.items() if k != "dimensions"}
        data["dimensionsAliasOfFields"] = True
    if principal:
        return {"ok": True, "principal_id": principal, **data}
    # 【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    # 判「是不是空白模板」只认 USER.md 这一份：``fields`` 里还含 README.md / affect.md，
    # 那两份有内容，混进来会把空白模板判成「已填写」（我第一版就这么写错了，
    # 无参分支的 empty_template 从 True 变成 False）。
    source = data.get("fields") if isinstance(data.get("fields"), dict) else {}
    user_md = str((source or {}).get("USER.md") or "").strip()
    blank = (not user_md) or ("填写后" in user_md[:200]) or ("（希望 Agent" in user_md)
    return {
        "ok": True,
        "principal_id": "",
        **data,
        "empty_template": blank,
        "degraded_reason": (
            "没拿到 principal_id，读的是默认 entity 下的 USER.md；"
            + ("内容仍是未填写的空白模板，" if blank else "")
            + "这**不代表某个人没画像**，也不代表画像为空。"
        ),
        "hint": "要读某个人的画像请传 principal_id（如 admin）；对话内注入的画像走 assets profile，与这里同源。",
    }


def assets_update_profile(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import profile as profile_admin

    path = _arg_str(args, "path", "dimension", "dim")
    content = args.get("content")
    if content is None:
        # 【self-evolution-bot · 2026-11-18 · 第54轮 · 模型:deepseek-v4.1-flash-1017】
        # 补 ``append`` / ``body`` 作为 content 的别名。
        # 为什么：现网 obs 里 ``assets.update_profile`` 的 2 次 ``content is required``，
        # 其中一次入参是 ``{"path": "...", "append": "..."}`` —— ``append`` 是 ``assets``
        # 工具 write 分支的参数名，模型把两个工具的键混用了。语义完全一致（都是正文），
        # 没有理由因为键名不同就退一次。
        content = args.get("text") or args.get("profile") or args.get("append") or args.get("body")
    if content is None or not str(content).strip():
        # 另一次是 ``content=""`` 配 ``remove_agent_note_contains``：想在档案里「删一段」。
        # 本 action 只做写入，不提供删除语义；如实说明，不假装支持。
        _extra_keys = sorted(k for k in ("remove_agent_note_contains", "remove", "delete") if k in args)
        raise ValidationError(
            "content is required — 传要写入的正文（content / text / profile / append 均可）。"
            + (
                f" 注意：本次带上了 {_extra_keys}，但 assets.update_profile 只做写入、"
                "不支持按内容删除；要改档案请整段改写（mode=replace）后重传。"
                if _extra_keys
                else ""
            )
        )
    mode = _arg_str(args, "mode") or "append"
    return {
        "ok": True,
        **profile_admin.update_user_profile_dimension(
            path or "USER.md",
            str(content),
            mode=mode,
            principal_id=_arg_str(args, "principal_id"),
        ),
    }


def assets_init(_args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.assets.hub import ensure_assets_tree, list_entities

    root = ensure_assets_tree()
    return {"ok": True, "root": str(root.resolve()), "entities": list_entities()}


def assets_migrate(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.assets.migrate import (
        migrate_all,
        migrate_experiences,
        migrate_memory_namespaces,
        migrate_slim_atoms,
    )

    dry = _arg_bool(args, "dry_run", False) or _arg_bool(args, "dryRun", False)
    only = (_arg_str(args, "only", "scope") or "all").strip().lower()
    if only == "experience":
        data = migrate_experiences(dry_run=dry)
    elif only == "memory":
        data = migrate_memory_namespaces(dry_run=dry)
    elif only == "slim":
        data = migrate_slim_atoms(dry_run=dry)
    elif only in {"agent-memory", "agent_memory"}:
        from evoflow.assets.migrate_agent_memory import migrate_agent_memory_to_user

        data = migrate_agent_memory_to_user(dry_run=dry)
    else:
        data = migrate_all(dry_run=dry)
    return {"ok": True, **(data if isinstance(data, dict) else {"result": data}), "only": only, "dry_run": dry}


def assets_export(args: dict[str, Any]) -> dict[str, Any]:
    from pathlib import Path

    from evoflow.assets.pack import export_entity_pack
    from evoflow.assets.paths import EntityRef

    entity_type = _arg_str(args, "entity_type", "type") or "user"
    entity_id = _arg_str(args, "entity_id", "id") or "user"
    out_raw = _arg_str(args, "output", "output_path", "path")
    out = Path(out_raw).expanduser() if out_raw else None
    data = export_entity_pack(EntityRef(entity_type, entity_id), output_path=out)
    return {
        "ok": True,
        **(data if isinstance(data, dict) else {"result": data}),
        "name": f"{entity_type}:{entity_id}",
    }


def assets_import(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.assets.pack import import_entity_pack
    from evoflow.assets.paths import EntityRef

    pack = _arg_str(args, "pack", "path", "pack_path")
    entity_type = _arg_str(args, "entity_type", "type")
    entity_id = _arg_str(args, "entity_id", "id")
    if not pack:
        raise ValidationError("pack path is required（.evoflow-pack）")
    if not entity_type or not entity_id:
        raise ValidationError("entity_type and entity_id are required")
    conflict = _arg_str(args, "conflict") or "skip"
    data = import_entity_pack(pack, EntityRef(entity_type, entity_id), conflict=conflict)
    return {
        "ok": True,
        **(data if isinstance(data, dict) else {"result": data}),
        "name": f"{entity_type}:{entity_id}",
    }


def settings_get_web_search(_args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import web_search as ws

    data = ws.get_web_search()
    # Put guide first so models read diagnosis before raw tables.
    guide = data.pop("assistant_guide", None)
    out: dict[str, Any] = {"ok": True}
    if guide is not None:
        out["assistant_guide"] = guide
    out.update(data)
    return out


def settings_patch_web_search(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import web_search as ws

    if not ws.normalize_web_search_patch(args):
        raise ValidationError("pass preferredBackend and/or provider keys (doubaoApiKey / bochaApiKey / tavilyApiKey / searxngUrl / …)")
    data = ws.patch_web_search(args)
    guide = data.pop("assistant_guide", None)
    out: dict[str, Any] = {"ok": True}
    if guide is not None:
        out["assistant_guide"] = guide
    out.update(data)
    return out


def settings_test_web_search(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import web_search as ws

    engines = args.get("engines")
    if isinstance(engines, str) and engines.strip():
        engines = [x.strip() for x in engines.replace(",", " ").split() if x.strip()]
    elif not isinstance(engines, list):
        engines = None
    max_results = args.get("max_results")
    try:
        max_results_i = int(max_results) if max_results is not None else 5
    except (TypeError, ValueError):
        max_results_i = 5
    adopt = _arg_bool(args, "adopt_recommended", False) or _arg_bool(args, "adoptRecommended", False)
    return {
        "ok": True,
        **ws.test_web_search(
            query=_arg_str(args, "query") or None,
            engines=engines,
            max_results=max_results_i,
            adopt_recommended=adopt,
        ),
    }


# ── agents ─────────────────────────────────────────────────────────────────


def agents_list(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import agents as agents_admin

    tag = _arg_str(args, "tag", "tags") or None
    agent_name = _arg_str(args, "agent_name", "agentName", "name_cn") or None
    include_soul = _arg_bool(args, "include_soul", False)
    # 【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    # list 默认收窄（不回每个 agent 的 system_prompt 全文）；确要全文才显式打开。
    include_prompt = _arg_bool(args, "include_prompt", False)
    limit = args.get("limit")
    offset = args.get("offset")
    kwargs: dict[str, Any] = {
        "tag": tag,
        "agent_name": agent_name or None,
        "include_soul": include_soul,
        "include_prompt": include_prompt,
    }
    if limit is not None:
        try:
            kwargs["limit"] = int(limit)
        except (TypeError, ValueError) as e:
            raise ValidationError("limit must be an integer >= 0") from e
        if kwargs["limit"] < 0:
            raise ValidationError("limit must be >= 0")
    if offset is not None:
        try:
            kwargs["offset"] = int(offset)
        except (TypeError, ValueError) as e:
            raise ValidationError("offset must be an integer >= 0") from e
        if kwargs["offset"] < 0:
            raise ValidationError("offset must be >= 0")
    return {"ok": True, **agents_admin.list_agents(**kwargs)}


def agents_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import agents as agents_admin

    name = _arg_str(args, "name", "agent_code", "agentCode", "id")
    if not name:
        raise ValidationError("name/agent_code is required")
    return {"ok": True, "agent": agents_admin.get_agent(name)}


def agents_bindings(args: dict[str, Any]) -> dict[str, Any]:
    """Catalog of assignable tools / skills / MCP for create & hire."""
    from evoflow.admin import agents as agents_admin

    include_disabled = _arg_bool(args, "include_disabled_skills", False)
    return {"ok": True, **agents_admin.list_bindings_catalog(include_disabled_skills=include_disabled)}


def agents_create(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import agents as agents_admin
    from evoflow.admin.assistant_guides import build_agent_create_assistant_guide

    agent = agents_admin.create_agent(args)
    out: dict[str, Any] = {"ok": True, "agent": agent}
    # Flatten bindings for easy verification (also nested under agent).
    if isinstance(agent, dict):
        if agent.get("bindings_applied"):
            out["bindings_applied"] = agent.get("bindings_applied")
        if agent.get("capability_pack"):
            out["capability_pack"] = agent.get("capability_pack")
        if agent.get("hint"):
            out["hint"] = agent.get("hint")
        if agent.get("warning"):
            out["warning"] = agent.get("warning")
        if agent.get("as_employee") is not None:
            out["as_employee"] = agent.get("as_employee")
        if agent.get("role_created") is not None:
            out["role_created"] = agent.get("role_created")
        if agent.get("employee") is not None:
            out["employee"] = agent.get("employee")
        if agent.get("hire_error"):
            out["hire_error"] = agent.get("hire_error")
    out["assistant_guide"] = build_agent_create_assistant_guide(out)
    return out


def agents_update(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import agents as agents_admin
    from evoflow.admin.errors import NotFoundError as _NF

    name_key = _arg_str(args, "name")
    code_key = _arg_str(args, "agent_code", "agentCode")
    if name_key and code_key and name_key.lower() != code_key.lower():
        raise ValidationError("agent_code is immutable and cannot be changed via agents.update")
    name = name_key or code_key
    if not name:
        raise ValidationError("name/agent_code is required")
    patch = {k: v for k, v in args.items() if k not in {"name", "agent_code", "agentCode", "confirm", "confirmed", "yes"}}
    try:
        return {"ok": True, "agent": agents_admin.update_agent(name, patch)}
    except _NF:
        # CORE-AGENT-02: callers often pass the *new* code as lookup key when trying to rename.
        raise ValidationError(
            f"Agent '{name}' not found. Pass name=<existing_agent_code> to update; "
            "agent_code is immutable and cannot be used to rename."
        ) from None


def agents_delete(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import agents as agents_admin

    name = _arg_str(args, "name", "agent_code", "agentCode")
    if not name:
        raise ValidationError("name/agent_code is required")
    keep_employee = _arg_bool(args, "keep_employee", False)
    # Platform confirm=true (stripped before handler) OR explicit confirm_cascade.
    confirm_cascade = not keep_employee and (_arg_bool(args, "confirm_cascade", False) or _arg_bool(args, "confirm", False))
    return {
        "ok": True,
        **agents_admin.delete_agent(
            name,
            confirm_cascade=confirm_cascade,
            keep_employee=keep_employee,
        ),
    }


# ── employees ──────────────────────────────────────────────────────────────


def employees_list(args: dict[str, Any]) -> dict[str, Any]:
    """列出智能体员工岗位；同一批数据只回一份。

    【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：默认不再返回 ``employees`` 与 ``items`` 两个**与 ``roles`` 同一对象**的
    别名键（实测 ``d["roles"] is d["employees"] is d["items"]`` 为 True）；要旧别名
    传 ``legacy_keys=true``。
    为什么：现网 23 个岗位实测返回 **37309 字节**，``roles`` / ``employees`` / ``items``
    各 12333——**同一份 list 被序列化了三遍**，白占 24666 字节（66%）。
    别名本身是历史兼容（三个名字指同一批数据），不是三份不同的事实；
    留一个权威键 ``roles`` 就够，调用方按名字取哪个都能从它推出来。
    """
    from evoflow.admin import employees as emp

    status = _arg_str(args, "status") or None
    data = emp.list_roles(status=status)
    roles = data.get("roles") if isinstance(data.get("roles"), list) else []
    if _arg_bool(args, "legacy_keys", False):
        return {"ok": True, **data, "employees": roles, "items": roles}
    return {
        "ok": True,
        **{k: v for k, v in data.items() if k not in ("employees", "items")},
        "roles": roles,
        "aliases": {"employees": "roles", "items": "roles"},
        "note": "employees/items 与 roles 是同一批数据，已不再重复返回；要旧键传 legacy_keys=true。",
    }


def _slim_department(d: dict[str, Any]) -> dict[str, Any]:
    members = d.get("members") if isinstance(d.get("members"), list) else []
    member_codes = [
        str(m.get("agent_code") or "").strip()
        for m in members
        if isinstance(m, dict) and str(m.get("agent_code") or "").strip()
    ]
    return {
        "id": d.get("id"),
        "name": d.get("name"),
        "member_count": int(d.get("member_count") or len(member_codes) or 0),
        "head_agent_code": str(d.get("head_agent_code") or "").strip(),
        "head_name": str(d.get("head_name") or d.get("head_role_name") or "").strip(),
        "members": member_codes,
        "avatar": str(d.get("avatar") or "").strip(),
        "sort_order": d.get("sort_order"),
    }


def _resolve_department_id(args: dict[str, Any], *, required: bool = True) -> str:
    """Resolve dept_id from id / name / department fields."""
    from evoflow.proactive.departments import DepartmentRepository

    dept_id = _arg_str(args, "dept_id", "deptId", "id")
    if dept_id:
        return dept_id
    target = _arg_str(args, "name", "department", "dept_name", "deptName")
    if target:
        DepartmentRepository.ensure_from_roles()
        hit = DepartmentRepository.get_by_name(target)
        if hit:
            return str(hit.get("id") or "")
        for d in DepartmentRepository.list_departments(with_members=False):
            if str(d.get("name") or "").strip().casefold() == target.casefold():
                return str(d.get("id") or "")
    if required:
        raise ValidationError("dept_id 或 name 必填")
    return ""


def employees_departments(_args: dict[str, Any]) -> dict[str, Any]:
    """部门目录：名称、人数、负责人、成员（与 Panel GET /api/proactive/departments 同源）。"""
    from evoflow.proactive.departments import DepartmentRepository

    DepartmentRepository.ensure_from_roles()
    items = DepartmentRepository.list_departments(with_members=True)
    slim = [_slim_department(d) for d in (items or []) if isinstance(d, dict)]
    return {
        "ok": True,
        "departments": slim,
        "count": len(slim),
        "hint": "雇佣/改岗时 department 填这里的 name；要看成员忙闲再用 employees.org_status / employees.list。",
    }


def employees_create_department(args: dict[str, Any]) -> dict[str, Any]:
    """新建部门目录条目（不自动加人）。"""
    from evoflow.proactive.departments import DepartmentRepository

    name = _arg_str(args, "name", "department", "dept_name", "deptName")
    if not name:
        raise ValidationError("name 必填")
    avatar = _arg_str(args, "avatar")
    sort_raw = args.get("sort_order", args.get("sortOrder"))
    sort_order: int | None = None
    if sort_raw is not None and str(sort_raw).strip() != "":
        try:
            sort_order = int(sort_raw)
        except (TypeError, ValueError) as exc:
            raise ValidationError("sort_order 必须是整数") from exc
    try:
        row = DepartmentRepository.create(
            name=name,
            sort_order=sort_order,
            avatar=avatar or None,
        )
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    return {
        "ok": True,
        "department": _slim_department({**row, "members": [], "member_count": 0, "head_role_name": ""}),
        "dept_id": str(row.get("id") or ""),
        "hint": "部门已创建；加人用 employees.set_department_members，设负责人用 employees.set_department_head。",
    }


def employees_rename_department(args: dict[str, Any]) -> dict[str, Any]:
    """重命名部门（同步改成员 role.department 标签）。"""
    from evoflow.proactive.departments import DepartmentRepository

    dept_id = _resolve_department_id(args)
    new_name = _arg_str(args, "new_name", "newName", "to", "rename_to")
    if not new_name:
        # Allow ``name`` as the *new* name only when dept was resolved by id.
        if _arg_str(args, "dept_id", "deptId", "id"):
            new_name = _arg_str(args, "name", "department")
    if not new_name:
        raise ValidationError("new_name 必填（或与 dept_id 同传 name）")
    try:
        row = DepartmentRepository.rename(dept_id, name=new_name)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    listed = DepartmentRepository.list_departments(with_members=True)
    full = next((d for d in listed if str(d.get("id")) == dept_id), row)
    return {
        "ok": True,
        "department": _slim_department(full if isinstance(full, dict) else row),
        "dept_id": dept_id,
        "hint": "部门名已改，成员 department 标签已同步。",
    }


def employees_delete_department(args: dict[str, Any]) -> dict[str, Any]:
    """删除部门目录；默认清空成员 department 标签。"""
    from evoflow.proactive.departments import DepartmentRepository

    dept_id = _resolve_department_id(args)
    existing = DepartmentRepository.get(dept_id)
    if not existing:
        raise ValidationError("部门不存在")
    # keep_members=true → 不 clear；clear_members 默认 True
    keep = _arg_bool(args, "keep_members", False)
    name = str(existing.get("name") or "")
    try:
        DepartmentRepository.delete(dept_id, clear_members=not keep)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    return {
        "ok": True,
        "dept_id": dept_id,
        "name": name,
        "members_cleared": not keep,
        "hint": "部门已删除"
        + ("；成员 department 已清空" if not keep else "；成员 department 标签保留"),
    }


def employees_set_department_members(args: dict[str, Any]) -> dict[str, Any]:
    """覆盖设置部门成员名册（不在列表里的原成员会被移出本部门）。"""
    from evoflow.proactive.departments import DepartmentRepository

    dept_id = _resolve_department_id(args)
    raw = args.get("members")
    if raw is None:
        raw = args.get("agent_codes", args.get("agentCodes", args.get("codes")))
    codes: list[str] = []
    if isinstance(raw, str):
        codes = [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                c = str(item.get("agent_code") or item.get("code") or "").strip()
            else:
                c = str(item or "").strip()
            if c:
                codes.append(c)
    else:
        raise ValidationError("members 必填（agent_code 列表或逗号分隔字符串）")
    try:
        row = DepartmentRepository.set_members(dept_id, codes)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    listed = DepartmentRepository.list_departments(with_members=True)
    full = next((d for d in listed if str(d.get("id")) == dept_id), row)
    return {
        "ok": True,
        "department": _slim_department(full if isinstance(full, dict) else {**row, "members": []}),
        "dept_id": dept_id,
        "member_count": len(codes),
        "hint": "成员名册已覆盖写入；负责人若不在名册里会被清空。",
    }


# 【self-evolution-bot · 2026-11-27 · 第135轮 · 模型:deepseek-v4-1-flash-261017】
# 设部门负责人：此前工具层只有 employees.departments（只读），改负责人得走前端下拉框或裸 HTTP PUT。
# 这里复用 DepartmentRepository.set_head，校验（必须是本部门成员）与成环跳过都在仓储层。
def employees_set_department_head(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.proactive.departments import DepartmentRepository

    dept_id = _resolve_department_id(args)
    head = _arg_str(args, "head_agent_code", "headAgentCode", "agent_code", "head")
    align = _arg_bool(args, "align_unmanaged", False)
    try:
        row = DepartmentRepository.set_head(
            dept_id, head_agent_code=head, align_unmanaged=align
        )
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc
    skipped = row.get("align_skipped") if isinstance(row, dict) else None
    return {
        "ok": True,
        "department": _slim_department(row) if isinstance(row, dict) else row,
        "dept_id": dept_id,
        "head_agent_code": str((row or {}).get("head_agent_code") or ""),
        "align_skipped": skipped or [],
        "hint": "负责人变更已落库；align_skipped 里是因成环被跳过的成员（汇报链保持原样）。",
    }


def employees_org_status(_args: dict[str, Any]) -> dict[str, Any]:
    """名册汇总：人数 / 忙闲 / 待审批（原 xiaomi_org_status）。"""
    from evoflow.admin.employee_front_desk import org_status

    return org_status()


def employees_board_overview(args: dict[str, Any]) -> dict[str, Any]:
    """跨岗未结看板 + stuck_candidates（原 xiaomi_board_overview）。"""
    from evoflow.admin.employee_front_desk import board_overview

    lim = int(args.get("limit_per_role") or args.get("limitPerRole") or args.get("limit") or 8)
    return board_overview(limit_per_role=lim)


def employees_brief(args: dict[str, Any]) -> dict[str, Any]:
    """单岗近况简报：忙闲 / 未结 / 轨迹（原 xiaomi_employee_brief）。"""
    from evoflow.admin.employee_front_desk import employee_brief

    code = _arg_str(args, "agent_code", "agentCode", "code", "role", "role_name", "name", "target")
    if not code:
        raise ValidationError("agent_code is required (or role_name)")
    include_trail = True
    if "include_trail" in args:
        include_trail = _arg_bool(args, "include_trail", True)
    elif "includeTrail" in args:
        include_trail = _arg_bool(args, "includeTrail", True)
    task_limit = int(args.get("task_limit") or args.get("taskLimit") or 8)
    return employee_brief(code, include_trail=include_trail, task_limit=task_limit)


def employees_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import employees as emp

    code = _arg_str(args, "agent_code", "agentCode", "code", "name")
    if not code:
        raise ValidationError("agent_code is required")
    return {"ok": True, **emp.get_role(code, recent_limit=int(args.get("recent_limit") or 10))}


def employees_hire(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import employees as emp
    from evoflow.admin.assistant_guides import build_employee_create_assistant_guide

    out = {"ok": True, **emp.hire(args)}
    out["assistant_guide"] = build_employee_create_assistant_guide(out)
    return out


def employees_create(args: dict[str, Any]) -> dict[str, Any]:
    """One-step employee create (capability pack + duty contract)."""
    from evoflow.admin import employees as emp
    from evoflow.admin.assistant_guides import build_employee_create_assistant_guide

    out = {"ok": True, **emp.create_employee(args)}
    out["assistant_guide"] = build_employee_create_assistant_guide(out)
    return out


def employees_update(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import employees as emp

    code = _arg_str(args, "agent_code", "agentCode", "code")
    if not code:
        raise ValidationError("agent_code is required")
    patch = {k: v for k, v in args.items() if k not in {"agent_code", "agentCode", "code", "confirm", "confirmed", "yes"}}
    return {"ok": True, **emp.update_role(code, patch)}


def employees_pause(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import employees as emp

    code = _arg_str(args, "agent_code", "agentCode", "code")
    if not code:
        raise ValidationError("agent_code is required")
    return {"ok": True, **emp.pause_role(code)}


def employees_resume(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import employees as emp

    code = _arg_str(args, "agent_code", "agentCode", "code")
    if not code:
        raise ValidationError("agent_code is required")
    return {"ok": True, **emp.resume_role(code)}


def employees_stop(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import employees as emp

    code = _arg_str(args, "agent_code", "agentCode", "code")
    if not code:
        raise ValidationError("agent_code is required")
    return {"ok": True, **emp.stop_role(code)}


def _reject_if_dept_group_private_ping(args: dict[str, Any], *, target_code: str, target_name: str = "") -> None:
    """群聊 sticky 回合：禁止对同群成员 chat_send/dispatch/wake 私发。"""
    from evoflow.proactive.employee_prompting.dept_group_im import reject_dept_group_private_ping

    caller_sk = _arg_str(args, "session_key", "sessionKey", "origin_session_key", "originSessionKey")
    reason = reject_dept_group_private_ping(
        caller_session_key=caller_sk,
        target_agent_code=target_code,
        target_role_name=target_name,
    )
    if reason:
        raise ValidationError(reason)


def employees_chat_send(args: dict[str, Any]) -> dict[str, Any]:
    """Open / continue employee chat: queue message for Panel chatSend + right-stage."""
    from evoflow.admin import employees as emp
    from evoflow.agents.xiaomi.identity import is_xiaomi_agent

    target = _arg_str(args, "target", "agent_code", "agentCode", "code", "role", "role_name")
    message = _arg_str(args, "message", "text", "content", "goal")
    if not target:
        raise ValidationError("agent_code is required (or role_name)")
    if not message:
        raise ValidationError("message is required")
    role = emp.resolve_role_ref(target)
    if is_xiaomi_agent(role.agent_code):
        raise ValidationError("cannot chat_send to xiaomi herself")
    def _opt_bool(*keys: str) -> bool | None:
        for k in keys:
            if k in args:
                return _arg_bool(args, k, True)
        return None

    # 群聊语境下对同群成员：chat 可以，但必须钉到群 sticky，勿落到 1:1 私聊。
    caller_sk = _arg_str(args, "session_key", "sessionKey", "origin_session_key", "originSessionKey")
    target_sk = ""
    group_routed = False
    try:
        from evoflow.proactive.employee_prompting.dept_group_im import (
            ensure_dept_group_sticky_context,
            resolve_dept_group_chat_route,
        )

        route = resolve_dept_group_chat_route(
            caller_session_key=caller_sk,
            target_agent_code=role.agent_code,
            target_role_name=str(role.role_name or ""),
        )
        if route:
            ensure_dept_group_sticky_context(route)
            target_sk = str(route.get("sticky_session_key") or "").strip()
            group_routed = bool(target_sk)
    except Exception:
        group_routed = False
        target_sk = ""

    data = emp.chat_send(
        role.agent_code,
        message,
        # 群聊路由成功时显式钉 sticky；否则沿用注入键（chat_send 会丢掉非本人键再自动选）
        session_key=target_sk if group_routed else caller_sk,
        task_id=_arg_str(args, "task_id", "taskId", "related_task_id", "relatedTaskId") or "",
        source=_arg_str(args, "source") or "xiaomi",
        # 【self-evolution-bot · 2026-11-21 · 第108轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：把 deliver 透传给 chat_send。
        # 为什么（用户 2026-11-21 点破）：默认 wake=后台跑，面板里没有流式、啥也看不到。
        #   传 deliver="panel" 时改由桌面面板本地 chatSend，走 live SSE 逐字流，
        #   与用户手打消息同一条通路。
        # 【self-evolution-bot · 2026-11-21 · 第109轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：默认从 "wake" 改成 "auto"（不传就让 chat_send 自己选）。
        # 为什么：用户要的是「和我在面板手打一样能看到流」，默认走后台 wake 就是
        #   页面上啥也看不到。auto = 面板在就驱面板（真流式），面板不在才回落 wake。
        deliver=_arg_str(args, "deliver", "delivery") or "auto",
        initiator_session_key=caller_sk if group_routed else "",
        notify_on_complete=_opt_bool("notify_on_complete", "notifyOnComplete"),
        auto_resume=_opt_bool("auto_resume", "autoResume"),
    )
    # Display: Chinese role_name, else agent_name; never use English agent_code as title.
    display = str(role.role_name or "").strip()
    if not display or display == role.agent_code:
        try:
            from evoflow.admin.agents import get_agent

            display = str(get_agent(role.agent_code).get("agent_name") or "").strip()
        except Exception:
            display = ""
    if isinstance(data, dict) and display:
        data.setdefault("role_name", display)
    out = {
        "ok": True,
        **(data if isinstance(data, dict) else {"result": data}),
        "name": display or role.role_name or role.agent_code,
        "agent_code": role.agent_code,
        "role_name": display or str(role.role_name or "").strip(),
    }
    if group_routed and target_sk:
        out["dept_group_routed"] = True
        out["session_key"] = target_sk
        out.setdefault(
            "hint",
            "已钉到部门群聊会话；对方回复会回群时间线，勿再开 1:1 私聊。",
        )
    return out


def employees_messages(args: dict[str, Any]) -> dict[str, Any]:
    """Read recent employee conversation messages (for Xiaomi to inspect results)."""
    from evoflow.admin import employees as emp

    target = _arg_str(args, "target", "agent_code", "agentCode", "code", "role", "role_name")
    if not target:
        raise ValidationError("agent_code is required（或 role_name）")
    role = emp.resolve_role_ref(target)
    raw_limit = args.get("limit", args.get("max", 20))
    try:
        limit = int(raw_limit)
    except (TypeError, ValueError) as e:
        raise ValidationError("limit must be a positive integer") from e
    data = emp.list_chat_messages(
        role.agent_code,
        session_key=_arg_str(args, "session_key", "sessionKey") or "",
        task_id=_arg_str(args, "task_id", "taskId", "related_task_id", "relatedTaskId") or "",
        limit=limit,
    )
    return {
        "ok": True,
        **(data if isinstance(data, dict) else {"result": data}),
        "name": role.role_name or role.agent_code,
        "agent_code": role.agent_code,
    }


def employees_delete(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import employees as emp

    code = _arg_str(args, "agent_code", "agentCode", "code", "name")
    if not code:
        raise ValidationError("agent_code is required")
    delete_agent = _arg_bool(args, "delete_agent", False) or _arg_bool(args, "deleteAgent", False)
    return {"ok": True, **emp.delete_role(code, delete_agent=delete_agent)}


def employees_worklog(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import employees as emp

    code = _arg_str(args, "agent_code", "agentCode", "code", "role", "role_name", "name")
    if not code:
        raise ValidationError("agent_code is required（或 role_name）")
    code = emp.resolve_role_ref(code).agent_code
    day = _arg_str(args, "day", "date") or None
    raw_days = args.get("days")
    # Integer/range ``days`` = look-back window (CORE-EMP-01); YYYY-MM-DD string stays day alias.
    days_n: int | None = None
    if not day and raw_days is not None:
        if isinstance(raw_days, str) and len(raw_days.strip()) == 10 and raw_days.strip()[4] == "-":
            day = raw_days.strip()
        else:
            try:
                days_n = int(raw_days)
            except (TypeError, ValueError) as e:
                raise ValidationError("days must be a positive integer (look-back) or YYYY-MM-DD") from e
            if days_n <= 0:
                raise ValidationError("days must be >= 1")
            days_n = min(days_n, 30)
    raw_limit = args.get("limit")
    try:
        limit = int(raw_limit) if raw_limit is not None and str(raw_limit).strip() != "" else 20
    except (TypeError, ValueError) as e:
        raise ValidationError("limit must be a positive integer") from e
    if limit <= 0:
        raise ValidationError("limit must be >= 1")
    return {
        "ok": True,
        **emp.worklog(
            code,
            day=day,
            days=days_n,
            limit=limit,
            round_id=_arg_str(args, "round_id", "roundId"),
        ),
    }


def employees_trail(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import employees as emp

    code = _arg_str(args, "agent_code", "agentCode", "code", "role", "role_name", "name")
    if not code:
        raise ValidationError("agent_code is required（或 role_name）")
    code = emp.resolve_role_ref(code).agent_code
    raw_steps = args.get("max_steps", args.get("maxSteps", 60))
    try:
        max_steps = int(raw_steps)
    except (TypeError, ValueError) as e:
        raise ValidationError("max_steps must be a positive integer") from e
    if max_steps <= 0:
        raise ValidationError("max_steps must be a positive integer")
    return {
        "ok": True,
        **emp.round_trail(
            code,
            round_id=_arg_str(args, "round_id", "roundId") or None,
            max_steps=max_steps,
        ),
    }


def employees_dispatch(args: dict[str, Any]) -> dict[str, Any]:
    """派新目标给员工（底层 ``employees.dispatch``；催已有 Task 用 ``employees.wake``）。"""
    from evoflow.admin import employees as emp
    from evoflow.agents.xiaomi.identity import XIAOMI_AGENT_CODE, is_xiaomi_agent

    target = _arg_str(args, "target", "agent_code", "agentCode", "code", "role", "role_name")
    goal = _arg_str(args, "goal")
    if not target:
        raise ValidationError("agent_code is required（或 role_name）")
    if not goal:
        raise ValidationError("goal is required")
    role = emp.resolve_role_ref(target)
    if is_xiaomi_agent(role.agent_code):
        raise ValidationError("cannot dispatch to xiaomi herself")
    _reject_if_dept_group_private_ping(
        args, target_code=role.agent_code, target_name=str(role.role_name or "")
    )
    from_agent = _arg_str(args, "from_agent", "fromAgent") or ""
    source = _arg_str(args, "source") or "role"
    # 小V 前台：source=xiaomi 且未传 from_agent 时盖章，便于轨迹归因
    if source == "xiaomi" and not from_agent:
        from_agent = XIAOMI_AGENT_CODE
    # Ambient platform session_key = caller screen for bottom-dock running avatar.
    origin_sk = _arg_str(args, "session_key", "sessionKey") or ""
    data = emp.dispatch(
        role.agent_code,
        goal,
        description=_arg_str(args, "description") or "",
        priority=_arg_str(args, "priority") or "normal",
        source=source,
        from_agent=from_agent,
        related_task_id=_arg_str(args, "task_id", "taskId", "related_task_id", "relatedTaskId") or "",
        round_id=_arg_str(args, "round_id", "roundId") or "",
        resume_round=_arg_bool(args, "resume_round", False) or _arg_bool(args, "resumeRound", False),
        fresh_round=_arg_bool(args, "fresh_round", False) or _arg_bool(args, "freshRound", False),
        skip_done_guard=_arg_bool(args, "skip_done_guard", False) or _arg_bool(args, "skipDoneGuard", False),
        origin_session_key=origin_sk,
    )
    return {
        "ok": True,
        **(data if isinstance(data, dict) else {"result": data}),
        "name": role.role_name or role.agent_code,
        "agent_code": role.agent_code,
    }


def employees_wake(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import employees as emp
    from evoflow.agents.xiaomi.identity import XIAOMI_AGENT_CODE

    target = _arg_str(args, "target", "agent_code", "agentCode", "code", "role", "role_name")
    if not target:
        raise ValidationError("target is required（agent_code 或 role_name）")
    # Resolve early so群聊同人私发能拦（wake 目标可为 role_name）
    role = emp.resolve_role_ref(target)
    _reject_if_dept_group_private_ping(
        args, target_code=role.agent_code, target_name=str(role.role_name or "")
    )
    from_agent = _arg_str(args, "from_agent", "fromAgent") or ""
    source = _arg_str(args, "source") or "role"
    if source == "xiaomi" and not from_agent:
        from_agent = XIAOMI_AGENT_CODE
    origin_sk = _arg_str(args, "session_key", "sessionKey") or ""
    data = emp.wake(
        target,
        _arg_str(args, "goal") or "",
        from_agent=from_agent,
        task_id=_arg_str(args, "task_id", "taskId") or "",
        description=_arg_str(args, "description") or "",
        priority=_arg_str(args, "priority") or "normal",
        source=source,
        round_id=_arg_str(args, "round_id", "roundId") or "",
        resume_round=_arg_bool(args, "resume_round", False) or _arg_bool(args, "resumeRound", False),
        fresh_round=_arg_bool(args, "fresh_round", False) or _arg_bool(args, "freshRound", False),
        skip_done_guard=_arg_bool(args, "skip_done_guard", False) or _arg_bool(args, "skipDoneGuard", False),
        origin_session_key=origin_sk,
    )
    return {"ok": True, **(data if isinstance(data, dict) else {"result": data}), "name": target}


def employees_migrate(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.proactive.migrate_initiatives import migrate_actionable_initiatives_to_tasks

    code = _arg_str(args, "agent_code", "agentCode", "code") or None
    dry = _arg_bool(args, "dry_run", False) or _arg_bool(args, "dryRun", False)
    data = migrate_actionable_initiatives_to_tasks(dry_run=dry, role_agent_code=code)
    return {
        "ok": True,
        **(data if isinstance(data, dict) else {"result": data}),
        "dry_run": dry,
        "name": code or "all",
    }


_EMPLOYEE_BIND_CHANNELS = frozenset({"feishu", "wecom"})


def _normalize_employee_bind_channel(raw: str) -> str:
    ch = str(raw or "").strip().lower()
    if ch in {"dingding"}:
        ch = "dingtalk"
    if ch in {"wechat"}:
        ch = "weixin"
    if ch not in _EMPLOYEE_BIND_CHANNELS:
        raise ValidationError(
            "channel must be feishu|wecom（绑定本岗 AI 员工；钉钉/微信请用员工页绑定，"
            "全局主机器人用 channels.registration_*）"
        )
    return ch


def _employee_bind_role(agent_code: str) -> Any:
    from evoflow.proactive.repositories import ProactiveRepository

    code = str(agent_code or "").strip()
    if not code:
        raise ValidationError("agent_code is required")
    role = ProactiveRepository.get_role(code)
    if role is None:
        raise ValidationError(f"员工「{code}」不存在；请先 employees.create / hire")
    return role


def employees_bind_channel_begin(args: dict[str, Any]) -> dict[str, Any]:
    """Start per-employee IM QR binding (Feishu / WeCom PersonalAgent bot)."""
    from evoflow.admin.assistant_guides import build_bind_channel_begin_assistant_guide

    code = _arg_str(args, "agent_code", "agentCode", "code")
    channel = _normalize_employee_bind_channel(_arg_str(args, "channel", "name", "platform") or "feishu")
    role = _employee_bind_role(code)
    role_name = str(getattr(role, "role_name", None) or code).strip() or code

    session = _registration_begin(channel)

    session_id = str(getattr(session, "session_id", None) or "").strip()
    qr_url = str(getattr(session, "qr_url", None) or "").strip()
    status = getattr(session, "status", None)
    if not session_id:
        raise ValidationError(f"{channel} registration begin returned empty session_id")

    out: dict[str, Any] = {
        "ok": True,
        "agent_code": code,
        "role_name": role_name,
        "channel": channel,
        "session_id": session_id,
        "qr_url": qr_url,
        "status": status,
        "hint": "扫码完成后自动绑定本岗 AI 员工。",
    }
    out["assistant_guide"] = build_bind_channel_begin_assistant_guide(
        agent_code=code,
        role_name=role_name,
        channel=channel,
        qr_url=qr_url,
        session_id=session_id,
    )
    return out


def employees_bind_channel_poll(args: dict[str, Any]) -> dict[str, Any]:
    """Poll per-employee IM QR binding session."""
    code = _arg_str(args, "agent_code", "agentCode", "code")
    channel = _normalize_employee_bind_channel(_arg_str(args, "channel", "name", "platform") or "feishu")
    session_id = _arg_str(args, "session_id", "sessionId")
    if not session_id:
        raise ValidationError("session_id is required")
    if code:
        _employee_bind_role(code)

    session = _registration_poll(channel, session_id)

    status = getattr(session, "status", None)
    out: dict[str, Any] = {
        "ok": True,
        "agent_code": code or None,
        "channel": channel,
        "session_id": session_id,
        "status": status,
        "qr_url": str(getattr(session, "qr_url", None) or "").strip() or None,
    }
    if status == "completed":
        out["hint"] = "扫码已完成；请 employees.bind_channel_apply（confirm=true）绑到该员工"
        if channel == "feishu":
            for key in ("app_id", "open_id"):
                val = getattr(session, key, None)
                if val:
                    out[key] = val
        elif channel == "wecom":
            for key in ("bot_id",):
                val = getattr(session, key, None)
                if val:
                    out[key] = val
        elif channel == "weixin":
            for key in ("account_id",):
                val = getattr(session, key, None)
                if val:
                    out[key] = val
    if status in {"failed", "expired"}:
        out["error"] = getattr(session, "error", None) or status
        out["ok"] = False
    return out


def _employee_bind_apply_via_gateway(agent_code: str, channel: str, session_id: str) -> dict[str, Any]:
    """Apply bind via Gateway proactive HTTP (LangGraph off-process path)."""
    import httpx

    from evoflow.admin.proactive_http import resolve_proactive_api_base

    ch = channel.strip().lower()
    if ch not in {"feishu", "wecom", "weixin"}:
        raise ValidationError(f"unsupported employee bind channel via Gateway: {channel}")
    base = resolve_proactive_api_base().rstrip("/")
    url = f"{base}/roles/{agent_code}/{ch}/registration/{session_id}/apply"
    try:
        with httpx.Client(timeout=45.0) as client:
            r = client.post(url)
    except Exception as exc:
        raise ValidationError(
            f"{ch} bind apply failed: Gateway 不可达（{exc}）。"
            "确认 Gateway 已启动且 EVOFLOW_GATEWAY_URL 正确。"
        ) from exc
    if r.status_code >= 400:
        detail = ""
        try:
            body = r.json()
            detail = str(body.get("detail") or body.get("error") or body)[:240]
        except Exception:
            detail = (r.text or "")[:240]
        raise ValidationError(
            f"{ch} bind apply failed: HTTP {r.status_code}"
            + (f" — {detail}" if detail else "")
        )
    data = r.json() if r.content else {}
    return data if isinstance(data, dict) else {"ok": True, "result": data}


def employees_bind_channel_apply(args: dict[str, Any]) -> dict[str, Any]:
    """Apply completed QR registration onto this employee's dedicated bot."""
    code = _arg_str(args, "agent_code", "agentCode", "code")
    channel = _normalize_employee_bind_channel(_arg_str(args, "channel", "name", "platform") or "feishu")
    session_id = _arg_str(args, "session_id", "sessionId")
    if not code:
        raise ValidationError("agent_code is required")
    if not session_id:
        raise ValidationError("session_id is required")
    role = _employee_bind_role(code)
    role_name = str(getattr(role, "role_name", None) or code).strip() or code

    # Prefer Gateway proactive apply so off-process agents share the Gateway
    # registration singleton (sessions are in-memory on that process).
    client, _ch = _registration_client(channel)
    if client is None:
        data = _employee_bind_apply_via_gateway(code, channel, session_id)
    else:
        session = client.get_session(session_id)
        if session is None:
            raise ValidationError("Registration session not found")
        status = getattr(session, "status", None)
        if status != "completed":
            raise ValidationError(f"Registration is not complete (status={status})")

        if channel == "feishu":
            app_id = str(getattr(session, "app_id", None) or "").strip()
            app_secret = str(getattr(session, "app_secret", None) or "").strip()
            open_id = str(getattr(session, "open_id", None) or "").strip()
            if not app_id or not app_secret:
                raise ValidationError("Registration completed but Feishu credentials are missing")
            from evoflow.proactive.feishu_binding import apply_registration_to_role

            data = _run_coro_sync(
                apply_registration_to_role(
                    code,
                    app_id=app_id,
                    app_secret=app_secret,
                    open_id=open_id,
                )
            )
        elif channel == "wecom":
            bot_id = str(getattr(session, "bot_id", None) or "").strip()
            secret = str(getattr(session, "secret", None) or "").strip()
            if not bot_id or not secret:
                raise ValidationError("Registration completed but WeCom credentials are missing")
            from evoflow.proactive.wecom_binding import apply_registration_to_role

            data = _run_coro_sync(
                apply_registration_to_role(
                    code,
                    bot_id=bot_id,
                    secret=secret,
                )
            )
        elif channel == "weixin":
            account_id = str(getattr(session, "account_id", None) or "").strip()
            token = str(getattr(session, "token", None) or "").strip()
            if not account_id or not token:
                raise ValidationError("Registration completed but WeChat credentials are missing")
            from evoflow.proactive.weixin_binding import apply_registration_to_role

            data = _run_coro_sync(
                apply_registration_to_role(
                    code,
                    account_id=account_id,
                    token=token,
                    base_url=str(getattr(session, "confirmed_base_url", "") or ""),
                )
            )
        else:
            raise ValidationError(f"unsupported employee bind channel: {channel}")

    out = {
        "ok": True,
        **(data if isinstance(data, dict) else {"result": data}),
        "agent_code": code,
        "role_name": role_name,
        "channel": channel,
        "session_id": session_id,
        "hint": (
            f"已绑定本岗 AI 员工到{('飞书' if channel == 'feishu' else '企微' if channel == 'wecom' else '微信')}；"
            f"拉进群即可 @{role_name}"
        ),
        "assistant_guide": {
            "status": "bind_applied",
            "say_to_user": (
                f"「{role_name}」本岗 AI 员工已绑定"
                f"{('飞书' if channel == 'feishu' else '企微' if channel == 'wecom' else '微信')}。"
                f"把他拉进同事所在群，@{role_name} 即可协作。"
            ),
            "next_steps": ["把 say_to_user 告诉用户", "可选：employees.get 确认 binding 状态"],
            "instruction": "向用户复述 say_to_user。",
        },
    }
    return out


# ── tasks ──────────────────────────────────────────────────────────────────


def _clip_long_text(text: Any, limit: int, hint: str = "") -> tuple[Any, int]:
    """把过长的正文裁成预览，返回 (裁剪后的值, 原字符数)。非字符串原样返回。

    【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    配套 ``tasks.list`` 的减重：裁剪**必须在返回里显式标记**（``*Chars`` 字段 +
    结尾「…（共 N 字，正文用 X）」），不许静默砍成半句让人以为原文就这么短。

    【同上·更正】``hint`` 必须由调用方传 **本动作真正对应的详情动作名**。
    我第一版把它写死成「正文用 tasks.get」，复用给 ``items.list`` 时提示就成了
    「…正文用 tasks.get」——**指错地方比不说更糟**，我自己写的回归测试当场抓红。
    """
    if not isinstance(text, str):
        return text, 0
    n = len(text)
    if n <= limit:
        return text, n
    where = f"，正文用 {hint}" if hint else ""
    return f"{text[:limit]}…（共 {n} 字{where}）", n


_TASKS_LIST_TEXT_LIMIT = 200


def tasks_list(args: dict[str, Any]) -> dict[str, Any]:
    """列出协作任务；默认把 ``description`` / ``summary`` 裁成 200 字预览。

    【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增 ``full_text`` 开关（默认 False）。为 False 时把每条任务的
    ``description`` / ``summary`` 裁到 200 字并附 ``descriptionChars`` /
    ``summaryChars`` + 顶层 ``textSlim: true`` 说明；``full_text=true`` 逐字还原。
    为什么：现网默认 50 条实测返回 **200865 字节**，其中 ``description`` 91524、
    ``summary`` 39945，两项占 **65%**；而 `tasks.list` 的语义是「有哪些任务、什么状态」，
    正文是 `tasks.get` 的事。之前只加了「limit 上限 200」防百万 token 转储，
    但 50 条就已经 200KB——上限挡不住单条正文本身有多长。
    """
    from evoflow.admin import tasks as tasks_admin

    # Default include_subtasks=false; hard-cap limit at 200 to avoid million-token dumps (DEF-03).
    raw_limit = args.get("limit", args.get("max_results"))
    limit: int | None
    if raw_limit in (None, ""):
        limit = 50
    else:
        try:
            limit = max(1, min(int(raw_limit), 200))
        except (TypeError, ValueError) as e:
            raise ValidationError("limit must be an integer") from e
    raw_offset = args.get("offset", 0)
    try:
        offset = max(0, int(raw_offset or 0))
    except (TypeError, ValueError) as e:
        raise ValidationError("offset must be an integer") from e

    data = tasks_admin.list_tasks(
        status=_arg_str(args, "status") or None,
        assignee=_arg_str(args, "assignee", "agent_code", "agentCode") or None,
        role=_arg_str(args, "role", "role_name") or None,
        source=_arg_str(args, "source") or None,
        main_task_id=_arg_str(args, "main_task_id", "mainTaskId") or None,
        include_subtasks=_arg_bool(args, "include_subtasks", False),
        limit=limit,
        offset=offset,
    )
    if _arg_bool(args, "full_text", False):
        return {"ok": True, **data}

    slimmed: list[Any] = []
    for row in data.get("tasks") or []:
        if not isinstance(row, dict):
            slimmed.append(row)
            continue
        copy = dict(row)
        for field, chars_key in (("description", "descriptionChars"), ("summary", "summaryChars")):
            value, chars = _clip_long_text(copy.get(field), _TASKS_LIST_TEXT_LIMIT, "tasks.get")
            if chars > _TASKS_LIST_TEXT_LIMIT:
                copy[field] = value
                copy[chars_key] = chars
        # 【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
        # handlers[].content 是「派给下游的指令正文」，单条约 700 字。列表里 50 条
        # 实测占 17399 字节，而列表只需看清「派给了谁、有没有派出去」。
        # 同样裁成预览并给 handlerContentChars，不许静默截断。
        handlers = copy.get("handlers")
        if isinstance(handlers, list) and handlers:
            new_handlers: list[Any] = []
            for handler in handlers:
                if not isinstance(handler, dict):
                    new_handlers.append(handler)
                    continue
                h = dict(handler)
                value, chars = _clip_long_text(h.get("content"), _TASKS_LIST_TEXT_LIMIT, "tasks.get")
                if chars > _TASKS_LIST_TEXT_LIMIT:
                    h["content"] = value
                    h["contentChars"] = chars
                new_handlers.append(h)
            copy["handlers"] = new_handlers
        slimmed.append(copy)
    return {
        "ok": True,
        **{k: v for k, v in data.items() if k != "tasks"},
        "tasks": slimmed,
        "textSlim": True,
        "note": (
            f"description/summary 已裁到 {_TASKS_LIST_TEXT_LIMIT} 字预览（字数见 "
            "descriptionChars/summaryChars）；要看全文传 full_text=true 或 tasks.get。"
        ),
    }


def tasks_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import tasks as tasks_admin

    tid = _arg_str(args, "task_id", "taskId", "id")
    if not tid:
        raise ValidationError("task_id is required")
    return {
        "ok": True,
        **tasks_admin.get_task(tid, subtask_id=_arg_str(args, "subtask_id", "subtaskId") or None),
    }


def tasks_execution_trail(args: dict[str, Any]) -> dict[str, Any]:
    """Tool-call steps inside a main task / subtask session (not just status list)."""
    from collections import Counter

    from evoflow.admin import employees as emp
    from evoflow.admin import tasks as tasks_admin
    from evoflow.persistence.chat_message_repositories import list_messages

    tid = _arg_str(args, "task_id", "taskId", "id")
    if not tid:
        raise ValidationError("task_id is required")
    sub_id = _arg_str(args, "subtask_id", "subtaskId") or None
    max_steps = int(args.get("max_steps") or args.get("maxSteps") or 80)
    data = tasks_admin.get_task(tid, subtask_id=sub_id)
    subs = data.get("subtasks") if isinstance(data.get("subtasks"), list) else []
    targets: list[dict[str, Any]] = []
    if sub_id:
        targets.append({"subtask_id": sub_id, "session_key": f"agent:executor:SubThread_{sub_id}"})
    elif subs:
        for st in subs:
            if not isinstance(st, dict):
                continue
            sid = str(st.get("subtask_id") or st.get("id") or "").strip()
            if sid:
                targets.append(
                    {
                        "subtask_id": sid,
                        "name": st.get("name"),
                        "session_key": f"agent:executor:SubThread_{sid}",
                    }
                )
    else:
        code = str(data.get("assigned_to") or data.get("assigned_role") or "").strip()
        if code:
            trail = emp.round_trail(code, max_steps=max_steps)
            return {"ok": True, "task_id": tid, "mode": "employee_round", **trail}

    trails = []
    for t in targets:
        sk = t["session_key"]
        # Executor subtask sessions are filtered out of "lead" display APIs — read raw.
        raw_messages = list(list_messages(sk, limit=max(200, max_steps * 4)) or [])
        messages: list[dict[str, Any]] = []
        for msg in raw_messages:
            if not isinstance(msg, dict):
                continue
            m = dict(msg)
            cj = m.get("content_json")
            if isinstance(cj, str):
                try:
                    import json as _json

                    m["content_json"] = _json.loads(cj)
                except Exception:
                    m["content_json"] = {}
            if not m.get("timestamp"):
                m["timestamp"] = m.get("created_at") or m.get("created_at_ms") or ""
            if m.get("role") == "tool" and not m.get("name"):
                m["name"] = m.get("tool_name")
            messages.append(m)
        steps = emp._extract_tool_steps(messages, max_steps=max_steps)
        tool_counts = Counter(s["tool"] for s in steps)
        trails.append(
            {
                "subtask_id": t.get("subtask_id"),
                "name": t.get("name"),
                "session_key": sk,
                "message_count": len(messages),
                "tool_step_count": len(steps),
                "tool_counts": dict(tool_counts.most_common(20)),
                "steps": steps,
            }
        )
    return {
        "ok": True,
        "task_id": tid,
        "mode": "subtask_sessions",
        "trails": trails,
        "tool_step_count": sum(int(x.get("tool_step_count") or 0) for x in trails),
    }


def _resolve_tasks_raised_by(args: dict[str, Any]) -> str:
    """Explicit raised_by wins; else ambient invoker; else xiaomi (platform chat default).

    CLI ``tasks create`` passes ``raised_by=user`` explicitly so ops stay attributed
    to the human operator — same field, context-appropriate default.
    """
    explicit = _arg_str(args, "raised_by")
    if explicit:
        return explicit
    try:
        from evoflow.authz.agent_actor import resolve_invoker_stamp

        stamped = str(resolve_invoker_stamp().get("raised_by") or "").strip()
        if stamped:
            return stamped
    except Exception:
        pass
    return "xiaomi"


def tasks_create(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import tasks as tasks_admin

    name = _arg_str(args, "name", "title")
    if not name:
        raise ValidationError("name is required")
    # Role → assignee resolution mirrors CLI `tasks create --role` (same helper).
    role_name = _arg_str(args, "assigned_role", "role", "role_name") or None
    assignee = _arg_str(args, "assignee", "assigned_to", "agent_code", "agentCode") or None
    if role_name:
        role_name, resolved_code = tasks_admin.resolve_role_assignee(role_name)
        if not assignee:
            assignee = resolved_code
    return {
        "ok": True,
        **tasks_admin.create_task(
            name=name,
            description=_arg_str(args, "description", "desc"),
            assignee=assignee,
            assigned_role=role_name,
            main_task_id=_arg_str(args, "main_task_id", "mainTaskId") or None,
            initial_status=_arg_str(args, "status", "initial_status") or "pending",
            result=_arg_str(args, "result") or None,
            source=_arg_str(args, "source") or None,
            source_ref=_arg_str(args, "source_ref", "sourceRef") or None,
            raised_by=_resolve_tasks_raised_by(args),
            risk_level=_arg_str(args, "risk_level", "riskLevel") or None,
            action_type=_arg_str(args, "action_type", "actionType") or None,
            round_id=_arg_str(args, "round_id", "roundId") or None,
            parent_task_id=_arg_str(args, "parent_task_id", "parentTaskId") or None,
            # 【self-evolution-bot · 2026-11-20 · 第86轮 · 模型:deepseek-v4.1-flash-1017】透传去重逃生门与探针声明。
            # _arg_bool 只认一个 key（第三参是 default），两种驼峰写法分开取。
            allow_duplicate=_arg_bool(args, "allow_duplicate") or _arg_bool(args, "allowDuplicate"),
            probe=_arg_bool(args, "probe"),
        ),
    }


def tasks_set_state(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import tasks as tasks_admin

    tid = _arg_str(args, "task_id", "taskId", "id")
    state = _arg_str(args, "state", "status", "target")
    if not tid or not state:
        raise ValidationError("task_id and state are required")
    # 交工派下游与 CLI `tasks state` 同一链路：outputs/handlers 结构化后透传服务层
    # （completed+handlers→awaiting_close、按条建下游 Task 并 wake）。
    outputs = None
    handlers = None
    outputs_raw = _arg_json_value(args, "outputs")
    handlers_raw = _arg_json_value(args, "handlers")
    if outputs_raw:
        from evoflow.collab.task_outputs import normalize_task_outputs

        outputs = normalize_task_outputs(outputs_raw)
    if handlers_raw:
        from evoflow.collab.task_handlers import normalize_task_handlers

        handlers = normalize_task_handlers(handlers_raw)
    return {
        "ok": True,
        **tasks_admin.set_task_state(
            tid,
            state,
            subtask_id=_arg_str(args, "subtask_id", "subtaskId") or None,
            summary=_arg_str(args, "summary", "result") or None,
            outputs=outputs,
            handlers=handlers,
            handlers_empty_reason=_arg_str(args, "handlers_empty_reason", "handlersEmptyReason") or None,
        ),
    }


def tasks_delete(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import tasks as tasks_admin

    tid = _arg_str(args, "task_id", "taskId", "id")
    if not tid:
        raise ValidationError("task_id is required")
    return {"ok": True, **tasks_admin.delete_task(tid)}


def tasks_progress(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import tasks as tasks_admin

    tid = _arg_str(args, "task_id", "taskId", "id")
    if not tid:
        raise ValidationError("task_id is required")
    if "progress" not in args:
        raise ValidationError("progress is required（0-100）")
    try:
        progress = int(args.get("progress"))
    except (TypeError, ValueError) as e:
        raise ValidationError("progress must be an integer 0-100") from e
    data = tasks_admin.update_progress(
        tid,
        progress,
        status=_arg_str(args, "status", "state") or None,
        subtask_id=_arg_str(args, "subtask_id", "subtaskId") or None,
    )
    return {"ok": True, **(data if isinstance(data, dict) else {}), "id": tid, "name": tid}


def tasks_cleanup_noise(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.collab.task_noise import cleanup_noise_tasks

    if "apply" in args:
        dry_run = not _arg_bool(args, "apply", False)
    elif "dry_run" in args:
        dry_run = _arg_bool(args, "dry_run", True)
    elif "dryRun" in args:
        dry_run = _arg_bool(args, "dryRun", True)
    else:
        dry_run = True  # default preview
    stuck_days = int(args.get("stuck_days") or args.get("stuckDays") or 3)
    limit = int(args.get("limit") or 0)
    data = cleanup_noise_tasks(dry_run=dry_run, stuck_days=stuck_days, limit=limit)
    return {"ok": True, **(data if isinstance(data, dict) else {"result": data}), "dry_run": dry_run}


def tasks_reclaim_zombies(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.collab.task_reclaim import reclaim_zombie_tasks

    apply = _arg_bool(args, "apply", False)
    if "apply" in args:
        dry_run = not apply
    elif "dry_run" in args:
        dry_run = _arg_bool(args, "dry_run", True)
    elif "dryRun" in args:
        dry_run = _arg_bool(args, "dryRun", True)
    else:
        dry_run = True
    data = reclaim_zombie_tasks(
        dry_run=dry_run,
        stuck_days=int(args.get("stuck_days") or args.get("stuckDays") or 3),
        awaiting_close_days=int(args.get("awaiting_close_days") or args.get("awaitingCloseDays") or 3),
        limit=int(args.get("limit") or 0),
    )
    return {"ok": True, **(data if isinstance(data, dict) else {"result": data}), "dry_run": dry_run}


# ── eval（评测中心）─────────────────────────────────────────────────────────


def eval_cases(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.eval import eval_engine as engine
    from evoflow.persistence.db import get_db

    get_db()
    cat = _arg_str(args, "category") or None
    return {"ok": True, **engine.list_eval_cases(category=cat)}


def eval_run(args: dict[str, Any]) -> dict[str, Any]:
    import time

    from evoflow.eval import eval_engine as engine
    from evoflow.persistence.db import get_db

    get_db()
    mode = _arg_str(args, "mode", "type") or "smoke"
    name = _arg_str(args, "name") or f"platform {mode} {time.strftime('%Y-%m-%d %H:%M')}"
    days = int(args.get("days") or 7)
    async_mode = _arg_bool(args, "async", False) or _arg_bool(args, "async_mode", False)
    wait = _arg_bool(args, "wait", True)
    result = engine.run_eval(
        name=name,
        type=mode,
        config={"mode": mode, "days": days},
        async_mode=async_mode,
    )
    if async_mode and wait and isinstance(result, dict) and result.get("run_id"):
        run_id = str(result["run_id"])
        for _ in range(600):
            prog = engine.get_eval_progress(run_id)
            if prog.get("status") not in ("running", "queued"):
                break
            time.sleep(0.5)
        result = engine.get_eval_run(run_id)
    rid = ""
    if isinstance(result, dict):
        rid = str(result.get("run_id") or (result.get("run") or {}).get("run_id") or "")
    return {"ok": True, **(result if isinstance(result, dict) else {"result": result}), "id": rid, "name": name}


def eval_runs(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.eval import eval_engine as engine
    from evoflow.persistence.db import get_db

    get_db()
    return {
        "ok": True,
        **engine.list_eval_runs(
            limit=int(args.get("limit") or 20),
            offset=int(args.get("offset") or 0),
            type=_arg_str(args, "type", "mode") or None,
            status=_arg_str(args, "status") or None,
        ),
    }


def eval_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.eval import eval_engine as engine
    from evoflow.persistence.db import get_db

    get_db()
    run_id = _arg_str(args, "run_id", "runId", "id")
    if not run_id:
        raise ValidationError("run_id is required")
    data = engine.get_eval_run(run_id)
    return {"ok": True, **(data if isinstance(data, dict) else {}), "id": run_id, "name": run_id}


def eval_progress(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.eval import eval_engine as engine
    from evoflow.persistence.db import get_db

    get_db()
    run_id = _arg_str(args, "run_id", "runId", "id")
    if not run_id:
        raise ValidationError("run_id is required")
    data = engine.get_eval_progress(run_id)
    return {"ok": True, **(data if isinstance(data, dict) else {}), "id": run_id}


# ── skills ─────────────────────────────────────────────────────────────────


def skills_list(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import skills as skills_admin

    # 【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：接上 ``limit`` / ``offset``，并在返回里带 ``count`` / ``total`` / ``has_more``。
    # 为什么：注册表原先只有 ``enabled_only?``，``limit`` 传了也没人读——现网实测
    # 传 ``limit=2`` 与不传完全同款 **97 条 / 60071 字节**，调用方以为截断了其实
    # 一次吞满上下文。同域 ``tasks.list`` 早就有 limit/offset，属同能力漏接。
    # 语义：先按 ``enabled_only`` 过滤，再截断（先过滤后分页，避免「前2条都停用」）。
    raw_limit = args.get("limit", args.get("max_results"))
    limit: int | None
    if raw_limit in (None, ""):
        limit = None
    else:
        try:
            limit = max(1, int(raw_limit))
        except (TypeError, ValueError) as e:
            raise ValidationError("limit must be an integer") from e
    try:
        offset = max(0, int(args.get("offset", 0) or 0))
    except (TypeError, ValueError) as e:
        raise ValidationError("offset must be an integer") from e

    data = skills_admin.list_skills(enabled_only=_arg_bool(args, "enabled_only", False))
    skills = list(data.get("skills") or [])
    # query：按 name / description 子串过滤（大小写不敏感）。
    # 原先这个参数被**静默忽略**——传 {"query": "pace"} 照样返回全量 114 条，
    # 调用方以为已经过滤，实际一次吞满上下文。与本域 limit/offset 属同类漏接。
    query = (_arg_str(args, "query", "q") or "").strip().lower()
    if query:
        skills = [
            s
            for s in skills
            if query in str(s.get("name") or "").lower()
            or query in str(s.get("description") or "").lower()
        ]
    total = len(skills)
    page = skills[offset:]
    if limit is not None:
        page = page[:limit]
    out: dict[str, Any] = {"ok": True, **{k: v for k, v in data.items() if k != "skills"}}
    out.update(
        {
            "skills": page,
            "count": len(page),
            "total": total,
            "has_more": offset + len(page) < total,
        }
    )
    if query:
        out["query"] = query
    return out


def skills_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import skills as skills_admin

    name = _arg_str(args, "name", "skill")
    if not name:
        raise ValidationError("name is required")
    return {"ok": True, "skill": skills_admin.get_skill(name)}


def skills_enable(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import skills as skills_admin

    name = _arg_str(args, "name", "skill")
    if not name:
        raise ValidationError("name is required")
    return {
        "ok": True,
        **skills_admin.set_skill_enabled(name, enabled=_arg_bool(args, "enabled", True)),
    }


def skills_install(args: dict[str, Any]) -> dict[str, Any]:
    from pathlib import Path

    from evoflow.admin import skills as skills_admin
    from evoflow.skills.installer import SkillAlreadyExistsError, install_skill_from_directory
    from evoflow.skills.loader import clear_skills_cache

    path = _arg_str(args, "path")
    slug = _arg_str(args, "slug")
    link = _arg_bool(args, "link", False)
    mode = _arg_str(args, "mode") or None
    if path:
        p = Path(path)
        if p.is_dir():
            # Folder install defaults to in-place register (bound). link=true → bound.
            install_mode = (mode or "").strip().lower()
            if not install_mode:
                install_mode = "bound"
            try:
                result = install_skill_from_directory(p, mode=install_mode, link=link)
            except SkillAlreadyExistsError as e:
                from evoflow.admin.errors import ConflictError

                raise ConflictError(str(e)) from e
            clear_skills_cache()
            return {"ok": True, **result}
        if link or (mode and mode.strip().lower() in ("bound", "link")):
            raise ValidationError("mode=bound/link only applies to a skill directory path, not a zip archive")
        return {"ok": True, **skills_admin.install_skill(path)}
    if slug:
        if link or (mode and mode.strip().lower() in ("bound", "link")):
            raise ValidationError("mode=bound/link is not supported for market slug installs")
        return {
            "ok": True,
            **skills_admin.install_skill_from_market(
                slug,
                owner_handle=_arg_str(args, "owner", "owner_handle") or None,
            ),
        }
    raise ValidationError("path or slug is required")


def skills_import_orphans(args: dict[str, Any]) -> dict[str, Any]:
    """Dry-run by default; platform confirm=true → execute copy into active skills root."""
    from evoflow.admin import skills as skills_admin

    # Platform write gate already passed when confirm=true; treat as execute.
    # When called without confirm the dispatcher returns pending_confirm and never reaches here.
    dry_run = _arg_bool(args, "dry_run", False)
    return {"ok": True, **skills_admin.import_orphan_custom_skills(dry_run=dry_run)}


def skills_delete(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import skills as skills_admin

    name = _arg_str(args, "name", "skill")
    if not name:
        raise ValidationError("name is required")
    return {"ok": True, **skills_admin.delete_skill(name)}


# ── mcp ────────────────────────────────────────────────────────────────────


def mcp_get(_args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import mcp as mcp_admin

    return {"ok": True, **mcp_admin.get_mcp_config()}


def mcp_list(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.mcp.cli_ops import mcp_list_servers

    names = args.get("servers") or args.get("names") or args.get("server_names")
    server_names: list[str] | None = None
    if isinstance(names, str) and names.strip():
        server_names = [n.strip() for n in names.split(",") if n.strip()]
    elif isinstance(names, (list, tuple)):
        server_names = [str(n).strip() for n in names if str(n).strip()]
    return {"ok": True, **mcp_list_servers(server_names=server_names)}


def mcp_add(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.mcp.cli_ops import mcp_add_server

    name = _arg_str(args, "server", "name", "server_name")
    if not name:
        raise ValidationError("server/name is required")
    document = _arg_json_value(args, "document", "config", "server_config")
    if not isinstance(document, dict):
        # Allow flat args as document (excluding identity keys).
        skip = {"server", "name", "server_name", "document", "config", "server_config", "confirm", "principal_id"}
        document = {k: v for k, v in args.items() if k not in skip}
    if not document:
        raise ValidationError("document/config is required（url 或 command+args）")
    return {"ok": True, **mcp_add_server(name, document), "name": name}


def mcp_remove(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.mcp.cli_ops import mcp_remove_server

    name = _arg_str(args, "server", "name", "server_name")
    if not name:
        raise ValidationError("server/name is required")
    return {"ok": True, **mcp_remove_server(name), "name": name}


def mcp_test(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.mcp.cli_ops import mcp_test_server

    name = _arg_str(args, "server", "name", "server_name")
    if not name:
        raise ValidationError("server/name is required")
    return {"ok": True, **mcp_test_server(name), "name": name}


def mcp_login(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.mcp.cli_ops import mcp_login_server

    name = _arg_str(args, "server", "name", "server_name")
    if not name:
        raise ValidationError("server/name is required")
    return {"ok": True, **mcp_login_server(name), "name": name}


def mcp_logout(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.mcp.cli_ops import mcp_logout_server

    name = _arg_str(args, "server", "name", "server_name")
    if not name:
        raise ValidationError("server/name is required")
    return {"ok": True, **mcp_logout_server(name), "name": name}


def mcp_set(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import mcp as mcp_admin

    payload = args.get("mcp_servers") if isinstance(args.get("mcp_servers"), dict) else args
    return {"ok": True, **mcp_admin.set_mcp_config(payload if isinstance(payload, dict) else args)}


# ── automation ─────────────────────────────────────────────────────────────


# 【self-evolution-bot · 2026-11-19 · 第63轮 · 模型:deepseek-v4.1-flash-1017】
# 改了什么：``automation.list`` 默认把「23 条全都相同」的字段提到顶层
# ``sharedDefaults``，条目里删掉；``full=true`` 逐字还原旧输出。
# 为什么：现网实测返回 **12206 字节**，其中 ``description`` 一项 1633 字节是
# **同一句话 "Shadow rule for smart-employee heartbeat..." 重复 23 次**；
# 另有 ``kind`` / ``managed_by`` / ``schedule_type`` / ``langgraph_thread_mode``
# 各只有 **1 种取值**（全部 23 条一致）——直接重复共 2760 字节（22.6%）。
# 这些是「这类自动化长什么样」的背景常量，不是「哪条自动化要跑」的判断依据；
# 少数派取值（如 22 条 paused / 1 条 active）仍逐条保留，不许被共享值顶掉。
_AUTOMATION_SHAREABLE_KEYS = (
    "kind",
    "managed_by",
    "schedule_type",
    "langgraph_thread_mode",
    "description",
)


def automation_list(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import automation as auto_admin

    data = auto_admin.list_automations()
    rows = list(data.get("automations") or [])
    if _arg_bool(args, "full", False):
        return {"ok": True, **data, "full": True}

    total = len(rows)
    shared: dict[str, Any] = {}
    dropped: list[str] = []
    if total >= 2:
        for key in _AUTOMATION_SHAREABLE_KEYS:
            values = {
                json.dumps(row.get(key), sort_keys=True, ensure_ascii=False, default=str)
                for row in rows
                if isinstance(row, dict) and key in row
            }
            # 必须「每一条都在且取值完全一致」才提；缺键或取值有差异的一律不动。
            if len(values) != 1:
                continue
            if any(not isinstance(row, dict) or key not in row for row in rows):
                continue
            shared[key] = json.loads(values.pop())
            dropped.append(key)

    slim: list[Any] = []
    for row in rows:
        if not isinstance(row, dict):
            slim.append(row)
            continue
        copy = dict(row)
        for key in dropped:
            copy.pop(key, None)
        slim.append(copy)

    out: dict[str, Any] = dict(data)
    out["automations"] = slim
    out["count"] = len(slim)
    if dropped:
        out["sharedDefaults"] = shared
        out["defaultsOmitted"] = dropped
        out["note"] = (
            "条目内已省去全部自动化都相同的字段（"
            + " / ".join(dropped)
            + "），共同取值见 sharedDefaults；有差异的字段仍逐条返回。"
            "要看每条的完整字段传 full=true，或对单条用 automation.get。"
        )
    return {"ok": True, **out}


def automation_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import automation as auto_admin

    tid = _arg_str(args, "id", "task_id", "automation_id")
    if not tid:
        raise ValidationError("id is required")
    return {"ok": True, **auto_admin.get_automation(tid)}


def automation_history(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import automation as auto_admin

    tid = _arg_str(args, "id", "task_id", "automation_id")
    if not tid:
        raise ValidationError("id is required")
    return {"ok": True, **auto_admin.get_automation_history(tid, limit=int(args.get("limit") or 50))}


def automation_create(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import automation as auto_admin

    return {"ok": True, **auto_admin.create_automation(args)}


def automation_update(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import automation as auto_admin

    tid = _arg_str(args, "id", "task_id", "automation_id")
    if not tid:
        raise ValidationError("id is required")
    patch = {k: v for k, v in args.items() if k not in {"id", "task_id", "automation_id", "confirm", "confirmed", "yes"}}
    return {"ok": True, **auto_admin.update_automation(tid, patch)}


def automation_set_status(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import automation as auto_admin

    tid = _arg_str(args, "id", "task_id", "automation_id")
    status = _arg_str(args, "status")
    if not tid or not status:
        raise ValidationError("id and status are required")
    return {"ok": True, **auto_admin.set_automation_status(tid, status=status)}


def automation_delete(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import automation as auto_admin

    tid = _arg_str(args, "id", "task_id", "automation_id")
    if not tid:
        raise ValidationError("id is required")
    return {"ok": True, **auto_admin.delete_automation(tid)}


# ── approvals ──────────────────────────────────────────────────────────────


def approvals_list(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import approvals as appr

    return {
        "ok": True,
        **appr.list_approvals(
            status=_arg_str(args, "status") or "pending",
            limit=int(args.get("limit") or 50),
        ),
    }


def approvals_approve(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import approvals as appr

    item_id = _arg_str(args, "id", "item_id", "task_id", "approval_id")
    if not item_id:
        raise ValidationError("id/task_id is required")
    return {
        "ok": True,
        **appr.approve(
            item_id,
            comment=_arg_str(args, "comment"),
            decided_by=_arg_str(args, "decided_by") or "xiaomi",
        ),
    }


def approvals_reject(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import approvals as appr

    item_id = _arg_str(args, "id", "item_id", "task_id", "approval_id")
    reason = _arg_str(args, "reason", "rejection_reason", "comment")
    if not item_id:
        raise ValidationError("id/task_id is required")
    if not reason:
        raise ValidationError("reason is required when rejecting")
    return {
        "ok": True,
        **appr.reject(
            item_id,
            reason=reason,
            comment=_arg_str(args, "comment"),
            decided_by=_arg_str(args, "decided_by") or "xiaomi",
        ),
    }


# ── sessions ───────────────────────────────────────────────────────────────


def sessions_search(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import sessions as sess

    query = _arg_str(args, "query", "q")
    if not query:
        raise ValidationError("query is required")
    return {
        "ok": True,
        **sess.search_sessions(
            query,
            search_titles=_arg_bool(args, "search_titles", False),
            max_results=int(args.get("max_results") or args.get("limit") or 5),
            max_age_days=int(args.get("max_age_days") or 90),
        ),
    }


def sessions_status(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import sessions as sess

    return {
        "ok": True,
        "action": "sessions.status",
        **sess.get_session_status(
            session_key=_arg_str(args, "session_key", "sessionKey", "session"),
            thread_id=_arg_str(args, "thread_id", "threadId"),
        ),
    }


def sessions_compact(args: dict[str, Any]) -> dict[str, Any]:
    """主动压缩当前（或指定）会话上下文 — 与 UI ``/compact`` 同引擎。

    【self-evolution-bot · 2026-11-20 · 第94轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增可选 ``summary``。传了就用**调用方自己写的摘要正文**做结构化折叠，
    不再另起 compress 模型重读 transcript；不传则沿用原路径（压缩模型生成摘要）。
    为什么：正在跑的 agent 本来就持有这份上下文，让它直接总结能省一次长上下文调用。
    """
    from evoflow.admin import sessions as sess
    from evoflow.agents.manual_context_compaction import ManualCompactionError, run_manual_context_compaction

    prep = sess.prepare_session_compact(
        session_key=_arg_str(args, "session_key", "sessionKey", "session"),
        thread_id=_arg_str(args, "thread_id", "threadId"),
    )
    supplied = _arg_str(args, "summary", "compacted_summary", "digest")
    try:
        result = _run_coro_sync(
            run_manual_context_compaction(
                prep["session_key"],
                session_row=prep["session_row"],
                supplied_summary=supplied or None,
            )
        )
    except ManualCompactionError as exc:
        return {
            "ok": False,
            "action": "sessions.compact",
            "error": str(exc),
            "session_key": prep["session_key"],
            "running": prep["running"],
            "run_status": prep["run_status"],
        }
    out = sess.format_compact_result(
        session_key=prep["session_key"],
        running=bool(prep["running"]),
        result=result,
    )
    out["action"] = "sessions.compact"
    out["run_status"] = prep["run_status"]
    out["title"] = prep.get("title") or ""
    return out


# ── items（用户事项）───────────────────────────────────────────────────────


def items_list(args: dict[str, Any]) -> dict[str, Any]:
    """列出用户事项；默认把 ``notes`` 裁成预览（列表页用不上正文）。

    【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增 ``full_text`` 开关（默认 False）。为 False 时每条 ``notes`` 裁到
    200 字并附 ``notesChars``；``full_text=true`` 逐字还原 service 输出。
    为什么：现网 13 条实测返回 **14679 字节**，``notes`` 一项就 **7443（51%）**，
    而 ``title`` 才 827。列表要回答「记了哪些事项、什么状态」，正文是 ``items.get``
    的事；已有 ``page_size`` 挡条数，挡不住单条正文长度。
    """
    from evoflow.admin import items as items_admin

    include_done = _arg_bool(args, "include_done", True)
    page = int(args.get("page") or 1)
    page_size = int(args.get("page_size") or args.get("limit") or 50)
    data = items_admin.list_items(
        status=_arg_str(args, "status") or None,
        priority=_arg_str(args, "priority") or None,
        tag=_arg_str(args, "tag") or None,
        q=_arg_str(args, "q", "query") or None,
        include_done=include_done,
        page=page,
        page_size=page_size,
    )
    if _arg_bool(args, "full_text", False):
        return data
    slim: list[Any] = []
    for row in data.get("items") or []:
        if not isinstance(row, dict):
            slim.append(row)
            continue
        copy = dict(row)
        value, chars = _clip_long_text(copy.get("notes"), _TASKS_LIST_TEXT_LIMIT, "items.get")
        if chars > _TASKS_LIST_TEXT_LIMIT:
            copy["notes"] = value
            copy["notesChars"] = chars
        slim.append(copy)
    return {
        **{k: v for k, v in data.items() if k != "items"},
        "items": slim,
        "textSlim": True,
        "note": "notes 已裁成预览；要看全文传 full_text=true 或 items.get。",
    }


def items_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import items as items_admin

    item_id = _arg_str(args, "item_id", "id")
    if not item_id:
        raise ValidationError("item_id is required")
    return items_admin.get_item(item_id)


def items_create(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import items as items_admin

    title = _arg_str(args, "title", "name")
    if not title:
        # 【self-evolution-bot · 2026-11-18 · 第54轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：**先别再断言「你放顶层了」**——复核现网原件发现，5 次里有 4 次
        # title 确实在顶层（那已被 platform_tool 的 extra 合并接住），剩下真的没传。
        # 原来的文案把唯一原因说成「放在顶层会被忽略」，对真没传的那次是**指错方向**。
        # 现在按「没给」说，并给出最小可用样例。
        raise ValidationError(
            "title is required — items.create 需要一个标题。"
            '把它放进 args_json，例如 args_json={"title":"...","notes":"..."}'
            "（放在工具顶层的散字段现在也会被自动并入 args_json）。"
        )
    assignee = _arg_str(args, "assignee_intent", "assignee", "agent_code") or None
    created = items_admin.create_item(
        {
            "title": title,
            "notes": _arg_str(args, "notes", "description"),
            "conclusion": _arg_str(args, "conclusion", "result"),
            "status": _arg_str(args, "status") or None,
            "priority": _arg_str(args, "priority") or None,
            "due_at": _arg_str(args, "due_at", "due") or None,
            "tags": args.get("tags"),
            "assignee_intent": assignee,
            "assignee_label": _arg_str(args, "assignee_label", "role") or None,
            "source": _arg_str(args, "source") or "xiaomi",
            "progress": int(args["progress"]) if args.get("progress") is not None else None,
        }
    )
    # 指定了员工 → 创建即派发开工（不再要求二次 items.dispatch）
    if assignee:
        item_id = str(created.get("id") or created.get("item_id") or "").strip()
        if item_id:
            dispatched = items_admin.dispatch_item(
                item_id,
                agent_code=assignee,
                wake_now=True,
                goal=_arg_str(args, "goal") or None,
                force=_arg_bool(args, "force", False),
                interrupt=_arg_bool(args, "interrupt", False),
            )
            return {
                **created,
                **{k: v for k, v in dispatched.items() if k not in created or k in {"task_id", "woke", "queued", "dispatched"}},
                "auto_dispatched": True,
                "hint": "事项已登记并派发给员工开工；勿再单独 items.dispatch。",
            }
    return {
        **created,
        "hint": "已记入「事项」备忘（未指定员工）。要员工干活请带 assignee / assignee_intent 再 create，或事后 items.dispatch。",
    }


def items_update(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import items as items_admin

    item_id = _arg_str(args, "item_id", "id")
    if not item_id:
        raise ValidationError("item_id is required")
    patch = {
        k: v
        for k, v in args.items()
        if k
        not in {
            "item_id",
            "id",
            "confirm",
            "confirmed",
            "yes",
        }
    }
    return items_admin.update_item(item_id, patch)


def items_delete(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import items as items_admin

    item_id = _arg_str(args, "item_id", "id")
    if not item_id:
        raise ValidationError("item_id is required")
    return items_admin.delete_item(item_id)


def items_dispatch(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import items as items_admin

    item_id = _arg_str(args, "item_id", "id")
    agent_code = _arg_str(args, "agent_code", "assignee", "code")
    if not item_id:
        raise ValidationError("item_id is required")
    if not agent_code:
        raise ValidationError("agent_code is required")
    # wake_now 默认且强制为 True：派发 = 立刻开工（不再支持「只建任务等值班」）
    return items_admin.dispatch_item(
        item_id,
        agent_code=agent_code,
        wake_now=True,
        goal=_arg_str(args, "goal") or None,
        force=_arg_bool(args, "force", False),
        interrupt=_arg_bool(args, "interrupt", False),
    )


# ── diagnostics（日志异常）──────────────────────────────────────────────────


def _diagnostics_sources_arg(args: dict[str, Any]) -> list[str] | None:
    raw = args.get("sources") if "sources" in args else args.get("source")
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.replace(";", ",").split(",") if p.strip()]
        return parts or None
    if isinstance(raw, (list, tuple)):
        return [str(x).strip() for x in raw if str(x).strip()] or None
    return [str(raw).strip()]


def diagnostics_sources(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import diagnostics as diag

    hours = int(args.get("hours") or 72)
    return {"ok": True, **diag.list_sources(hours=hours)}


def diagnostics_scan(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import diagnostics as diag

    return diag.scan_errors(
        hours=int(args.get("hours") or 24),
        sources=_diagnostics_sources_arg(args),
        max_events=int(args.get("max_events") or args.get("limit") or 200),
    )


def diagnostics_timeline(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import diagnostics as diag

    return diag.anomaly_timeline(
        hours=int(args.get("hours") or 24),
        sources=_diagnostics_sources_arg(args),
        max_events=int(args.get("max_events") or args.get("limit") or 80),
        format=_arg_str(args, "format") or "both",
    )


def _diagnostics_focus_modules(focus: str) -> set[str] | None:
    """Map focus string → module keys to run; None means all modules."""
    f = str(focus or "").strip().lower()
    if not f:
        return None
    aliases: dict[str, set[str]] = {
        "logs": {"logs"},
        "log": {"logs"},
        "日志": {"logs"},
        "对话": {"logs"},  # chat disappear often needs log scan
        "chat": {"logs"},
        "knowledge": {"knowledge"},
        "知识库": {"knowledge"},
        "kb": {"knowledge"},
        "models": {"models"},
        "model": {"models"},
        "模型": {"models"},
        "employees": {"employees"},
        "employee": {"employees"},
        "员工": {"employees"},
        "智能体": {"employees"},
        "automation": {"automation"},
        "定时": {"automation"},
        "定时任务": {"automation"},
        "cron": {"automation"},
    }
    if f in aliases:
        return set(aliases[f])
    # comma / space separated
    parts = {p.strip() for p in f.replace("，", ",").replace("|", ",").split(",") if p.strip()}
    if not parts:
        return None
    out: set[str] = set()
    for p in parts:
        mapped = aliases.get(p)
        if mapped:
            out |= mapped
        elif p in {"logs", "knowledge", "models", "employees", "automation"}:
            out.add(p)
    return out or None


def diagnostics_run(args: dict[str, Any]) -> dict[str, Any]:
    """综合系统诊断：检查模块健康状态 + 日志异常，输出可读诊断报告。

    ``focus`` 为真过滤：只跑对应模块（logs/knowledge/models/employees/automation 或中文别名）。
    """
    import time

    from evoflow.admin import automation as auto_admin
    from evoflow.admin import diagnostics as diag
    from evoflow.admin import employees as emp
    from evoflow.admin import knowledge as kn
    from evoflow.admin import models as models_admin

    t0 = time.time()
    focus = _arg_str(args, "focus")
    want = _diagnostics_focus_modules(focus)
    modules: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []

    def _run(mod: str) -> bool:
        return want is None or mod in want

    # ── 1. 日志异常扫描 ──────────────────────────────────────
    if _run("logs"):
        try:
            sources_scan = diag.scan_errors(hours=24, max_events=50)
            err_sources = sources_scan.get("sources_with_errors") or []
            event_count = sources_scan.get("event_count") or 0
            modules.append(
                {
                    "module": "logs",
                    "title": "系统日志",
                    "status": "error" if err_sources else "ok",
                    "detail": f"最近24小时有 {event_count} 条异常，来源: {', '.join(err_sources) if err_sources else '无'}",
                    "error_sources": err_sources,
                    "event_count": event_count,
                    "top_events": (sources_scan.get("events") or [])[:5],
                }
            )
            if err_sources:
                for src in err_sources:
                    issues.append(
                        {
                            "module": "logs",
                            "severity": "high" if src in ("gateway", "langgraph") else "medium",
                            "title": f"{src} 日志有异常",
                            "detail": f"来源 {src} 在最近24小时有报错记录",
                        }
                    )
        except Exception as e:
            modules.append({"module": "logs", "title": "系统日志", "status": "error", "detail": f"扫描失败: {e}"})
            issues.append({"module": "logs", "severity": "high", "title": "日志扫描失败", "detail": str(e)})

    # ── 2. 知识库 ─────────────────────────────────────────────
    if _run("knowledge"):
        try:
            bases = kn.list_bases()
            base_list = bases.get("items") or []
            total_bases = len(base_list)
            modules.append(
                {
                    "module": "knowledge",
                    "title": "知识库",
                    "status": "ok" if total_bases else "warn",
                    "detail": f"共 {total_bases} 个平台自有知识库",
                    "total": total_bases,
                }
            )
            if not total_bases:
                issues.append(
                    {
                        "module": "knowledge",
                        "severity": "low",
                        "title": "尚未创建自有知识库",
                        "detail": "可用 knowledge.create 或面板「知识库」新建",
                    }
                )
        except Exception as e:
            modules.append({"module": "knowledge", "title": "知识库", "status": "error", "detail": f"检查失败: {e}"})

    # ── 3. 模型配置 ───────────────────────────────────────────
    if _run("models"):
        try:
            primary = models_admin.get_primary_model()
            model_list = models_admin.list_models()
            models_data = model_list.get("models") or model_list.get("items") or []
            modules.append(
                {
                    "module": "models",
                    "title": "模型配置",
                    "status": "ok" if models_data else "warn",
                    "detail": f"共 {len(models_data)} 个模型，默认: {primary.get('model_name', primary.get('name', '未设置'))}",
                    "total": len(models_data),
                    "primary": primary.get("model_name") or primary.get("name"),
                }
            )
            if not models_data:
                issues.append(
                    {
                        "module": "models",
                        "severity": "high",
                        "title": "无可用模型配置",
                        "detail": "未配置任何模型，对话和员工均无法正常工作",
                    }
                )
        except Exception as e:
            modules.append({"module": "models", "title": "模型配置", "status": "error", "detail": f"检查失败: {e}"})

    # ── 4. 员工/智能体 ────────────────────────────────────────
    if _run("employees"):
        try:
            emp_data = emp.list_roles(status=None)
            emp_list = emp_data.get("roles") or emp_data.get("items") or emp_data.get("employees") or []
            paused = [e for e in emp_list if str(e.get("status", "")).lower() in ("paused", "stopped", "inactive")]
            modules.append(
                {
                    "module": "employees",
                    "title": "员工/智能体",
                    "status": "warn" if paused else "ok",
                    "detail": f"共 {len(emp_list)} 个员工，{len(paused)} 个暂停/停止",
                    "total": len(emp_list),
                    "paused_count": len(paused),
                    "paused": [e.get("agent_code") or e.get("name", "?") for e in paused],
                }
            )
            if paused:
                issues.append(
                    {
                        "module": "employees",
                        "severity": "medium",
                        "title": f"{len(paused)} 个员工处于暂停/停止状态",
                        "detail": ", ".join(e.get("agent_code") or e.get("name", "?") for e in paused),
                    }
                )
        except Exception as e:
            modules.append({"module": "employees", "title": "员工/智能体", "status": "error", "detail": f"检查失败: {e}"})

    # ── 5. 定时任务/自动化 ────────────────────────────────────
    if _run("automation"):
        try:
            auto_data = auto_admin.list_automations()
            auto_list = auto_data.get("automations") or auto_data.get("items") or []
            disabled_auto = [a for a in auto_list if not a.get("enabled", True) and not a.get("is_active", True)]
            modules.append(
                {
                    "module": "automation",
                    "title": "定时任务",
                    "status": "warn" if disabled_auto else "ok",
                    "detail": f"共 {len(auto_list)} 个定时任务，{len(disabled_auto)} 个未启用",
                    "total": len(auto_list),
                    "disabled_count": len(disabled_auto),
                }
            )
            if disabled_auto:
                issues.append(
                    {
                        "module": "automation",
                        "severity": "low",
                        "title": f"{len(disabled_auto)} 个定时任务未启用",
                        "detail": ", ".join(a.get("name", a.get("id", "?")) for a in disabled_auto),
                    }
                )
        except Exception as e:
            modules.append({"module": "automation", "title": "定时任务", "status": "error", "detail": f"检查失败: {e}"})

    # ── 汇总 ──────────────────────────────────────────────────
    elapsed = round(time.time() - t0, 2)
    has_errors = any(m.get("status") == "error" for m in modules)
    has_warns = any(m.get("status") in ("error", "warn") for m in modules)

    # 生成可读报告
    report_lines = [
        "## 🔍 EvoFlow 系统诊断报告",
        f"- 诊断时间：{time.strftime('%Y-%m-%d %H:%M:%S')}",
        f"- 耗时：{elapsed}s",
        f"- 关注模块：{focus or '全量'}",
        "",
    ]

    if not issues:
        report_lines.append("✅ **各模块状态正常，未发现异常。**")
    else:
        report_lines.append(f"⚠️ **发现 {len(issues)} 个潜在问题：**\n")
        for i, issue in enumerate(issues, 1):
            sev_icon = {"high": "🔴", "medium": "🟡", "low": "🟢"}.get(
                issue.get("severity", "low"), "⚫"
            )
            report_lines.append(f"{i}. {sev_icon} **{issue['title']}**（{issue['module']}）")
            report_lines.append(f"   {issue['detail']}")
        report_lines.append("")

    report_lines.append("### 模块详情\n")
    report_lines.append("| 模块 | 状态 | 说明 |")
    report_lines.append("|---|---|---|")
    for m in modules:
        status_icon = {"ok": "✅", "warn": "🟡", "error": "🔴"}.get(m.get("status", "ok"), "⚫")
        report_lines.append(f"| {m['title']} | {status_icon} | {m['detail']} |")

    markdown = "\n".join(report_lines)

    return {
        "ok": True,
        "focus": focus,
        "elapsed_s": elapsed,
        "modules": modules,
        "issues": issues,
        "issue_count": len(issues),
        "has_errors": has_errors,
        "has_warnings": has_warns,
        "markdown": markdown,
    }


def diagnostics_status(args: dict[str, Any]) -> dict[str, Any]:
    """当前系统运行快照：端口 / 前后端 / 服务状态 / 数据目录 / 安装目录。"""
    from evoflow.admin.system_status import build_system_status_snapshot

    _ = args  # no args yet; keep signature consistent with other handlers
    snap = build_system_status_snapshot()
    return {"ok": True, "action": "diagnostics.status", **snap}


# ── verification（系统验证轮次）────────────────────────────────────────────


def verification_catalog(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import verification as ver

    return {
        "ok": True,
        **ver.list_api_catalog(
            domain=args.get("domain", args.get("domains")),
            risk=args.get("risk", args.get("risks")),
            query=_arg_str(args, "query", "q"),
            include_verification=_arg_bool(args, "includeVerification", False) if "includeVerification" in args else _arg_bool(args, "include_verification", False),
        ),
    }


def verification_start(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import verification as ver

    resume = True if "resume" not in args else _arg_bool(args, "resume", True)
    seed = _arg_bool(args, "seed", False)
    return {
        "ok": True,
        **ver.start_round(
            title=_arg_str(args, "title", "name"),
            scenario=_arg_str(args, "scenario"),
            round_id=_arg_str(args, "roundId", "round_id", "id"),
            config=args.get("config"),
            resume=resume,
            seed=seed,
            domains=args.get("domains", args.get("domain")),
            apis=args.get("apis", args.get("api")),
            risks=args.get("risks", args.get("risk")),
            include_verification=_arg_bool(args, "includeVerification", False) if "includeVerification" in args else _arg_bool(args, "include_verification", False),
            only_missing=True if "onlyMissing" not in args and "only_missing" not in args else (_arg_bool(args, "onlyMissing", True) if "onlyMissing" in args else _arg_bool(args, "only_missing", True)),
        ),
    }


def verification_init(args: dict[str, Any]) -> dict[str, Any]:
    """Create (or reuse) a round and seed pending steps from the API catalog."""
    from evoflow.admin import verification as ver

    rid = _arg_str(args, "roundId", "round_id", "id")
    title = _arg_str(args, "title", "name") or "全平台接口验证"
    scenario = _arg_str(args, "scenario") or "platform-api-inventory"
    started = ver.start_round(
        title=title,
        scenario=scenario,
        round_id=rid,
        resume=True,
        seed=True,
        domains=args.get("domains", args.get("domain")),
        apis=args.get("apis", args.get("api")),
        risks=args.get("risks", args.get("risk")),
        include_verification=_arg_bool(args, "includeVerification", False) if "includeVerification" in args else _arg_bool(args, "include_verification", False),
        only_missing=True if "onlyMissing" not in args and "only_missing" not in args else (_arg_bool(args, "onlyMissing", True) if "onlyMissing" in args else _arg_bool(args, "only_missing", True)),
        config=args.get("config"),
    )
    return {"ok": True, **started}


def verification_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import verification as ver

    rid = _arg_str(args, "roundId", "round_id", "id")
    if not rid:
        raise ValidationError("roundId is required")
    include_steps = True if "includeSteps" not in args and "include_steps" not in args else (_arg_bool(args, "includeSteps", True) if "includeSteps" in args else _arg_bool(args, "include_steps", True))
    return {"ok": True, **ver.get_round(rid, include_steps=include_steps)}


def verification_step(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import verification as ver

    rid = _arg_str(args, "roundId", "round_id", "id")
    if not rid:
        raise ValidationError("roundId is required")
    duration = args.get("durationMs", args.get("duration_ms"))
    seq = args.get("seq")
    upsert = True if "upsert" not in args else _arg_bool(args, "upsert", True)
    return {
        "ok": True,
        **ver.record_step(
            round_id=rid,
            feature=_arg_str(args, "feature", "domain"),
            api=_arg_str(args, "api", "action", "interface"),
            status=_arg_str(args, "status") or "pending",
            request=args.get("request", args.get("input", args.get("args"))),
            response=args.get("response", args.get("output")),
            result=_arg_str(args, "result"),
            detail=_arg_str(args, "detail", "message"),
            exception=_arg_str(args, "exception", "error"),
            duration_ms=None if duration in (None, "") else int(duration),
            seq=None if seq in (None, "") else int(seq),
            started_at=_arg_str(args, "startedAt", "started_at"),
            finished_at=_arg_str(args, "finishedAt", "finished_at"),
            upsert=upsert,
        ),
    }


def verification_update(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import verification as ver

    rid = _arg_str(args, "roundId", "round_id", "id")
    if not rid:
        raise ValidationError("roundId is required")
    progress = args.get("progress")
    return {
        "ok": True,
        **ver.update_round(
            round_id=rid,
            status=_arg_str(args, "status"),
            progress=None if progress in (None, "") else int(progress),
            conclusion=args.get("conclusion") if "conclusion" in args else None,
            exceptions=args.get("exceptions") if "exceptions" in args else None,
            summary=args.get("summary") if "summary" in args else None,
            title=args.get("title") if "title" in args else None,
            scenario=args.get("scenario") if "scenario" in args else None,
        ),
    }


def verification_conclude(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import verification as ver

    rid = _arg_str(args, "roundId", "round_id", "id")
    if not rid:
        raise ValidationError("roundId is required")
    progress = args.get("progress")
    return {
        "ok": True,
        **ver.conclude_round(
            round_id=rid,
            conclusion=_arg_str(args, "conclusion"),
            status=_arg_str(args, "status"),
            exceptions=args.get("exceptions") if "exceptions" in args else None,
            summary=args.get("summary") if "summary" in args else None,
            progress=None if progress in (None, "") else int(progress),
        ),
    }


def verification_delete(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin import verification as ver

    rid = _arg_str(args, "roundId", "round_id", "id")
    if not rid:
        raise ValidationError("roundId is required")
    return {"ok": True, **ver.delete_round(rid)}


# ── appearance（EvoPanel 界面外观；读设置走 HTTP）────────────────────────────


def appearance_patch(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.appearance import patch_appearance

    return patch_appearance(args)


# ── ui（右侧面板；原 panel_set）─────────────────────────────────────────────


def _ui_panel_args(args: dict[str, Any]) -> dict[str, Any]:
    kind = _arg_str(args, "kind", "panel_kind", "surface_kind")
    title = _arg_str(args, "title") or None
    layout = _arg_str(args, "layout") or None
    # 【self-evolution-bot · 2026-11-20 · 第91轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：新增 expand 参数并透传给 apply_right_panel。
    # 为什么：用户要求「用平台工具打开面板给我看」，但右栏被用户收起后
    # ui.show 只写标签不撑开，返回 ok 而用户屏幕无变化（本轮实测 shellExists=false）。
    # 默认 False 保持「不抢视线」语义；expand=True 才撑开。
    expand = _arg_bool(args, "expand")
    data = args.get("data")
    if data is None:
        # Allow flat progress fields at top level for convenience.
        data = {
            k: v
            for k, v in args.items()
            if k
            not in {
                "kind",
                "panel_kind",
                "surface_kind",
                "title",
                "layout",
                "action",
                "confirm",
                "expand",
            }
        }
    if not isinstance(data, dict):
        data = {}
    return {
        "kind": kind or None,
        "title": title,
        "layout": layout,
        "data": data,
        "expand": expand,
    }


def ui_activate(args: dict[str, Any]) -> dict[str, Any]:
    """把右栏切到**用户已有的某个标签页**（不新建、不关闭、不改内容）。

    【self-evolution-bot · 2026-11-20 · 第100轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增 platform action=ui.activate。
    为什么（用户明确指出）：「你要知道当前是哪一个，然后怎么去切换到哪一个要处理好。」
      此前模型只有 show/update/hide 三种表达，**没有"切到某个已开的签"**。
      想让人看回某页只能重新 show —— 而那会把同一份东西开成第二个签，
      正好是用户担心的「用户还在右栏拉开了一些东西」被破坏的场景。
    判据：只发 ``activate`` + ``key``，前端只改 activeKey；tabCount 前后必须相等。
    """
    from evoflow.tools.builtins.stage_tool import apply_right_panel

    key = _arg_str(args, "key", "tab_key", "activeKey", "active_key")
    if not key:
        from app.gateway.routers.stage_right_panel import read_right_stage_state as _read

        cur = _read()
        keys = [str((t or {}).get("key") or "") for t in (cur.get("tabs") or [])]
        raise ValidationError(
            "ui.activate requires key (the tab key, e.g. 'employeeProcess:primary'). "
            f"Read it from platform action=ui.current first. Current tabs: {keys or 'unknown'}"
        )
    return apply_right_panel(action="activate", key=key)


def ui_show(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.tools.builtins.stage_tool import apply_right_panel

    panel = _ui_panel_args(args)
    if not panel.get("kind"):
        # 【self-evolution-bot · 2026-11-20 · 第87轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：报错里点名「先调 ui.kinds」，而不是只列几个 kind 名。
        # 为什么：用户要求「模型展开前应先读一下当前支持什么类型、怎么展开」。
        # 光报错不指路，模型下一轮还是会用同一个错 kind 再撞一次。
        # 【self-evolution-bot · 2026-11-22 · 第120轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：括号里的示例清单改为「含内容预览类」，并补一句能打开文件。
        # 为什么：原来只列 6 个进度/页面类，读到这句的模型会以为右栏只能开网页——
        #   `file` / `asset` 明明早就能渲染（第113轮真机验过 PNG/MP4/PDF 全正常）。
        #   报错文案本身就是一次「上下文注入」，列子集等于教错方向。
        raise ValidationError(
            "ui.show requires kind. Call platform action=ui.kinds first to read "
            "supported kinds and their required fields "
            "(file | asset | codeViewer | screenshot | web-embed | shell-page | "
            "collab-workflow | collabSubtaskTranscript | employeeProcess | "
            "sessionRuntime). To open a local file (md / code / image / video / audio / pdf) "
            "use kind=file with data.path."
        )
    # 【self-evolution-bot · 2026-11-21 · 第104轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：建签前先校验 kind 是否被支持（别名先归一，再查白名单）。
    # 为什么（本轮真机实测）：`ui.show(kind="not-a-kind")` 返回 ok:true 并真的 emit，
    #   而前端渲染层对未知 kind 走到末尾 return null —— 用户得到**空白页签**，
    #   原来那一页被顶掉。工具报成功、屏幕是空的，是这里最该拦的一类。
    # 判据：未知 kind 必须 ok:false 且文案点名可用清单 + 指路 ui.kinds；
    #   合法 kind（含内部 used 的 write/file/terminal）照旧放行 —— 见 KNOWN_KINDS 注释。
    from evoflow.stage.right_panel_kinds import is_known_kind, unknown_kind_message
    from evoflow.tools.builtins.stage_tool import _normalize_panel_kind

    _kind = _normalize_panel_kind(str(panel.get("kind") or ""))
    if not is_known_kind(_kind):
        raise ValidationError(unknown_kind_message(_kind))
    panel["kind"] = _kind
    return apply_right_panel(action="show", **panel)


def ui_update(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.tools.builtins.stage_tool import apply_right_panel

    panel = _ui_panel_args(args)
    if not panel.get("kind"):
        raise ValidationError("ui.update requires kind")
    # 同 ui.show：未知 kind 不许写进右栏（update 同样会建出空白签）。
    from evoflow.stage.right_panel_kinds import is_known_kind, unknown_kind_message
    from evoflow.tools.builtins.stage_tool import _normalize_panel_kind

    _kind = _normalize_panel_kind(str(panel.get("kind") or ""))
    if not is_known_kind(_kind):
        raise ValidationError(unknown_kind_message(_kind))
    panel["kind"] = _kind
    return apply_right_panel(action="update", **panel)


def ui_hide(_args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.tools.builtins.stage_tool import apply_right_panel

    return apply_right_panel(action="hide")


def ui_close(args: dict[str, Any]) -> dict[str, Any]:
    """关闭右栏里指定的**那一个**标签。

    【self-evolution-bot · 2026-11-20 · 第101轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增 platform action=ui.close。
    为什么（用户当场要求）：「或者是给它关掉」。此前只有 ui.hide 整栏收起，
      用户「只想关掉那一个、其它留着」做不到 —— 而前端 store 的 closeTab(key) 早就有了。
    与 hide 的区别：hide 收起整栏（签还在，展开又回来）；close 真的删掉那一个签。
    判据：close 后 tabCount 减 1；其它签的 key 原样保留；缺 key 时不静默，直接报错并指路。
    """
    from evoflow.tools.builtins.stage_tool import apply_right_panel

    key = _arg_str(args, "key", "tab_key", "activeKey", "active_key")
    if not key:
        from app.gateway.routers.stage_right_panel import read_right_stage_state as _read

        cur = _read()
        keys = [str((t or {}).get("key") or "") for t in (cur.get("tabs") or [])]
        raise ValidationError(
            "ui.close requires key (the tab key to close, e.g. 'shell-page:shell:/tasks'). "
            f"Read it from platform action=ui.current first. Current tabs: {keys or 'unknown'}. "
            "若要整栏收起请用 ui.hide。"
        )
    return apply_right_panel(action="close", key=key)


def ui_move(args: dict[str, Any]) -> dict[str, Any]:
    """把右栏某个标签移到另一个标签的位置（调整顺序）。

    【self-evolution-bot · 2026-11-20 · 第101轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增 platform action=ui.move。
    为什么（用户当场要求）：「或者给它调换位置」。前端 store 有 reorderTab(activeId, overId)，
      后端一个入口都没有 —— 用户只能自己拖。
    判据：move 必须同时给 key 与 target；完成后 tabCount 不变、两签先后顺序互换；
      两者相同时直接报错（别发一个必然无效果的指令）。
    """
    from evoflow.tools.builtins.stage_tool import apply_right_panel

    key = _arg_str(args, "key", "tab_key", "activeKey", "active_key")
    target = _arg_str(args, "target", "target_key", "over", "over_key")
    if not key or not target:
        from app.gateway.routers.stage_right_panel import read_right_stage_state as _read

        cur = _read()
        keys = [str((t or {}).get("key") or "") for t in (cur.get("tabs") or [])]
        raise ValidationError(
            "ui.move requires key (要移动的签) and target (移到哪个签的位置). "
            f"Both from platform action=ui.current → tabs[].key. Current tabs: {keys or 'unknown'}"
        )
    return apply_right_panel(action="move", key=key, target_key=target)


def ui_current(_args: dict[str, Any]) -> dict[str, Any]:
    """读用户当前右栏停在哪一页。

    【self-evolution-bot · 2026-11-20 · 第100轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增 platform action=ui.current。
    为什么（用户明确指出）：「你知道我当前右侧标签页是哪个吗？这个在你的管理体系里边能查到吗？」
      此前后端对右栏一无所知（``grep activeKey backend --include=*.py`` 命中 0 次），
      模型 ui.show 只能盲开：要么抢走用户正看的页面，要么把同一页开成第二个签。
    判据：``known=false`` 表示前端还没上报过（窗口没开/刚重启），
      此时**不许**假设「右栏是空的」，要把这份不确定性如实带回给模型。
    """
    from app.gateway.routers.stage_right_panel import read_right_stage_state

    data = read_right_stage_state()
    out = {**data, "action": "ui.current"}
    if not data.get("known"):
        out["hint"] = (
            "未知右栏状态：前端还没上报过（窗口可能没开或刚重启）。"
            "此时不要假设右栏为空——若要开面板，优先用 ui.show 而非 ui.update，"
            "避免对着不存在的签更新。"
        )
    return out


def ui_kinds(_args: dict[str, Any]) -> dict[str, Any]:
    """右栏支持哪些类型、每种必需字段是什么、谁能触发。

    【self-evolution-bot · 2026-11-20 · 第87轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增 platform action=ui.kinds，把「右栏能开什么、怎么传参」暴露给模型。
    为什么：用户要求「模型展开前应先读一下当前支持什么类型、这些类型怎么展开」。
    以前这份知识只存在于前端 render 分支和后端零散 if 里，模型只能猜；猜错就被
    后端 reject 一个回合。现在模型先查这张表，再按 example 调 ui.show。
    数据源是 stage/right_panel_kinds.py 唯一真源，与校验/前端同源。
    """
    from evoflow.stage.right_panel_kinds import (
        AUTO_OPEN_ACTIONS,
        READ_ONLY_ACTIONS,
        kind_specs,
    )

    kinds = [spec for spec in kind_specs() if spec.get("kind") != "artifacts"]
    return {
        "ok": True,
        "action": "ui.kinds",
        "count": len(kinds),
        "kinds": kinds,
        "autoOpenActions": sorted(AUTO_OPEN_ACTIONS),
        "readOnlyActions": sorted(READ_ONLY_ACTIONS),
        "rules": {
            "auto": "只有 autoOpenActions 里的动作会自动展开右栏；只读动作永不自动弹。",
            # 【self-evolution-bot · 2026-12-05 · 第142轮 · 模型:Xing4.1-Preview】
            # 改了什么：agent 规则由「用户点了才展开」改为写清 expand=true 的三个
            #   触发条件与反例。
            # 为什么：与 platform_actions.py 的 ui.show 描述同一次修复——旧文案
            #   教模型永不撑开，13:21:43 现网日志里 agent 开面板 collapsed=True
            #   就是这条文案的直接后果（实测带 expand=true 0.5s 内撑开）。
            "agent": (
                "ui.show 属于「申请展示」：不传 expand 时只写标签、不撑开右栏"
                "（尊重用户收起意图）；传 expand=true 才会撑开。"
                "何时传 expand=true：① 用户明确要求「打开/给我看」；"
                "② 用户右栏当前没有任何面板（before.collapsed=true 且 tabs=0，"
                "此时不撑开等于白开）；③ 用户主动让你展示刚产出的内容。"
                "反例：用户正盯着一页时不要传，那会抢视线。"
            ),
            "user": "用户亲手点的才会强制撑开（forceExpand）。",
            "artifacts": "已退役，勿用；产物走侧栏 Info Rail。",
            # 【self-evolution-bot · 2026-11-22 · 第122轮 · 模型:deepseek-v4.1-flash】
            # 改了什么：在模型能看到的第一手规则里点明 xiaomi 不走 ui.show。
            # 为什么：xiaomi 不在契约表（RIGHT_PANEL_KINDS），只在 FRONTEND_ONLY_KINDS，
            #   所以 ui.kinds 的 kinds 数组里根本没有它；但模型在别处见过 'xiaomi' 这个字，
            #   就会去猜 uuid/primary、去 ui.show 一个它。第121轮已在 apply_right_panel
            #   拦成 ok:false，但那是「撞了才知道」；规则里先说清，模型第一轮就能走对。
            #   这是「报错文案与工具描述也是上下文注入」的同一条判据：
            #   悄悄省掉不如明写，省掉的那句会变成别人多绕的一轮。
            "xiaomi": (
                "小V 不是可申请的普通标签：它是 workspace 级常驻单例（id 固定 global），"
                "必须走 platform action=ui.panel op=action name=openXiaomi"
                "（voiceMode=true 进语音全屏，showRightStage=false 只进左侧语音域）。"
                "ui.show kind=xiaomi 会被拒。"
            ),
        },
    }




def ui_panel(args: dict[str, Any]) -> dict[str, Any]:
    """Drive the main desktop window via ``/main-cdp/*`` (not the embed browser).

    Requires EvoFlow desktop. Optional auth: env ``EVOFLOW_PANEL_CDP_TOKEN`` or
    ``~/.evoflow/panel-cdp-token``.
    """
    from evoflow.tools.builtins.panel_engine import panel_request

    op = _arg_str(args, "op", "action", "cmd").lower()
    if not op:
        raise ValidationError(
            "ui.panel requires op: snapshot|page_dump|click|fill|type|scroll|state|focus|action|ax|screenshot|cdp|ws"
        )

    def _params_obj() -> dict[str, Any]:
        raw = args.get("params")
        if isinstance(raw, dict):
            return dict(raw)
        if isinstance(raw, str) and raw.strip():
            import json as _json

            try:
                loaded = _json.loads(raw)
            except Exception as exc:
                raise ValidationError(f"params must be a JSON object: {exc}") from exc
            if not isinstance(loaded, dict):
                raise ValidationError("params must be a JSON object")
            return loaded
        return {}

    if op in ("page_dump", "pagedump", "debug_snapshot", "debug"):
        body: dict[str, Any] = {}
        if args.get("max_turns") is not None or args.get("maxTurns") is not None:
            body["maxTurns"] = int(args.get("max_turns") or args.get("maxTurns") or 30)
        if args.get("max_chars_per_turn") is not None or args.get("maxCharsPerTurn") is not None:
            body["maxCharsPerTurn"] = int(
                args.get("max_chars_per_turn") or args.get("maxCharsPerTurn") or 1200
            )
        if _arg_bool(args, "include_offscreen", False) or _arg_bool(args, "includeOffscreen", False):
            body["includeOffscreen"] = True
        env = panel_request("POST", "page-dump", body=body or None)
        # Installed builds may lack /main-cdp/page-dump — fall back to evaluate dump.
        if (
            isinstance(env, dict)
            and not env.get("ok")
            and str(env.get("code") or "") in {"capability_unsupported", "execution_error"}
        ):
            from evoflow.tools.builtins.panel_engine import build_page_dump_evaluate_expr

            expr = build_page_dump_evaluate_expr(
                max_turns=int(body.get("maxTurns") or 30),
                max_chars_per_turn=int(body.get("maxCharsPerTurn") or 1200),
            )
            env = panel_request("POST", "evaluate", body={"expression": expr})
        if isinstance(env, dict) and env.get("ok"):
            result = env.get("result")
            dump = result if isinstance(result, dict) else {}
            if isinstance(result, dict) and "transcript" not in result and isinstance(result.get("result"), dict):
                dump = result["result"]
            text = str(dump.get("transcript") or "").strip()
            if text:
                env = {
                    **env,
                    "result": dump,
                    "text": text,
                    "action": "ui.panel",
                    "op": "page_dump",
                    "hint": "排查用页面快照：text 是当前可见对话区正文；完整 turns 见 result.turns。",
                }
            else:
                env = {**env, "action": "ui.panel", "op": "page_dump"}
        return env if isinstance(env, dict) else {"ok": False, "error": "bad response", "action": "ui.panel"}

    if op == "snapshot":
        body: dict[str, Any] = {}
        if args.get("max_elements") is not None or args.get("maxElements") is not None:
            body["maxElements"] = int(args.get("max_elements") or args.get("maxElements") or 150)
        if _arg_bool(args, "include_hidden", False) or _arg_bool(args, "includeHidden", False):
            body["includeHidden"] = True
        mode = _arg_str(args, "mode").lower()
        if mode in ("page", "debug", "dump"):
            body["mode"] = mode
        if args.get("max_turns") is not None or args.get("maxTurns") is not None:
            body["maxTurns"] = int(args.get("max_turns") or args.get("maxTurns") or 30)
        env = panel_request("POST", "snapshot", body=body or None)
        # Compact text for the model when elements are present
        result = env.get("result") if isinstance(env, dict) else None
        snap = result if isinstance(result, dict) else {}
        if isinstance(result, dict) and "elements" not in result and isinstance(result.get("result"), dict):
            snap = result["result"]
        elements = snap.get("elements") if isinstance(snap, dict) else None
        if env.get("ok") and isinstance(elements, list):
            lines = [
                f"URL: {snap.get('url') or ''}",
                f"Title: {snap.get('title') or ''}",
                f"Elements ({len(elements)}" + (" truncated" if snap.get("truncated") else "") + "):",
            ]
            for el in elements[:150]:
                if not isinstance(el, dict):
                    continue
                ref = el.get("ref") or "?"
                role = el.get("role") or el.get("tag") or ""
                name = str(el.get("name") or el.get("text") or "").replace("\n", " ")[:80]
                line = f"  [{ref}] {role}"
                if name:
                    line += f' "{name}"'
                if el.get("inViewport") is False:
                    line += " (out of view)"
                lines.append(line)
            env = {**env, "text": "\n".join(lines), "action": "ui.panel", "op": op}
        else:
            env = {**env, "action": "ui.panel", "op": op} if isinstance(env, dict) else env
        return env if isinstance(env, dict) else {"ok": False, "error": "bad response", "action": "ui.panel"}

    if op == "click":
        ref = _arg_str(args, "ref").lstrip("@")
        if not ref:
            raise ValidationError("ui.panel op=click requires ref (e.g. e2 from snapshot)")
        env = panel_request("POST", "click", body={"ref": ref})
        return {**env, "action": "ui.panel", "op": op}

    if op == "fill":
        ref = _arg_str(args, "ref").lstrip("@")
        if not ref:
            raise ValidationError("ui.panel op=fill requires ref")
        clear = True if "clear" not in args else _arg_bool(args, "clear", True)
        env = panel_request(
            "POST",
            "fill",
            body={"ref": ref, "text": str(args.get("text") or ""), "clear": clear},
        )
        return {**env, "action": "ui.panel", "op": op}

    if op == "type":
        ref = _arg_str(args, "ref").lstrip("@")
        if not ref:
            raise ValidationError("ui.panel op=type requires ref")
        env = panel_request("POST", "type", body={"ref": ref, "text": str(args.get("text") or "")})
        return {**env, "action": "ui.panel", "op": op}

    if op == "scroll":
        body = {}
        ref = _arg_str(args, "ref").lstrip("@")
        if ref:
            body["ref"] = ref
        direction = _arg_str(args, "direction")
        if direction:
            body["direction"] = direction.lower()
        if args.get("amount") is not None:
            body["amount"] = int(args.get("amount") or 0)
        if args.get("x") is not None:
            body["x"] = float(args["x"])
        if args.get("y") is not None:
            body["y"] = float(args["y"])
        env = panel_request("POST", "scroll", body=body)
        return {**env, "action": "ui.panel", "op": op}

    if op == "state":
        env = panel_request("GET", "state")
        return {**env, "action": "ui.panel", "op": op}

    if op == "focus":
        # 用户当前界面焦点 + 近期点击/路由留痕（与 GET state 的 focus/recentActivity 同源）
        env = panel_request("GET", "state")
        if isinstance(env, dict) and env.get("ok"):
            result = env.get("result") if isinstance(env.get("result"), dict) else {}
            focus = result.get("focus") if isinstance(result, dict) else None
            recent = result.get("recentActivity") if isinstance(result, dict) else None
            return {
                "ok": True,
                "action": "ui.panel",
                "op": "focus",
                "result": {
                    "focus": focus,
                    "recentActivity": recent if isinstance(recent, list) else [],
                    "route": result.get("route") if isinstance(result, dict) else None,
                    "selectedSessionKey": (
                        result.get("selectedSessionKey") if isinstance(result, dict) else None
                    ),
                },
                "text": (
                    "Current UI focus + recent user activity. "
                    "Use this to know which page/entity the user is on."
                ),
            }
        return {**(env if isinstance(env, dict) else {"ok": False, "error": str(env)}), "action": "ui.panel", "op": "focus"}

    if op == "action":
        name = _arg_str(args, "name", "action_name", "panel_action")
        if not name:
            raise ValidationError(
                "ui.panel op=action requires name "
                "(navigate|openXiaomi|sendMessage|selectSession|setComposerText|focusComposer|"
                "openRightStage|employeeChatSend)"
            )
        params = _params_obj()
        text = str(args.get("text") or "").strip()
        if text and "text" not in params and "message" not in params:
            params["text"] = text
        # Flat alias fields for navigate / selectSession
        for key in ("path", "hash", "route", "sessionKey", "key", "surface", "kind"):
            if key in args and key not in params and args.get(key) not in (None, ""):
                params[key] = args.get(key)
        # 【self-evolution-bot · 2026-11-22 · 第122轮 · 模型:deepseek-v4.1-flash】
        # 改了什么：op=action 的平铺别名表补 voiceMode / showRightStage / navigateToChat，
        #   三个布尔统一经 _arg_bool 归一后再转发。
        # 为什么（本轮为对齐「语音侧开栏 vs ui.show 开栏」逐层比对时挖到）：
        #   面板 API 的 openXiaomi 分支读的是 params.voiceMode === true /
        #   params.showRightStage !== false / params.navigateToChat !== false
        #   （evopanel/src/lib/panel-cdp/panel-api.ts:332），
        #   而这里只转发 path/hash/route/sessionKey/key/surface/kind 七个键 ——
        #   模型平铺写 `name=openXiaomi voiceMode=true` 会被静默丢掉，
        #   小V 只开文字侧栏、不进语音全屏，回执却是 ok:true。
        #   这正是「两边不是同一套」最实际的缺口：不是渲染不同，是同一个入口
        #   驱动不出语音态。
        # 判据：三个参数任一平铺传入，都必须原样落到 body.params 且类型为 bool。
        for key in ("voiceMode", "showRightStage", "navigateToChat"):
            if key in args and key not in params and args.get(key) is not None:
                params[key] = _arg_bool(args, key)
        env = panel_request("POST", "action", body={"action": name, "params": params})
        return {**env, "action": "ui.panel", "op": op}

    if op == "ax":
        env = panel_request("GET", "ax")
        return {**env, "action": "ui.panel", "op": op}

    if op == "screenshot":
        env = panel_request("GET", "screenshot")
        # Strip huge base64 from default return; keep a short note
        if isinstance(env, dict) and env.get("ok"):
            result = env.get("result")
            data_b64 = None
            if isinstance(result, dict):
                data_b64 = result.get("data")
                if data_b64 is None and isinstance(result.get("result"), dict):
                    data_b64 = result["result"].get("data")
            if data_b64:
                return {
                    "ok": True,
                    "action": "ui.panel",
                    "op": op,
                    "hasImage": True,
                    "bytesApprox": int(len(str(data_b64)) * 3 / 4),
                    "hint": (
                        "Screenshot captured via CDP. Prefer op=snapshot for readable refs; "
                        "raw base64 omitted from tool result to protect context."
                    ),
                    "data": data_b64 if _arg_bool(args, "include_data", False) else None,
                }
        return {**(env if isinstance(env, dict) else {"ok": False, "error": str(env)}), "action": "ui.panel", "op": op}

    if op == "cdp":
        method = _arg_str(args, "method", "cdp_method")
        if not method:
            raise ValidationError("ui.panel op=cdp requires method (e..find Runtime.evaluate)")
        env = panel_request("POST", "cdp", body={"method": method, "params": _params_obj()})
        return {**env, "action": "ui.panel", "op": op}

    if op == "ws":
        env = panel_request("GET", "ws")
        return {**env, "action": "ui.panel", "op": op}

    raise ValidationError(
        f"unsupported ui.panel op={op!r}; "
        "use snapshot|page_dump|click|fill|type|scroll|state|action|ax|screenshot|cdp|ws"
    )



# ── extensions（Agent应用 / UI 扩展；侧栏 #/extensions）─────────────────────


def _map_extension_error(exc: Exception) -> None:
    from evoflow.admin.errors import NotFoundError
    from evoflow.admin.ui_extensions_registry import (
        ExtensionIOError,
        ExtensionNotFoundError,
        ExtensionValidationError,
    )

    if isinstance(exc, ExtensionNotFoundError):
        raise NotFoundError(str(exc)) from exc
    if isinstance(exc, (ExtensionValidationError, ExtensionIOError)):
        raise ValidationError(str(exc)) from exc
    raise exc


def _remote_extension_manifest(
    *, ext_id: str, name: str, entry: str, suite: str | None = None
) -> dict[str, Any]:
    from evoflow.admin.ui_extensions_registry import build_remote_extension_manifest

    return build_remote_extension_manifest(
        ext_id=ext_id, name=name, entry=entry, suite=suite
    )


def extensions_list(args: dict[str, Any]) -> dict[str, Any]:
    """列出 Agent应用；默认只给摘要，``include_manifest=true`` 才带整份 manifest。

    【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增 ``include_manifest`` 开关，默认 False 时不返回完整 ``manifest``，
    改为 ``manifestKeys`` / ``manifestBytes`` / ``name`` / ``description`` / ``ui`` /
    ``service.mode`` 等摘要字段；传 ``include_manifest=true`` 逐字还原旧输出。
    为什么：现网 11 个扩展实测返回 **19867 字节**，其中 ``extensions`` 占 13068，
    而单个 manifest 里 ``service.start.default`` 与 ``service.start.windows``
    重复、``bridge``/``permissions``/``schema``/``icon`` 这些**列表页根本不用**的
    部署细节占了七成。反问「装了哪些 Agent应用」不该顺带灌 13KB 启动参数，
    要单看详情有 ``extensions.get``，要全量有开关。
    """
    from evoflow.admin.ui_extensions_registry import read_registry, registry_path

    try:
        rows = read_registry()
    except Exception as exc:
        _map_extension_error(exc)
        raise
    include_manifest = _arg_bool(args, "include_manifest", False)
    if not include_manifest:
        slim: list[dict[str, Any]] = []
        for row in rows:
            manifest = row.get("manifest") if isinstance(row.get("manifest"), dict) else {}
            service = manifest.get("service") if isinstance(manifest.get("service"), dict) else {}
            slim.append(
                {
                    "id": row.get("id") or manifest.get("id"),
                    "name": manifest.get("name") or row.get("id"),
                    "version": manifest.get("version"),
                    "enabled": row.get("enabled"),
                    "description": manifest.get("description") or "",
                    "ui": manifest.get("ui") or None,
                    "serviceMode": service.get("mode") or "none",
                    "manifestKeys": sorted(manifest.keys()),
                    "manifestBytes": len(json.dumps(manifest, ensure_ascii=False, default=str).encode()),
                    "install_path": row.get("install_path"),
                    "installed_at": row.get("installed_at"),
                    "source": row.get("source"),
                }
            )
        return {
            "ok": True,
            "extensions": slim,
            "count": len(slim),
            "registry_path": str(registry_path()),
            "full": False,
            "note": "默认只给摘要；完整 manifest 传 include_manifest=true，单个详情用 extensions.get。",
        }
    return {
        "ok": True,
        "extensions": rows,
        "count": len(rows),
        "registry_path": str(registry_path()),
        "full": True,
    }


def extensions_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.errors import NotFoundError
    from evoflow.admin.ui_extensions_registry import get_row

    ext_id = _arg_str(args, "id", "ext_id", "extension_id")
    if not ext_id:
        raise ValidationError("id is required")
    try:
        row = get_row(ext_id)
    except Exception as exc:
        _map_extension_error(exc)
        raise
    if row is None:
        raise NotFoundError(f"扩展不存在: {ext_id}")
    manifest = row.get("manifest") if isinstance(row.get("manifest"), dict) else {}
    return {"ok": True, "extension": row, "id": ext_id, "name": _arg_str(manifest, "name") or ext_id}


def extensions_install(args: dict[str, Any]) -> dict[str, Any]:
    """Install Agent应用: local ``path``, remote ``id``+``url``/``entry``,
    portal batch (``base_url``+``menus``/``text``), or ``manifest``(+``install_path``)."""
    from pathlib import Path

    from evoflow.admin.ui_extensions_registry import (
        read_manifest_from_dir,
        register_directory,
        register_portal_secondary_menus,
        upsert_row,
    )

    path = _arg_str(args, "path")
    manifest = _arg_json_value(args, "manifest")
    install_path = _arg_str(args, "install_path", "installPath")
    entry = _arg_str(args, "url", "entry", "entry_url")
    ext_id = _arg_str(args, "id", "ext_id", "extension_id")
    name = _arg_str(args, "name")
    suite = _arg_str(args, "suite") or None
    base_url = _arg_str(args, "base_url", "baseUrl", "portal")
    menus_text = _arg_str(args, "menus_text", "text", "menusText")
    menus = _arg_json_value(args, "menus")
    id_prefix = _arg_str(args, "id_prefix", "idPrefix", "prefix")
    link = args.get("link")
    source = _arg_str(args, "source") or None

    try:
        if base_url and (menus_text or isinstance(menus, list)):
            out = register_portal_secondary_menus(
                base_url=base_url,
                text=menus_text,
                menus=menus if isinstance(menus, list) else None,
                id_prefix=id_prefix,
                source=source or "remote-portal",
            )
            return {
                "ok": True,
                "installed": True,
                "portal": True,
                "suite": out.get("suite"),
                "count": out.get("count"),
                "ids": out.get("ids"),
                "extensions": out.get("extensions"),
            }
        if path:
            src = Path(path).expanduser()
            # Validate early for clearer errors; register_directory re-reads.
            read_manifest_from_dir(src)
            link_flag = None if link is None else _arg_bool(args, "link", False)
            row = register_directory(src, link=link_flag, source=source)
        elif isinstance(manifest, dict):
            if not install_path:
                ui = manifest.get("ui") if isinstance(manifest.get("ui"), dict) else {}
                install_path = str(ui.get("entry") or "").strip()
            if not install_path:
                raise ValidationError("manifest 安装须提供 install_path（或 manifest.ui.entry）")
            row = upsert_row(manifest, install_path, source or "api")
        elif ext_id and entry:
            built = _remote_extension_manifest(
                ext_id=ext_id, name=name, entry=entry, suite=suite
            )
            row = upsert_row(built, entry, source or "remote")
        else:
            raise ValidationError(
                "须提供 path（本地目录）、或 id+url/entry（远程入口）、"
                "或 base_url+menus/text（域名二级菜单）、或 manifest（+install_path）"
            )
    except Exception as exc:
        _map_extension_error(exc)
        raise

    mid = str(row.get("id") or ext_id or "")
    mname = _arg_str(row.get("manifest") or {}, "name") or mid
    return {"ok": True, "extension": row, "id": mid, "name": mname, "installed": True}


def extensions_enable(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.ui_extensions_registry import set_enabled

    ext_id = _arg_str(args, "id", "ext_id", "extension_id")
    if not ext_id:
        raise ValidationError("id is required")
    try:
        out = set_enabled(ext_id, enabled=_arg_bool(args, "enabled", True))
    except Exception as exc:
        _map_extension_error(exc)
        raise
    return {"ok": True, **out, "name": ext_id}


def extensions_uninstall(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.ui_extensions_registry import remove_row

    ext_id = _arg_str(args, "id", "ext_id", "extension_id")
    if not ext_id:
        raise ValidationError("id is required")
    try:
        row = remove_row(ext_id)
    except Exception as exc:
        _map_extension_error(exc)
        raise
    return {"ok": True, "id": ext_id, "uninstalled": True, "extension": row, "name": ext_id}


# ── plugins（ZCode 兼容插件市场：安装/启停/市场）────────────────────────────


def _plugins_service():
    from evoflow.plugins.service import PluginManagementService
    from evoflow.plugins.storage import resolve_storage_root

    return PluginManagementService(resolve_storage_root())


def _map_plugin_error(exc: Exception) -> None:
    from evoflow.admin.errors import NotFoundError
    from evoflow.plugins.manifest import PluginManifestError
    from evoflow.plugins.sources import PluginSourceError

    if isinstance(exc, (PluginManifestError, PluginSourceError)):
        msg = str(exc)
        lowered = msg.lower()
        if "not found" in lowered or "not installed" in lowered:
            raise NotFoundError(msg) from exc
        raise ValidationError(msg) from exc
    raise exc


def plugins_overview(args: dict[str, Any]) -> dict[str, Any]:
    """插件总览；默认把「可装」与「已装」里逐字重复的字段去掉，``full=true`` 还原。

    【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增 ``full`` 开关（默认 False）。为 False 时从 ``availablePlugins[]``
    的 ``listing`` 里删掉与父级 **逐字相同** 的 ``description`` / ``displayName``
    （父级 ``description`` / ``name`` 已有），从 ``installedPlugins[]`` 的同上两处
    以及与其在 ``availablePlugins`` 中同 id 条目重复的 ``listing``。``full=true``
    返回 service 原样（逐字还原）。
    为什么：现网实测本动作 **11248 字节**（availablePlugins 4349 + installedPlugins
    6445），其中 ``listing`` 共 3660 字节、**1978 字节是与父级字段逐字重复的同一句话**；
    9 个插件的 available/installed 两个数组装的是同一个 id 集合（实测 installed 是
    available 的子集，无差异项），同一份 ``listing`` 被序列化了两遍。宿主面板读的是
    Gateway 的 ``/plugins`` 路由（``_plugins_service().overview()`` 原文），不受影响。
    """
    try:
        data = _plugins_service().overview()
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    if _arg_bool(args, "full", False):
        return {"ok": True, **data}

    def _slim(item: dict[str, Any], drop_listing: bool = False) -> dict[str, Any]:
        out = dict(item)
        listing = out.get("listing")
        if isinstance(listing, dict):
            listing = dict(listing)
            if drop_listing:
                out.pop("listing", None)
            else:
                if listing.get("description") == out.get("description"):
                    listing.pop("description", None)
                if listing.get("displayName") == out.get("name"):
                    listing.pop("displayName", None)
                if listing:
                    out["listing"] = listing
                else:
                    out.pop("listing", None)
        return out

    available = [_slim(item) for item in (data.get("availablePlugins") or []) if isinstance(item, dict)]
    avail_ids = {item.get("id") for item in available}
    installed = [
        _slim(item, drop_listing=item.get("id") in avail_ids)
        for item in (data.get("installedPlugins") or [])
        if isinstance(item, dict)
    ]
    out = {"ok": True, **data, "availablePlugins": available, "installedPlugins": installed}
    out["note"] = "default 已去掉与父级逐字重复的 listing 字段；需要与 service 逐字一致传 full=true。"
    return out


def plugins_list(_args: dict[str, Any]) -> dict[str, Any]:
    try:
        data = _plugins_service().list_plugins()
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    return {"ok": True, **data}


def plugins_describe(args: dict[str, Any]) -> dict[str, Any]:
    marketplace = _arg_str(args, "marketplace", "marketplace_id")
    name = _arg_str(args, "name", "pluginName", "plugin_name")
    if not marketplace or not name:
        raise ValidationError("marketplace and name are required")
    try:
        data = _plugins_service().describe_plugin(marketplace, name)
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    return {"ok": True, **data, "name": name, "marketplace": marketplace}


def plugins_install(args: dict[str, Any]) -> dict[str, Any]:
    marketplace = _arg_str(args, "marketplace", "marketplace_id")
    name = _arg_str(args, "pluginName", "plugin_name", "name")
    scope = _arg_str(args, "scope") or "user"
    if not marketplace or not name:
        raise ValidationError("marketplace and pluginName/name are required")
    try:
        data = _plugins_service().install_plugin(marketplace, name, scope)
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    plugin_id = f"{name}@{marketplace}"
    return {"ok": True, **data, "id": plugin_id, "name": name, "pluginId": plugin_id}


def plugins_enable(args: dict[str, Any]) -> dict[str, Any]:
    plugin_id = _arg_str(args, "pluginId", "plugin_id", "id")
    if not plugin_id:
        raise ValidationError("pluginId is required（形如 name@marketplace）")
    try:
        data = _plugins_service().set_plugin_enabled(plugin_id, _arg_bool(args, "enabled", True))
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    return {"ok": True, **data, "id": plugin_id, "name": plugin_id}


def plugins_update(args: dict[str, Any]) -> dict[str, Any]:
    plugin_id = _arg_str(args, "pluginId", "plugin_id", "id")
    if not plugin_id:
        raise ValidationError("pluginId is required")
    try:
        data = _plugins_service().update_plugin(plugin_id)
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    return {"ok": True, **data, "id": plugin_id, "name": plugin_id}


def plugins_restore(args: dict[str, Any]) -> dict[str, Any]:
    plugin_id = _arg_str(args, "pluginId", "plugin_id", "id")
    if not plugin_id:
        raise ValidationError("pluginId is required")
    try:
        data = _plugins_service().restore_builtin_plugin(plugin_id)
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    return {"ok": True, **data, "id": plugin_id, "name": plugin_id}


def plugins_uninstall(args: dict[str, Any]) -> dict[str, Any]:
    plugin_id = _arg_str(args, "pluginId", "plugin_id", "id")
    if not plugin_id:
        raise ValidationError("pluginId is required")
    if "removeCache" in args:
        remove_cache = _arg_bool(args, "removeCache", True)
    elif "remove_cache" in args:
        remove_cache = _arg_bool(args, "remove_cache", True)
    else:
        remove_cache = True
    try:
        data = _plugins_service().uninstall_plugin(plugin_id, remove_cache)
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    return {"ok": True, **data, "id": plugin_id, "name": plugin_id, "uninstalled": True}


def plugins_marketplace_add(args: dict[str, Any]) -> dict[str, Any]:
    source = _arg_str(args, "source")
    if not source:
        raise ValidationError("source is required（URL / git / owner/repo / 本地路径）")
    try:
        record, diagnostics = _plugins_service().add_marketplace(source)
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    return {
        "ok": True,
        "marketplace": {"id": record.id, "name": record.name, "source": record.source},
        "id": record.id,
        "name": record.name,
        "diagnostics": [d.to_json() if hasattr(d, "to_json") else d for d in (diagnostics or [])],
    }


def plugins_marketplace_remove(args: dict[str, Any]) -> dict[str, Any]:
    marketplace_id = _arg_str(args, "marketplace", "marketplace_id", "id")
    if not marketplace_id:
        raise ValidationError("marketplace id is required")
    try:
        _plugins_service().remove_marketplace(marketplace_id)
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    return {"ok": True, "id": marketplace_id, "name": marketplace_id, "removed": True}


def plugins_marketplace_refresh(args: dict[str, Any]) -> dict[str, Any]:
    marketplace_id = _arg_str(args, "marketplace", "marketplace_id", "id") or None
    try:
        updated, diagnostics = _plugins_service().refresh_marketplace(marketplace_id)
    except Exception as exc:
        _map_plugin_error(exc)
        raise
    return {
        "ok": True,
        "marketplaces": [{"id": r.id, "name": r.name, "pluginCount": r.pluginCount} for r in (updated or [])],
        "id": marketplace_id or "",
        "diagnostics": [d.to_json() if hasattr(d, "to_json") else d for d in (diagnostics or [])],
    }


# ── org（资源包 / Organization Pack）─────────────────────────────────────────


def _org_source_from_args(args: dict[str, Any]) -> dict[str, Any]:
    source = _arg_json_value(args, "source")
    if isinstance(source, dict) and source:
        out = dict(source)
        st = str(out.get("type") or "path").strip() or "path"
        out["type"] = st
        return out
    path = _arg_str(args, "path")
    url = _arg_str(args, "url")
    if path:
        is_zip = _arg_bool(args, "zip", False) or path.lower().endswith(".zip")
        src_type = "market_path" if _arg_bool(args, "market", False) else ("zip_path" if is_zip else "path")
        out = {"type": src_type, "path": path}
        repo = _arg_str(args, "repo")
        if repo:
            out["repo"] = repo
        return out
    if url:
        return {"type": "zip_url", "url": url, "repo": _arg_str(args, "repo") or None}
    raise ValidationError("须提供 source 对象，或 path / url")


def _org_install_options(args: dict[str, Any]) -> dict[str, Any]:
    options = _arg_json_value(args, "options")
    opts: dict[str, Any] = dict(options) if isinstance(options, dict) else {}
    prefix = _arg_str(args, "id_prefix", "idPrefix")
    if prefix:
        opts["id_prefix"] = prefix
    conflict = _arg_str(args, "conflict", "conflict_policy", "conflictPolicy")
    if conflict:
        opts["conflict_policy"] = conflict
    return opts


def org_preflight(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.organizations.installer import preflight_organization

    return {
        "ok": True,
        **preflight_organization(
            source=_org_source_from_args(args),
            workspace_path=_arg_str(args, "workspace_path", "workspace") or None,
            options=_org_install_options(args) or None,
        ),
    }


def org_install(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.organizations.installer import OrganizationInstallError, install_organization

    try:
        data = install_organization(
            source=_org_source_from_args(args),
            workspace_path=_arg_str(args, "workspace_path", "workspace") or None,
            options=_org_install_options(args) or None,
        )
    except OrganizationInstallError as exc:
        raise ValidationError(f"{exc}（rolled_back={getattr(exc, 'rolled_back', None)}）") from exc
    oid = _arg_str(data if isinstance(data, dict) else {}, "org_instance_id", "id")
    return {"ok": True, **(data if isinstance(data, dict) else {"result": data}), "id": oid, "name": oid}


def org_list(args: dict[str, Any]) -> dict[str, Any]:
    """列出资源包实例；默认不逐条回整份 ``manifest``（换 ``manifestKeys/Bytes``）。

    【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：新增 ``include_manifest`` 开关（默认 False）。为 False 时每条实例的
    ``manifest`` 换成 ``manifestKeys`` + ``manifestBytes``；``include_manifest=true``
    逐字还原。
    为什么：现网 6 个实例实测返回 **9024 字节**，``manifest`` 一项 **4432（49%）**；
    ``org.list`` 的问题是「装了哪些包、什么状态」，包清单正文是 ``org.get`` 的事。
    """
    from evoflow.organizations.registry import list_org_instances

    status = _arg_str(args, "status") or "active"
    if status == "all":
        status = ""
    items = list_org_instances(status=status or None)
    if _arg_bool(args, "include_manifest", False):
        return {"ok": True, "items": items, "count": len(items), "full": True}
    slim: list[Any] = []
    for row in items or []:
        if not isinstance(row, dict):
            slim.append(row)
            continue
        copy = dict(row)
        manifest = copy.pop("manifest", None)
        if isinstance(manifest, dict):
            copy["manifestKeys"] = sorted(manifest.keys())
            copy["manifestBytes"] = len(
                json.dumps(manifest, ensure_ascii=False, default=str).encode()
            )
        slim.append(copy)
    return {
        "ok": True,
        "items": slim,
        "count": len(slim),
        "full": False,
        "note": "默认不回 manifest 正文（只给键与体积）；要整份传 include_manifest=true 或 org.get。",
    }


def org_get(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.errors import NotFoundError
    from evoflow.organizations.registry import get_org_instance

    oid = _arg_str(args, "org_instance_id", "id", "org_id")
    if not oid:
        raise ValidationError("org_instance_id is required")
    inst = get_org_instance(oid)
    if not inst:
        raise NotFoundError(f"Organization not found: {oid}")
    pack = inst.get("pack") if isinstance(inst.get("pack"), dict) else {}
    name = _arg_str(inst, "name") or _arg_str(pack, "name") or oid
    return {"ok": True, "organization": inst, "id": oid, "name": name}


def org_uninstall(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.organizations.installer import OrganizationInstallError, uninstall_organization

    oid = _arg_str(args, "org_instance_id", "id", "org_id")
    if not oid:
        raise ValidationError("org_instance_id is required")
    options = _arg_json_value(args, "options")
    opts: dict[str, Any] = dict(options) if isinstance(options, dict) else {}
    if "keep_primitives" in args:
        opts["keep_primitives"] = _arg_bool(args, "keep_primitives", False)
    elif "keepPrimitives" in args:
        opts["keep_primitives"] = _arg_bool(args, "keepPrimitives", False)
    if "delete_workspace" in args or "deleteWorkspace" in args:
        delete_ws = (
            _arg_bool(args, "delete_workspace", False)
            if "delete_workspace" in args
            else _arg_bool(args, "deleteWorkspace", False)
        )
        opts["keep_workspace"] = not delete_ws
    elif "keep_workspace" in args:
        opts["keep_workspace"] = _arg_bool(args, "keep_workspace", False)
    elif "keepWorkspace" in args:
        opts["keep_workspace"] = _arg_bool(args, "keepWorkspace", False)
    if "keep_knowledge" in args:
        opts["keep_knowledge"] = _arg_bool(args, "keep_knowledge", False)
    elif "keepKnowledge" in args:
        opts["keep_knowledge"] = _arg_bool(args, "keepKnowledge", False)
    elif "keep_vault_data" in args:
        opts["keep_knowledge"] = _arg_bool(args, "keep_vault_data", False)
    elif "keepVaultData" in args:
        opts["keep_knowledge"] = _arg_bool(args, "keepVaultData", False)
    try:
        data = uninstall_organization(oid, options=opts or None)
    except OrganizationInstallError as exc:
        raise ValidationError(str(exc)) from exc
    return {"ok": True, **(data if isinstance(data, dict) else {}), "id": oid, "name": oid, "uninstalled": True}


def org_export(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.organizations.export import OrganizationExportError, export_organization

    pack = _arg_json_value(args, "pack")
    if not isinstance(pack, dict):
        pack = {
            "id": _arg_str(args, "pack_id", "id") or "exported-pack",
            "name": _arg_str(args, "pack_name", "name") or "导出的资源包",
            "version": _arg_str(args, "version") or "1.0.0",
        }
    include = _arg_json_value(args, "include")
    if not isinstance(include, dict):
        employees = _arg_str(args, "employees", "employee_codes")
        apps = _arg_str(args, "apps", "app_ids")
        include = {
            "employee_codes": [x.strip() for x in employees.split(",") if x.strip()] if employees else [],
            "app_ids": [x.strip() for x in apps.split(",") if x.strip()] if apps else [],
        }
    output = _arg_json_value(args, "output")
    if not isinstance(output, dict):
        out_dir = _arg_str(args, "output_dir", "dir", "output")
        if not out_dir:
            raise ValidationError("output.dir / output_dir is required")
        output = {"dir": out_dir, "zip": _arg_bool(args, "zip", False)}
    try:
        data = export_organization(pack=pack, include=include, output=output)
    except OrganizationExportError as exc:
        raise ValidationError(str(exc)) from exc
    return {"ok": True, **(data if isinstance(data, dict) else {}), "name": pack.get("name") or pack.get("id")}


def org_market_catalog(_args: dict[str, Any]) -> dict[str, Any]:
    """资源市场目录（合并所有已启用源）。

    【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
    改了什么：全部源都抓取失败且一个包都没拿到时，补 ``degraded=true`` +
    ``degraded_reason``（**保留 ok=true 不动**，避免破坏既有调用方语义）。
    为什么：现网实测该动作返回 ``{"ok": true, "packs": [], "errors": [{"sourceId":"official",
    "error":"<urlopen error timed out>"}]}`` 且耗时 4026ms。``ok:true`` 是第一眼信号，
    调用方据此往下走「市场里没有资源包」这条错误结论——真实原因是**没连上**。
    错误信息本来就在 errors 里，缺的是一句能被一眼读到的判断，故只加标记不改 ok。
    """
    from evoflow.organizations.market_sources import fetch_merged_catalog

    try:
        data = fetch_merged_catalog(force=bool(_args.get("force")))
    except Exception as exc:
        raise ValidationError(f"Failed to fetch market catalog: {exc}") from exc
    errors = data.get("errors") or []
    source_count = len(data.get("sources") or [])
    if errors and not data.get("packs") and len(errors) >= source_count:
        data = dict(data)
        data["degraded"] = True
        data["degraded_reason"] = (
            f"全部 {source_count} 个市场源都没抓通（拿不到任何资源包）；"
            "这**不代表市场为空**，是网络/源不可达。"
            f"首个错误：{errors[0].get('error') if isinstance(errors[0], dict) else errors[0]}"
        )
    return {"ok": True, **data}


def org_market_install(args: dict[str, Any]) -> dict[str, Any]:
    zip_url = _arg_str(args, "zip_url", "download_url", "url")
    path = _arg_str(args, "path", "pack_path")
    merged = dict(args)
    if zip_url:
        merged["source"] = {"type": "zip_url", "url": zip_url}
    elif path:
        merged["source"] = {
            "type": "market_path",
            "path": path,
            "repo": _arg_str(args, "repo") or None,
        }
    else:
        raise ValidationError("path（市场相对路径）或 zip_url 必填其一")
    if "conflict" not in merged and "conflict_policy" not in merged:
        merged["conflict"] = "fail"
    return org_install(merged)


# ── channels（IM 渠道：飞书/企微/钉钉/微信）────────────────────────────────


def _channels_service_or_none():
    try:
        from evoflow.runtime.ports import get_channel_service

        return get_channel_service()
    except Exception:
        return None


def _channels_ensure_service():
    service = _channels_service_or_none()
    if service is not None:
        return service
    try:
        from evoflow.runtime.ports import start_channel_service

        return _run_coro_sync(start_channel_service())
    except Exception:
        return None


def _gateway_channels_http(
    method: str,
    path: str,
    *,
    json_body: dict[str, Any] | None = None,
    timeout: float = 20.0,
) -> dict[str, Any] | None:
    """Call the Gateway ``/api/channels`` HTTP API when this process owns no ChannelService.

    The platform tool also runs inside the LangGraph process, where
    ``channels.service`` / ``channels.start_service`` ports are never registered
    (adapters are installed by ``create_app()`` in the Gateway). Without this
    fallback every channel action reported "service 未运行" even while Feishu was
    happily delivering messages — and ``feishu_not_running`` got stamped into
    push logs, degrading employee work reports to desktop-only.

    Returns ``None`` when the Gateway is unreachable / not configured, so callers
    keep their existing offline behaviour.
    """
    try:
        import httpx

        from evoflow.gateway_http import resolve_gateway_base_url

        base = resolve_gateway_base_url(allow_legacy_default=True)
        if not base:
            return None
        url = f"{base.rstrip('/')}/api/channels{path}"
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(method, url, json=json_body)
        if resp.status_code == 503:
            # Gateway alive but channel service genuinely down.
            return None
        if resp.status_code >= 400:
            return None
        data = resp.json()
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def channels_list(_args: dict[str, Any]) -> dict[str, Any]:
    service = _channels_ensure_service()
    if service is not None:
        status = service.get_status()
        return {"ok": True, **(status if isinstance(status, dict) else {"status": status})}
    try:
        from evoflow.runtime.ports import registry_channel_status

        status = registry_channel_status(service_running=False)
        if status is not None:
            return {"ok": True, **status}
    except Exception:
        pass
    http_status = _gateway_channels_http("GET", "")
    if http_status:
        return {"ok": True, **http_status}
    from evoflow.persistence import config_repositories as cfg_repo

    configs = cfg_repo.get_all_channel_configs()
    return {
        "ok": True,
        "service_running": False,
        "channels": {
            name: {"enabled": bool((cfg or {}).get("enabled")), "running": False, "config": cfg}
            for name, cfg in (configs or {}).items()
        },
    }


def channels_get(args: dict[str, Any]) -> dict[str, Any]:
    name = _arg_str(args, "name", "channel", "platform")
    if not name:
        raise ValidationError("name is required（feishu|weixin|wecom|dingtalk）")
    service = _channels_service_or_none()
    if service is not None:
        config, enabled, running = service.get_channel_config(name)
        return {
            "ok": True,
            "name": name,
            "enabled": enabled,
            "running": running,
            "config": config or {},
        }
    http_status = _gateway_channels_http("GET", "")
    if http_status:
        entry = (http_status.get("channels") or {}).get(name)
        if isinstance(entry, dict):
            # Gateway ``get_status`` only exposes enabled/running/bound_accounts —
            # it deliberately omits credentials. Pair it with the persisted config
            # so callers still see account wiring, but never echo app_secret.
            from evoflow.persistence import config_repositories as cfg_repo

            cfg = cfg_repo.get_all_channel_configs().get(name) or {}
            return {
                "ok": True,
                "name": name,
                "enabled": bool(entry.get("enabled")),
                "running": bool(entry.get("running")),
                "bound_accounts": entry.get("bound_accounts") or [],
                "config": _redact_channel_secrets(cfg),
            }
    from evoflow.admin.errors import NotFoundError
    from evoflow.persistence import config_repositories as cfg_repo

    cfg = cfg_repo.get_all_channel_configs().get(name)
    if cfg is None:
        raise NotFoundError(f"Channel not found: {name}")
    return {
        "ok": True,
        "name": name,
        "enabled": bool(cfg.get("enabled")),
        "running": False,
        "config": cfg,
        "hint": "Channel service 未运行；仅返回持久化配置",
    }


def _redact_channel_secrets(cfg: dict[str, Any]) -> dict[str, Any]:
    """Mask credential fields before echoing channel config to a model/CLI caller.

    ``channels.list`` / ``channels.get`` previously returned Feishu ``app_secret``
    in plaintext for every bound bot — that value lands in transcripts, tool
    results and logs. Mask in place on a copy; keep the key so callers can see
    "configured" without ever seeing the secret.
    """
    if not isinstance(cfg, dict):
        return {}
    secret_keys = {
        "app_secret",
        "appsecret",
        "secret",
        "token",
        "password",
        "api_key",
        "apikey",
        "corp_secret",
        "encoding_aes_key",
    }

    def _mask(value: Any) -> Any:
        text = str(value or "")
        if not text:
            return value
        if len(text) <= 4:
            return "****"
        return f"{text[:2]}****{text[-2:]}"

    def _walk(node: Any) -> Any:
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            for k, v in node.items():
                if str(k).strip().lower() in secret_keys and not isinstance(v, (dict, list)):
                    out[k] = _mask(v)
                else:
                    out[k] = _walk(v)
            return out
        if isinstance(node, list):
            return [_walk(v) for v in node]
        return node

    return _walk(cfg)


def channels_set_config(args: dict[str, Any]) -> dict[str, Any]:
    name = _arg_str(args, "name", "channel", "platform")
    if not name:
        raise ValidationError("name is required")
    config = _arg_json_value(args, "config")
    if not isinstance(config, dict):
        skip = {"name", "channel", "platform", "config", "merge", "confirm", "principal_id"}
        config = {k: v for k, v in args.items() if k not in skip}
    if not config:
        raise ValidationError("config is required")
    merge = _arg_bool(args, "merge", True)

    service = _channels_service_or_none()
    if service is not None:
        payload = config
        if merge:
            existing, _, _ = service.get_channel_config(name)
            payload = {**(existing or {}), **config}
        ok = bool(_run_coro_sync(service.update_channel_config(name, payload)))
        return {"ok": ok, "name": name, "success": ok, "config": payload}

    from evoflow.persistence import config_repositories as cfg_repo

    existing = cfg_repo.get_all_channel_configs().get(name) or {}
    doc = {**existing, **config} if merge else dict(config)
    cfg_repo.upsert_channel_config(name, doc)
    return {
        "ok": True,
        "name": name,
        "success": True,
        "config": doc,
        "hint": "已写入配置；重启 Gateway 或 channels.restart 后生效",
    }


def channels_enable(args: dict[str, Any]) -> dict[str, Any]:
    name = _arg_str(args, "name", "channel", "platform")
    if not name:
        raise ValidationError("name is required")
    enabled = _arg_bool(args, "enabled", True)
    service = _channels_ensure_service()
    if service is None:
        http_res = _gateway_channels_http("POST", f"/{name}/enable", json_body={"enabled": enabled})
        if http_res is not None:
            return {
                "ok": bool(http_res.get("success")),
                "name": name,
                "enabled": enabled,
                "success": bool(http_res.get("success")),
                "message": http_res.get("message"),
            }
        # Persist enabled flag even if runtime is down.
        from evoflow.persistence import config_repositories as cfg_repo

        existing = cfg_repo.get_all_channel_configs().get(name) or {}
        existing["enabled"] = enabled
        cfg_repo.upsert_channel_config(name, existing)
        return {
            "ok": True,
            "name": name,
            "enabled": enabled,
            "success": True,
            "hint": "Channel service 未运行；仅写入 enabled，重启 Gateway 后生效",
        }
    ok = bool(_run_coro_sync(service.set_channel_enabled(name, enabled)))
    return {"ok": ok, "name": name, "enabled": enabled, "success": ok}


def channels_restart(args: dict[str, Any]) -> dict[str, Any]:
    name = _arg_str(args, "name", "channel", "platform")
    if not name:
        raise ValidationError("name is required")
    service = _channels_ensure_service()
    if service is None:
        http_res = _gateway_channels_http("POST", f"/{name}/restart")
        if http_res is not None:
            return {
                "ok": bool(http_res.get("success")),
                "name": name,
                "success": bool(http_res.get("success")),
                "restarted": bool(http_res.get("success")),
                "message": http_res.get("message"),
            }
        raise ValidationError("Channel service is not running（请先启动 Gateway）")
    ok = bool(_run_coro_sync(service.restart_channel(name)))
    return {"ok": ok, "name": name, "success": ok, "restarted": ok}


def channels_push_targets(args: dict[str, Any]) -> dict[str, Any]:
    try:
        from evoflow.runtime.ports import list_push_targets

        targets = list_push_targets(limit=int(args.get("limit") or 200))
    except Exception as exc:
        raise ValidationError(f"push targets unavailable: {exc}") from exc
    if targets is None:
        http_res = _gateway_channels_http("GET", "/push-targets")
        if http_res is not None:
            targets = http_res.get("targets") or []
    if targets is None:
        raise ValidationError("push targets unavailable: channel push adapter not registered")
    return {"ok": True, "targets": targets}


def _resolve_push_agent_code(args: dict[str, Any], *, session_key: str = "") -> str:
    """Caller employee code for my_routes / chosen push (args → ambient → session)."""
    code = _arg_str(args, "agent_code", "agentCode", "role", "role_code")
    if code:
        return code
    try:
        from evoflow.authz.agent_actor import get_current_agent_actor

        code = str(get_current_agent_actor() or "").strip()
        if code:
            return code
    except Exception:
        pass
    sk = str(session_key or "").strip() or _arg_str(args, "session_key", "sessionKey", "session")
    if sk.startswith("proactive:"):
        # proactive:<agent_code>:…
        parts = sk.split(":")
        if len(parts) >= 2 and parts[1].strip():
            return parts[1].strip()
    if sk.startswith("agent:"):
        parts = sk.split(":")
        if len(parts) >= 2 and parts[1].strip():
            return parts[1].strip()
    return ""


def _parse_explicit_push_route(args: dict[str, Any]) -> tuple[str, str]:
    """Return (channel, target_id) when the agent explicitly picked a route."""
    # Composite: target=feishu:oc_xxx / route_id / id
    composite = _arg_str(args, "target", "route_id", "routeId", "route", "push_target", "pushTarget")
    if composite and ":" in composite and not composite.startswith("dept"):
        ch, tid = composite.split(":", 1)
        ch = ch.strip().lower()
        tid = tid.strip()
        if ch and tid and ch not in {"dept_group", "dept"}:
            return ch, tid
    ch = _arg_str(args, "channel", "platform", "im_channel", "imChannel").lower()
    tid = _arg_str(
        args,
        "target_id",
        "targetId",
        "chat_id",
        "chatId",
        "receive_id",
        "receiveId",
        "open_id",
        "openId",
    )
    return ch, tid


def channels_my_routes(args: dict[str, Any]) -> dict[str, Any]:
    """List usable IM push routes for the current (or given) employee."""
    sk = _arg_str(args, "session_key", "sessionKey", "session")
    code = _resolve_push_agent_code(args, session_key=sk)
    if not code:
        raise ValidationError(
            "agent_code missing（传本岗 agent_code，或在员工会话里调用以便自动识别）"
        )
    limit = int(args.get("limit") or 100)
    try:
        from evoflow.runtime.ports import list_my_push_routes

        out = list_my_push_routes(code, limit=limit, session_key=sk)
    except Exception as exc:
        raise ValidationError(f"my routes unavailable: {exc}") from exc
    if out is None:
        from urllib.parse import quote

        qs = f"?agent_code={quote(code)}&limit={limit}"
        if sk:
            qs += f"&session_key={quote(sk)}"
        http_res = _gateway_channels_http("GET", f"/my-routes{qs}")
        if http_res is not None:
            out = http_res
    if out is None:
        raise ValidationError(
            "my routes unavailable: channel adapter not registered（请确认 Gateway 已启动）"
        )
    out = dict(out)
    out["ok"] = True
    out.setdefault("agent_code", code)
    return out


def channels_proactive_push(args: dict[str, Any]) -> dict[str, Any]:
    """主动给指定渠道的指定会话发一条消息（不需要进线会话）。

    与 ``channels.send_message`` 的区别：那条依赖 session_key（必须有进线来源），
    只能回推「用户刚聊过的会话」；这条按 ``channel`` + ``chat_id`` 直接定向发送，
    用于跟进提醒、久未回复召回、定时触达等主动场景。

    各渠道协议边界（失败一律 ``ok=false`` + ``hint``，不要当成功）：
    - ``feishu`` / ``slack`` / ``telegram``：bot 凭证可冷推，随时能发。
    - ``wecom``：单聊可冷推；群聊退化为 ``aibot_respond_msg``，需要近期进线 req_id。
    - ``weixin``：依赖对方最近一次进线留下的 ``context_token``，陌生人发不到。
    - ``dingtalk``：Stream ``session_webhook`` 仅进线时下发且约 2 小时过期，冷推不可能。
    """
    channel = _arg_str(args, "channel", "platform", "im_channel", "imChannel").lower() or "weixin"
    chat_id = _arg_str(
        args,
        "chat_id",
        "chatId",
        "target_id",
        "targetId",
        "to_user_id",
        "toUser",
        "receive_id",
        "receiveId",
        "open_id",
        "openId",
    )
    text = _arg_str(args, "text", "message", "content", "body")
    title = _arg_str(args, "title")
    account_id = _arg_str(args, "account_id", "accountId", "bot_id", "botId")
    raw_paths = args.get("paths")
    if raw_paths is None:
        raw_paths = args.get("files")
    if raw_paths is None:
        raw_paths = args.get("attachments")
    path_list: list[str] = []
    if isinstance(raw_paths, str) and raw_paths.strip():
        path_list = [raw_paths.strip()]
    elif isinstance(raw_paths, list):
        path_list = [str(p).strip() for p in raw_paths if str(p or "").strip()]
    single_path = _arg_str(args, "path", "file", "file_path", "filePath", "image", "image_url", "imageUrl")
    if single_path and single_path not in path_list:
        path_list.append(single_path)

    if not chat_id:
        raise ValidationError("chat_id required（目标会话 id / open_id / iLink user_id）")
    if not text and not path_list:
        raise ValidationError("text required")

    return _push_via_unified_entry(
        channel=channel,
        target_id=chat_id,
        text=text,
        paths=path_list,
        title=title,
        account_id=account_id,
    )


def _push_via_unified_entry(
    *,
    channel: str,
    target_id: str,
    text: str = "",
    paths: list[str] | None = None,
    title: str = "",
    account_id: str = "",
    return_none_if_unavailable: bool = False,
) -> dict[str, Any] | None:
    """The ONE proactive-send implementation (``ChannelService.push_text``).

    Every entry point funnels here so the six channels have a single account
    resolution, a single delivery audit and a single failure vocabulary:

    - ``channels.push``            → this function
    - ``channels.send_message``    → this function (explicit route)
    - ``channels.weixin_push``     → ``channels.push`` with channel=weixin
    - ``POST /api/channels/push``  → same service method via HTTP

    Kept as a function (not inlined) so callers can't drift again.
    """
    channel = str(channel or "").strip().lower()
    chat_id = str(target_id or "").strip()
    body = str(text or "").strip()
    title_s = str(title or "").strip()
    acct = str(account_id or "").strip()
    path_list = [str(p).strip() for p in (paths or []) if str(p or "").strip()]
    if not channel:
        raise ValidationError("channel required（feishu / weixin / wecom / dingtalk / slack / telegram）")
    if not chat_id:
        raise ValidationError("chat_id required（目标会话 id / open_id / iLink user_id）")
    if not body and not path_list:
        raise ValidationError("text required")

    try:
        from evoflow.runtime.ports import get_channel_service

        service = get_channel_service()
    except Exception as exc:
        raise ValidationError(f"channel service unavailable: {exc}") from exc

    if service is None:
        # LangGraph/harness process owns no ChannelService — hop to the Gateway,
        # which runs the very same service method.
        http_res = _gateway_channels_http(
            "POST",
            "/push",
            json_body={
                "channel": channel,
                "chat_id": chat_id,
                "text": body,
                "title": title_s,
                "account_id": acct,
                "paths": path_list,
            },
            timeout=60.0,
        )
        if http_res is None:
            if return_none_if_unavailable:
                return None
            raise ValidationError(
                "channel service unavailable（请确认 Gateway 已启动并加载 channels.push 路由）"
            )
        out = dict(http_res)
        # The Gateway answers {"success": ...}; the tool contract speaks {"ok": ...}.
        if "ok" not in out:
            out["ok"] = bool(out.get("success"))
        out.setdefault("channel", channel)
        out.setdefault("chat_id", chat_id)
        return out

    try:
        result = _run_coro_sync(
            service.push_text(
                channel,
                chat_id,
                body,
                account_id=acct,
                title=title_s,
                paths=path_list,
            )
        )
    except RuntimeError as exc:
        raise ValidationError(str(exc)) from exc
    out = dict(result or {})
    out["ok"] = bool(out.get("ok"))
    out.setdefault("channel", channel)
    out.setdefault("chat_id", chat_id)
    return out


def channels_weixin_push(args: dict[str, Any]) -> dict[str, Any]:
    """微信快捷入口 —— 等价于 ``channels.push`` 且 ``channel=weixin``（保留旧调用方）。"""
    if not _arg_str(args, "channel", "platform", "im_channel", "imChannel"):
        args = {**args, "channel": "weixin"}
    return channels_proactive_push(args)


def channels_send_message(args: dict[str, Any]) -> dict[str, Any]:
    """Push text/files to an IM / dept destination.

    Destinations (same tool):
    - **IM origin**（默认）：沿用进线 session 的 channel/chat/bot
    - **显式路由**：先 ``channels.my_routes``，再传 ``channel`` + ``target_id``
      （或 ``target=feishu:oc_…``）。机器人 slot 取自本岗绑定，忽略模型乱填的 account_id
    - **部门群**：sticky 或 ``dept_id`` / ``target=dept_group``
    """
    sk = _arg_str(args, "session_key", "sessionKey", "session")
    explicit_dept = _arg_str(args, "dept_id", "deptId", "department_id", "departmentId")
    route_ch, route_tid = _parse_explicit_push_route(args)
    has_explicit_im = bool(route_ch and route_tid)
    if not sk and not explicit_dept and not has_explicit_im:
        raise ValidationError(
            "session_key missing（平台会自动注入；指定推送可传 channel+target_id；部门群可传 dept_id）"
        )

    text = _arg_str(args, "text", "message", "content", "markdown", "body")
    title = _arg_str(args, "title")
    raw_paths = args.get("paths")
    if raw_paths is None:
        raw_paths = args.get("files")
    if raw_paths is None:
        raw_paths = args.get("attachments")
    paths: list[str] = []
    if isinstance(raw_paths, str) and raw_paths.strip():
        paths = [raw_paths.strip()]
    elif isinstance(raw_paths, list):
        for item in raw_paths:
            if isinstance(item, str) and item.strip():
                paths.append(item.strip())
            elif isinstance(item, dict):
                p = str(
                    item.get("path")
                    or item.get("file")
                    or item.get("file_path")
                    or item.get("image_url")
                    or item.get("url")
                    or ""
                ).strip()
                if p:
                    paths.append(p)
    # Prompt / agents commonly pass image_url or file_path (not only paths[]).
    single = _arg_str(
        args,
        "path",
        "file",
        "file_path",
        "filePath",
        "image",
        "image_url",
        "imageUrl",
        "attachment",
        "url",
    )
    if single and single not in paths:
        paths.append(single)

    # Department group = first-class channel when session/args say so.
    try:
        from evoflow.proactive.dept_group_outbound import (
            append_dept_group_outbound,
            resolve_dept_outbound_target,
        )

        dept_target = resolve_dept_outbound_target(session_key=sk, args=args)
    except Exception:
        dept_target = None

    if dept_target:
        out = append_dept_group_outbound(
            dept_id=str(dept_target.get("dept_id") or ""),
            group_sk=str(dept_target.get("group_sk") or ""),
            text=text,
            title=title,
            paths=paths,
            agent_code=str(dept_target.get("agent_code") or ""),
            agent_name=str(dept_target.get("agent_name") or ""),
            dept_name=str(dept_target.get("dept_name") or ""),
        )
        if not out.get("ok"):
            err = str(out.get("error") or "dept_push_failed")
            _record_channels_send_audit(
                session_key=sk,
                channel="dept_group",
                receive_id=str(dept_target.get("dept_id") or ""),
                text=text,
                paths=paths,
                agent_code=str(dept_target.get("agent_code") or ""),
                status="error",
                error=err,
            )
            raise ValidationError(err)
        _record_channels_send_audit(
            session_key=sk or str(out.get("session_key") or ""),
            channel="dept_group",
            receive_id=str(out.get("dept_id") or ""),
            text=str(out.get("text") or text),
            paths=paths,
            agent_code=str(out.get("agent_code") or dept_target.get("agent_code") or ""),
            status="ok",
            message_id=str(out.get("message_id") or ""),
            extra={"group_session_key": out.get("session_key"), "recorded_in": "dept_group_timeline"},
        )
        out["recorded"] = True
        out["recorded_in"] = ["dept_group_timeline", "channel_push_log"]
        return out

    # Explicit IM route (allowlisted via channels.my_routes).
    # A route the caller named must be *positively* validated before a single
    # byte leaves the process: agents routinely stamp `channel`/`chat_id` from
    # memory ("last time it was WeCom"), and an unvalidated route used to fall
    # straight through to the Gateway — i.e. a wrong-bot send to a chat nobody
    # authorised. An unvalidated route degrades to the inbound-origin push
    # below (authoritative), or errors when there is no origin to fall back to.
    if has_explicit_im:
        agent_code = _resolve_push_agent_code(args, session_key=sk)
        try:
            from evoflow.runtime.ports import route_allowed_for_agent
        except Exception as exc:
            raise ValidationError(f"channel push port unavailable: {exc}") from exc

        allowed = route_allowed_for_agent(
            agent_code=agent_code,
            channel=route_ch,
            target_id=route_tid,
            session_key=sk,
        )

        result: dict[str, Any] | None = None
        if allowed is not None and not allowed.get("ok"):
            reason = str(allowed.get("hint") or allowed.get("error") or "route_not_allowed")
            if not sk:
                raise ValidationError(reason)
            logger.warning(
                "channels.send_message: ignored unvalidated route %s:%s (%s) — "
                "falling back to inbound origin",
                route_ch,
                route_tid,
                reason,
            )
            has_explicit_im = False
        else:
            # Single implementation rule: an explicit route is just a targeted
            # push, so it goes through the same ``push_text`` as channels.push.
            # Keeping a second sender here (push_to_chosen_target) meant two
            # account-resolution paths, two audit branches and two failure
            # vocabularies for one feature — which is exactly why a bot could
            # "succeed" on one door and fail on the other.
            # ``allowed is None`` (no adapter registered) also lands here: the
            # unified helper falls back to Gateway HTTP by itself.
            result = _push_via_unified_entry(
                channel=route_ch,
                target_id=route_tid,
                text=text,
                paths=paths,
                title=title,
                account_id=str((allowed or {}).get("account_id") or "").strip(),
                return_none_if_unavailable=True,
            )

        if has_explicit_im and result is None:
            if not sk:
                raise ValidationError(
                    "channel push adapter not registered（请确认 Gateway 已启动）"
                )
            logger.warning(
                "channels.send_message: explicit route %s:%s unreachable — "
                "falling back to inbound origin",
                route_ch,
                route_tid,
            )
            has_explicit_im = False

        if has_explicit_im:
            assert result is not None
            if not result.get("ok"):
                err = str(result.get("error") or "push_failed")
                hint = str(result.get("hint") or "").strip()
                _record_channels_send_audit(
                    session_key=sk,
                    channel=route_ch,
                    receive_id=route_tid,
                    text=text,
                    paths=paths,
                    agent_code=agent_code,
                    status="error",
                    error=err + (f"：{hint}" if hint else ""),
                )
                raise ValidationError(f"{err}" + (f"：{hint}" if hint else ""))
            _record_channels_send_audit(
                session_key=sk,
                channel=str(result.get("channel") or route_ch),
                receive_id=str(result.get("chat_id") or route_tid),
                text=text,
                paths=paths,
                agent_code=str(result.get("account_id") or agent_code),
                status="ok",
                message_id=str(result.get("message_id") or result.get("external_message_id") or ""),
                extra={"attachments": result.get("attachments"), "recorded_in": "im_outbound", "route": "chosen"},
            )
            result["recorded"] = True
            result["recorded_in"] = ["channel_push_log", "im_outbound"]
            return result

    if not sk:
        raise ValidationError("session_key missing（IM 通道推送需要当前会话）")

    # Default: inbound origin is authoritative (ignore stray channel/account args).
    try:
        from evoflow.runtime.ports import push_to_inbound_origin
    except Exception as exc:
        raise ValidationError(f"channel push port unavailable: {exc}") from exc

    result = push_to_inbound_origin(
        session_key=sk,
        text=text,
        paths=paths,
        title=title,
    )
    if result is None:
        # LangGraph/harness process owns no ChannelService adapter — hop to the
        # Gateway, which resolves origin chat+bot from the same session index.
        result = _gateway_channels_http(
            "POST",
            "/push-to-origin",
            json_body={"session_key": sk, "text": text, "paths": paths, "title": title},
            timeout=60.0,
        )
    if result is None:
        raise ValidationError(
            "channel push adapter not registered（请确认 Gateway 已启动并注册 channels.push_to_inbound_origin）"
        )
    if not result.get("ok"):
        err = str(result.get("error") or "push_failed")
        hint = str(result.get("hint") or "").strip()
        _record_channels_send_audit(
            session_key=sk,
            channel=str(result.get("channel") or "im"),
            receive_id=str(result.get("chat_id") or ""),
            text=text,
            paths=paths,
            agent_code=str(result.get("account_id") or ""),
            status="error",
            error=err + (f"：{hint}" if hint else ""),
        )
        raise ValidationError(f"{err}" + (f"：{hint}" if hint else ""))
    _record_channels_send_audit(
        session_key=sk,
        channel=str(result.get("channel") or "im"),
        receive_id=str(result.get("chat_id") or ""),
        text=text,
        paths=paths,
        agent_code=str(result.get("account_id") or ""),
        status="ok",
        message_id=str(result.get("message_id") or result.get("external_message_id") or ""),
        extra={"attachments": result.get("attachments"), "recorded_in": "im_outbound"},
    )
    result["recorded"] = True
    result["recorded_in"] = ["channel_push_log", "im_outbound"]
    return result


def _record_channels_send_audit(
    *,
    session_key: str = "",
    channel: str = "",
    receive_id: str = "",
    text: str = "",
    paths: list[str] | None = None,
    agent_code: str = "",
    status: str = "ok",
    error: str = "",
    message_id: str = "",
    extra: dict[str, Any] | None = None,
) -> None:
    """Best-effort trail for channels.send_message → evoflow_channel_push_log (+ chat mirror)."""
    try:
        from evoflow.persistence.channel_push_repositories import safe_record_push

        path_list = [str(p).strip() for p in (paths or []) if str(p or "").strip()]
        summary = str(text or "").strip()
        if path_list:
            names = "、".join(path_list[:4])
            summary = f"{summary} · 附件:{names}".strip(" ·") if summary else f"附件:{names}"
        ch = str(channel or "").strip() or "unknown"
        ok = str(status or "ok").strip().lower() in {"ok", "success", "sent"}
        payload: dict[str, Any] = {
            "session_key": str(session_key or "").strip() or None,
            "paths": path_list,
            "message_id": str(message_id or "").strip() or None,
        }
        if isinstance(extra, dict):
            payload.update(extra)
        safe_record_push(
            direction="outbound",
            channel=ch,
            kind="platform_send",
            event="sent" if ok else "send_failed",
            transport="platform",
            role_agent_code=str(agent_code or "").strip(),
            receive_id=str(receive_id or "").strip(),
            receive_id_type="dept_id" if ch == "dept_group" else "chat_id",
            title="部门群发送" if ch == "dept_group" else "渠道发送",
            content_summary=summary,
            payload=payload,
            status="ok" if ok else "error",
            error=str(error or "").strip(),
            triggered_by="platform",
            external_message_id=str(message_id or "").strip(),
        )
    except Exception:
        pass


def _registration_client(channel: str):
    """Return ``(client|None, normalized_channel)``.

    Client is None when runtime adapters are not registered (external LangGraph
    process). Callers must use ``_registration_begin`` / ``_registration_poll``
    which fall back to Gateway HTTP so sessions live on the Gateway singleton.
    """
    ch = channel.strip().lower()
    if ch == "feishu":
        from evoflow.runtime.ports import get_feishu_registration_client

        return get_feishu_registration_client(), ch
    if ch in {"weixin", "wechat"}:
        from evoflow.runtime.ports import get_weixin_registration_client

        return get_weixin_registration_client(), "weixin"
    if ch == "wecom":
        from evoflow.runtime.ports import get_wecom_registration_client

        return get_wecom_registration_client(), "wecom"
    if ch in {"dingtalk", "dingding"}:
        from evoflow.runtime.ports import get_dingtalk_registration_client

        return get_dingtalk_registration_client(), "dingtalk"
    raise ValidationError("name must be feishu|weixin|wecom|dingtalk")


def _channels_api_base() -> str:
    from evoflow.gateway_http import resolve_gateway_base_url

    base = resolve_gateway_base_url(allow_legacy_default=True) or "http://127.0.0.1:8070"
    return f"{base.rstrip('/')}/api/channels"


def _registration_http_paths(channel: str) -> tuple[str, str, str]:
    """Return ``(begin_path, poll_path_tmpl, apply_path_tmpl)`` under ``/api/channels``."""
    ch = channel.strip().lower()
    if ch not in {"feishu", "weixin", "wecom", "dingtalk"}:
        raise ValidationError(f"unsupported registration channel: {channel}")
    return (
        f"/{ch}/registration/begin",
        f"/{ch}/registration/{{session_id}}/poll",
        f"/{ch}/registration/{{session_id}}/apply",
    )


def _session_from_http_payload(data: dict[str, Any], *, session_id: str = "") -> Any:
    """Build a duck-typed session object from Gateway registration JSON."""
    from types import SimpleNamespace

    sid = str(data.get("session_id") or session_id or "").strip()
    return SimpleNamespace(
        session_id=sid,
        qr_url=str(data.get("qr_url") or data.get("qrUrl") or "") or None,
        fallback_url=data.get("fallback_url") or data.get("fallbackUrl"),
        status=str(data.get("status") or "pending").strip() or "pending",
        error=data.get("error"),
        app_id=data.get("app_id") or data.get("appId"),
        app_secret=data.get("app_secret") or data.get("appSecret"),
        open_id=data.get("open_id") or data.get("openId"),
        account_id=data.get("account_id") or data.get("accountId"),
        token=data.get("token"),
        bot_id=data.get("bot_id") or data.get("botId"),
        secret=data.get("secret"),
        user_id=data.get("user_id") or data.get("userId"),
        base_url=data.get("base_url") or data.get("baseUrl"),
    )


def _registration_http_begin(channel: str) -> Any:
    import httpx

    begin_path, _poll, _apply = _registration_http_paths(channel)
    url = f"{_channels_api_base()}{begin_path}"
    try:
        with httpx.Client(timeout=45.0) as client:
            r = client.post(url)
    except Exception as exc:
        raise ValidationError(
            f"{channel} registration begin failed: Gateway 不可达（{exc}）。"
            "确认 Gateway 已启动且 EVOFLOW_GATEWAY_URL 指向正确端口。"
        ) from exc
    if r.status_code >= 400:
        detail = ""
        try:
            body = r.json()
            detail = str(body.get("detail") or body.get("error") or body)[:240]
        except Exception:
            detail = (r.text or "")[:240]
        raise ValidationError(
            f"{channel} registration begin failed: HTTP {r.status_code}"
            + (f" — {detail}" if detail else "")
        )
    data = r.json() if r.content else {}
    if not isinstance(data, dict):
        raise ValidationError(f"{channel} registration begin failed: invalid Gateway response")
    session = _session_from_http_payload(data)
    if not session.session_id:
        raise ValidationError(f"{channel} registration begin returned empty session_id")
    return session


def _registration_http_poll(channel: str, session_id: str) -> Any:
    import httpx

    _begin, poll_tmpl, _apply = _registration_http_paths(channel)
    url = f"{_channels_api_base()}{poll_tmpl.format(session_id=session_id)}"
    try:
        with httpx.Client(timeout=30.0) as client:
            r = client.get(url)
    except Exception as exc:
        raise ValidationError(f"{channel} registration poll failed: Gateway 不可达（{exc}）") from exc
    if r.status_code >= 400:
        detail = ""
        try:
            body = r.json()
            detail = str(body.get("detail") or body.get("error") or body)[:240]
        except Exception:
            detail = (r.text or "")[:240]
        raise ValidationError(
            f"{channel} registration poll failed: HTTP {r.status_code}"
            + (f" — {detail}" if detail else "")
        )
    data = r.json() if r.content else {}
    if not isinstance(data, dict):
        raise ValidationError(f"{channel} registration poll failed: invalid Gateway response")
    return _session_from_http_payload(data, session_id=session_id)


def _registration_begin(channel: str) -> Any:
    """Start QR registration via in-process port or Gateway HTTP fallback."""
    client, ch = _registration_client(channel)
    if client is None:
        return _registration_http_begin(ch)
    try:
        return _run_coro_sync(client.begin())
    except Exception as exc:
        raise ValidationError(f"{ch} registration begin failed: {exc}") from exc


def _registration_poll(channel: str, session_id: str) -> Any:
    client, ch = _registration_client(channel)
    if client is None:
        return _registration_http_poll(ch, session_id)
    try:
        return _run_coro_sync(client.poll(session_id))
    except Exception as exc:
        raise ValidationError(f"{ch} registration poll failed: {exc}") from exc


def _registration_require_session(channel: str, session_id: str) -> tuple[Any, str]:
    """Resolve a completed-capable session; prefer in-process, else HTTP poll snapshot."""
    client, ch = _registration_client(channel)
    if client is not None:
        session = client.get_session(session_id)
        if session is None:
            raise ValidationError("Registration session not found")
        return session, ch
    # Off-process: poll Gateway so we see the same in-memory session as /begin.
    session = _registration_http_poll(ch, session_id)
    return session, ch


def channels_registration_begin(args: dict[str, Any]) -> dict[str, Any]:
    name = _arg_str(args, "name", "channel", "platform") or "feishu"
    _client, channel = _registration_client(name)
    session = _registration_begin(channel)
    return {
        "ok": True,
        "name": channel,
        "session_id": getattr(session, "session_id", None),
        "qr_url": getattr(session, "qr_url", None) or "",
        "status": getattr(session, "status", None),
        "hint": "用对应 App 扫码；再 channels.registration_poll 轮询，完成后 registration_apply",
    }


def channels_registration_poll(args: dict[str, Any]) -> dict[str, Any]:
    name = _arg_str(args, "name", "channel", "platform") or "feishu"
    session_id = _arg_str(args, "session_id", "sessionId")
    if not session_id:
        raise ValidationError("session_id is required")
    _client, channel = _registration_client(name)
    session = _registration_poll(channel, session_id)
    status = getattr(session, "status", None)
    out: dict[str, Any] = {
        "ok": True,
        "name": channel,
        "session_id": session_id,
        "status": status,
    }
    if status == "completed":
        for key in ("app_id", "app_secret", "account_id", "token", "bot_id", "secret", "user_id", "base_url"):
            val = getattr(session, key, None)
            if val:
                out[key] = val
    if status in {"failed", "expired"}:
        out["error"] = getattr(session, "error", None)
    return out


def channels_registration_apply(args: dict[str, Any]) -> dict[str, Any]:
    """Apply completed registration credentials into channel config + start if possible."""
    name = _arg_str(args, "name", "channel", "platform") or "feishu"
    session_id = _arg_str(args, "session_id", "sessionId")
    if not session_id:
        raise ValidationError("session_id is required")
    enabled = _arg_bool(args, "enabled", True)
    session, channel = _registration_require_session(name, session_id)
    if getattr(session, "status", None) != "completed":
        raise ValidationError(
            f"Registration is not complete (status={getattr(session, 'status', None)})"
        )

    config: dict[str, Any] = {"enabled": enabled}
    if channel == "feishu":
        if not getattr(session, "app_id", None) or not getattr(session, "app_secret", None):
            raise ValidationError("Registration completed but credentials are missing")
        config.update({"app_id": session.app_id, "app_secret": session.app_secret})
    elif channel == "weixin":
        try:
            from evoflow.runtime.ports import save_weixin_credentials

            saved = save_weixin_credentials(
                getattr(session, "account_id", None),
                getattr(session, "token", None),
                getattr(session, "base_url", None),
                getattr(session, "user_id", None),
            )
            if not saved:
                raise ValidationError("weixin setup adapter not registered")
        except Exception as exc:
            raise ValidationError(f"save weixin credentials failed: {exc}") from exc
        service = _channels_ensure_service()
        running = False
        if service is not None:
            _, _, running = service.get_channel_config("weixin")
        return {
            "ok": True,
            "name": channel,
            "success": True,
            "channel_running": running,
            "hint": "微信凭证已保存" + ("" if running else "；如未运行请 channels.restart"),
        }
    elif channel == "wecom":
        try:
            from evoflow.runtime.ports import save_wecom_credentials

            saved = save_wecom_credentials(getattr(session, "bot_id", None), getattr(session, "secret", None))
            if not saved:
                raise ValidationError("wecom setup adapter not registered")
        except Exception as exc:
            raise ValidationError(f"save wecom credentials failed: {exc}") from exc
        agent_code = _arg_str(args, "agent_code", "agentCode")
        if agent_code:
            # Binding is router-specific; surface for caller.
            return {
                "ok": True,
                "name": channel,
                "success": True,
                "agent_code": agent_code,
                "hint": "企微凭证已保存；如需绑定员工请在面板完成 agent_code 关联",
            }
        return {"ok": True, "name": channel, "success": True}
    elif channel == "dingtalk":
        # Persist whatever the session exposes.
        for key in ("app_key", "app_secret", "client_id", "client_secret", "robot_code", "agent_id"):
            val = getattr(session, key, None)
            if val:
                config[key] = val
        if len(config) <= 1:
            raise ValidationError("Registration completed but dingtalk credentials are missing")

    return {
        **channels_set_config({"name": channel, "config": config, "merge": True}),
        "channel": channel,
        "hint": "凭证已写入；可用 channels.restart 拉起渠道",
    }

# --- media（图片 / 视频生成；即梦 jimeng / Agent Plan） ---


def media_catalog(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.platform_media import media_catalog as _catalog

    return _catalog(tier_hint=_arg_str(args, "tier_id", "tierId", "tier") or None)


def media_status(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.platform_media import media_status as _status

    return _status()


def media_generate_image(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.platform_media import generate_image

    tid = _arg_str(args, "thread_id", "threadId")
    out = generate_image(args, thread_id=tid or None)
    out.setdefault("action", "media.generate_image")
    return out


def media_generate_video(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.platform_media import generate_video

    tid = _arg_str(args, "thread_id", "threadId")
    out = generate_video(args, thread_id=tid or None)
    out.setdefault("action", "media.generate_video")
    return out


def media_task_wait(args: dict[str, Any]) -> dict[str, Any]:
    from evoflow.admin.platform_media import task_wait

    tid = _arg_str(args, "thread_id", "threadId")
    out = task_wait(args, thread_id=tid or None)
    out.setdefault("action", "media.task_wait")
    return out
