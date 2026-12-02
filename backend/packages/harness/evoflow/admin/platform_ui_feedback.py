"""Structured UI feedback for successful ``platform`` write/destructive actions."""

from __future__ import annotations

from typing import Any

from evoflow.admin.platform_actions import PlatformAction, domain_guide

DOMAIN_ENTITY_ZH: dict[str, str] = {
    "knowledge": "知识库",
    "workflow": "工作流",
    "settings": "设置",
    "agents": "BOT",
    "employees": "BOT",
    "tasks": "协作任务",
    "items": "待办事项",
    "skills": "技能",
    "extensions": "Agent应用",
    "plugins": "插件",
    "mcp": "MCP 配置",
    "org": "资源包",
    "channels": "IM 渠道",
    "eval": "评测",
    "automation": "定时任务",
    "approvals": "审批",
    "memory": "长期记忆",
    "verification": "验证轮次",
    "diagnostics": "诊断",
    "sessions": "会话",
    "appearance": "界面外观",
    "media": "生图生视频",
    "ui": "右侧面板",
}

DOMAIN_ICON: dict[str, str] = {
    "knowledge": "knowledge",
    "workflow": "workflow",
    "settings": "settings",
    "agents": "agent",
    "employees": "employee",
    "tasks": "task",
    "items": "item",
    "skills": "skill",
    "extensions": "extension",
    "plugins": "plugin",
    "mcp": "mcp",
    "org": "org",
    "channels": "channel",
    "eval": "eval",
    "automation": "automation",
    "approvals": "approval",
    "memory": "memory",
    "verification": "verification",
    "appearance": "settings",
    "media": "media",
    "ui": "ui",
}


def _first_str(*values: Any) -> str:
    for value in values:
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _pick_label(action: str, args: dict[str, Any], result: dict[str, Any]) -> str:
    item = _as_dict(result.get("item"))
    agent = _as_dict(result.get("agent"))
    skill = _as_dict(result.get("skill"))
    role = _as_dict(result.get("role"))
    task = _as_dict(result.get("task"))
    vault = _as_dict(result.get("vault"))
    automation = _as_dict(result.get("automation"))
    approval = _as_dict(result.get("approval"))
    app = _as_dict(result.get("app"))

    return _first_str(
        item.get("title"),
        item.get("name"),
        app.get("name"),
        result.get("title"),
        result.get("name"),
        result.get("role_name"),
        role.get("role_name"),
        agent.get("agent_name"),
        agent.get("agent_code"),
        skill.get("name"),
        skill.get("slug"),
        task.get("name"),
        task.get("title"),
        result.get("task_id"),
        result.get("taskId"),
        result.get("item_id"),
        result.get("itemId"),
        result.get("agent_code"),
        result.get("agentCode"),
        result.get("model"),
        result.get("model_name"),
        result.get("vaultId"),
        result.get("vault_id"),
        result.get("kbId"),
        result.get("kb_id"),
        vault.get("name"),
        vault.get("vaultId"),
        vault.get("id"),
        _as_dict(result.get("base")).get("name"),
        _as_dict(result.get("base")).get("id"),
        _as_dict(result.get("department")).get("name"),
        result.get("name"),
        result.get("appId"),
        result.get("app_id"),
        result.get("runId"),
        result.get("run_id"),
        result.get("roundId"),
        result.get("round_id"),
        result.get("pluginId"),
        result.get("plugin_id"),
        _as_dict(result.get("extension")).get("id"),
        _as_dict(result.get("plugin")).get("id"),
        automation.get("name"),
        automation.get("id"),
        approval.get("id"),
        approval.get("task_id"),
        args.get("title"),
        args.get("new_name"),
        args.get("name"),
        args.get("model"),
        args.get("agent_code"),
        args.get("agentCode"),
        args.get("task_id"),
        args.get("item_id"),
        args.get("id"),
        args.get("pluginId"),
        args.get("skill"),
        args.get("slug"),
        args.get("appId"),
        args.get("roundId"),
    )


def _pick_entity_id(action: str, args: dict[str, Any], result: dict[str, Any]) -> str:
    item = _as_dict(result.get("item"))
    agent = _as_dict(result.get("agent"))
    return _first_str(
        item.get("id"),
        result.get("item_id"),
        result.get("itemId"),
        result.get("task_id"),
        result.get("taskId"),
        result.get("agent_code"),
        result.get("agentCode"),
        agent.get("agent_code"),
        result.get("vaultId"),
        result.get("vault_id"),
        result.get("kbId"),
        result.get("kb_id"),
        _as_dict(result.get("base")).get("id"),
        _as_dict(result.get("vault")).get("id"),
        result.get("appId"),
        result.get("app_id"),
        result.get("runId"),
        result.get("run_id"),
        result.get("roundId"),
        result.get("round_id"),
        result.get("id"),
        args.get("item_id"),
        args.get("task_id"),
        args.get("agent_code"),
        args.get("id"),
        args.get("appId"),
        args.get("roundId"),
        args.get("vaultId"),
        args.get("kbId"),
    )


def _action_verb(action: str) -> str:
    _, _, tail = str(action or "").partition(".")
    return tail or action


def _build_title(action: str, domain: str, verb: str, label: str, args: dict[str, Any], result: dict[str, Any]) -> str:
    entity = DOMAIN_ENTITY_ZH.get(domain, domain_guide(domain).get("title") or domain)
    name = label or entity

    overrides: dict[str, str] = {
        "items.create": f"创建「{name}」待办事项成功",
        "items.update": f"修改「{name}」待办事项成功",
        "items.delete": f"已删除待办事项「{name}」",
        "items.dispatch": f"已将「{name}」派发给员工",
        "tasks.create": f"创建「{name}」协作任务成功",
        "tasks.set_state": f"协作任务「{name}」状态已更新",
        "tasks.delete": f"已删除协作任务「{name}」",
        "employees.hire": f"已添加智能体员工「{name}」",
        "employees.create": f"已创建智能体员工「{name}」",
        "employees.update": f"已更新员工「{name}」配置",
        "employees.get": f"员工「{name}」",
        "employees.brief": f"员工「{name}」近况",
        "employees.list": "员工列表",
        "employees.departments": "部门列表",
        "employees.create_department": f"已创建部门「{name}」",
        "employees.rename_department": f"已重命名部门「{name}」",
        "employees.delete_department": f"已删除部门「{name}」",
        "employees.set_department_members": f"已更新部门「{name}」成员",
        "employees.set_department_head": f"已更新部门「{name}」负责人",
        "employees.org_status": "员工名册",
        "employees.board_overview": "员工看板",
        "employees.pause": f"已暂停员工「{name}」值班",
        "employees.resume": f"已恢复员工「{name}」值班",
        "employees.stop": f"已停止员工「{name}」当前轮次",
        "employees.chat_send": f"已向「{name}」发送消息",
        "employees.messages": f"员工「{name}」近况消息",
        "employees.bind_channel_begin": f"已为「{name}」生成绑定二维码",
        "employees.bind_channel_apply": f"已绑定本岗 AI 员工「{name}」",
        "agents.create": f"已创建 BOT「{name}」",
        "agents.update": f"已更新 BOT「{name}」配置",
        "agents.delete": f"已删除 BOT「{name}」",
        "knowledge.create": f"已创建知识库「{name}」",
        "knowledge.ingest": f"已向知识库写入笔记「{name}」",
        "knowledge.note_delete": f"已删除笔记「{name}」",
        "knowledge.delete": f"已删除知识库「{name}」",
        "knowledge.requeue": "已重排队卡住的知识库索引任务",
        "knowledge.reindex": f"已为知识库「{name}」排队重索引",
        "workflow.run": f"已启动工作流「{name}」",
        "workflow.stop": "已停止工作流运行",
        "workflow.resume": "已恢复工作流运行",
        "workflow.recover": "已从断点续跑工作流",
        "workflow.create": f"已创建工作流「{name}」",
        "workflow.generate": f"已生成工作流「{name}」",
        "workflow.update": f"已更新工作流「{name}」",
        "workflow.duplicate": f"已复制工作流「{name}」",
        "workflow.publish": f"工作流「{name}」已发布",
        "workflow.unpublish": f"工作流「{name}」已退回草稿",
        "workflow.delete": f"已删除工作流「{name}」",
        "workflow.restore_revision": f"工作流「{name}」已恢复历史版本",
        "settings.set_default_model": f"默认模型已改为「{name}」",
        "settings.create_model": f"已添加模型配置「{name}」",
        "settings.update_model": f"已更新模型配置「{name}」",
        "settings.delete_model": f"已删除模型配置「{name}」",
        "mcp.add": f"已添加 MCP「{name}」",
        "mcp.remove": f"已删除 MCP「{name}」",
        "org.install": f"已安装资源包「{name}」",
        "org.uninstall": f"已卸载资源包「{name}」",
        "org.export": f"已导出资源包「{name}」",
        "org.market_install": f"已从市场安装「{name}」",
        "channels.set_config": f"已更新渠道「{name}」配置",
        "channels.enable": f"已{'启用' if args.get('enabled', True) else '禁用'}渠道「{name}」",
        "channels.restart": f"已重启渠道「{name}」",
        "channels.registration_apply": f"已写入渠道「{name}」凭证",
        "assets.init": "资产中心目录已初始化",
        "assets.migrate": "资产迁移已完成",
        "assets.export": f"已导出资产包「{name}」",
        "assets.import": f"已导入资产包到「{name}」",
        "employees.wake": f"已唤醒「{name}」",
        "employees.dispatch": f"已派给「{name}」",
        "employees.migrate": "员工事项迁移已完成",
        "tasks.progress": f"任务「{name}」进度已更新",
        "tasks.cleanup_noise": "噪音任务清理已执行",
        "tasks.reclaim_zombies": "僵尸任务回收已执行",
        "eval.run": f"评测「{name}」已启动",
        "assets.update_profile": "用户画像已更新",
        "settings.patch_web_search": "联网搜索配置已更新",
        "settings.test_web_search": "联网搜索测试完成",
        "skills.enable": f"技能「{name}」已{'启用' if _arg_enabled(args, result) else '停用'}",
        "skills.install": f"已安装技能「{name}」",
        "skills.delete": f"已删除技能「{name}」",
        "mcp.set": "MCP 配置已更新",
        "automation.create": f"已创建定时任务「{name}」",
        "automation.update": f"已更新定时任务「{name}」",
        "automation.set_status": f"定时任务「{name}」已更新状态",
        "automation.delete": f"已删除定时任务「{name}」",
        "approvals.approve": f"已批准「{name}」",
        "approvals.reject": f"已驳回「{name}」",
        "verification.start": f"已开启验证轮次「{name}」",
        "verification.init": f"已初始化验证轮次「{name}」",
        "verification.step": f"已记录验证步骤「{name}」",
        "verification.update": f"已更新验证轮次「{name}」",
        "verification.conclude": f"验证轮次「{name}」已结束",
        "verification.delete": f"已删除验证轮次「{name}」",
        "appearance.patch": "界面外观已更新",
        "diagnostics.status": "系统运行状态",
        "sessions.status": "当前对话状态",
    }
    if action == "sessions.compact":
        return "上下文已压缩" if result.get("changed") else "上下文无需压缩"
    if action in overrides:
        return overrides[action]

    if verb in {"create", "save", "install", "hire", "ingest", "start", "init"}:
        return f"创建「{name}」{entity}成功" if verb != "hire" else f"已添加{entity}「{name}」"
    if verb in {"update", "set", "patch", "set_state", "set_status", "step", "conclude"}:
        return f"修改「{name}」{entity}成功" if name != entity else f"{entity}已更新"
    if verb in {"delete", "archive", "clear", "delete_fact", "note_delete", "reject"}:
        return f"已删除{entity}「{name}」" if name != entity else f"已删除{entity}"
    if verb in {"enable"}:
        state = "启用" if _arg_enabled(args, result) else "停用"
        return f"{entity}「{name}」已{state}"
    if verb in {"run"}:
        return f"已启动{entity}「{name}」"
    if verb in {"stop"}:
        return f"已停止{entity}"
    if verb in {"approve"}:
        return f"已批准「{name}」"
    if verb in {"dispatch"}:
        return f"已将「{name}」派发出去"
    if verb in {"pause", "resume"}:
        return f"员工「{name}」已{'暂停' if verb == 'pause' else '恢复'}"
    return f"{entity}操作成功"


def _arg_enabled(args: dict[str, Any], result: dict[str, Any]) -> bool:
    if "enabled" in result:
        return bool(result.get("enabled"))
    if "enabled" in args:
        return bool(args.get("enabled"))
    status = _first_str(result.get("status"), args.get("status")).lower()
    if status in {"active", "enabled", "on"}:
        return True
    if status in {"paused", "disabled", "off", "inactive"}:
        return False
    return True


def _build_subtitle(domain: str, action: str, result: dict[str, Any]) -> str:
    guide = domain_guide(domain)
    base = str(guide.get("title") or DOMAIN_ENTITY_ZH.get(domain) or domain)
    # Create/hire: prefer bindings checklist so users can verify what landed.
    if action in {"employees.create", "employees.hire", "agents.create"}:
        bind_sub = _bindings_subtitle(result)
        if bind_sub:
            return bind_sub
    hint = _first_str(result.get("hint"))
    if hint and len(hint) <= 120:
        return hint
    if action.startswith("items.") or action.startswith("tasks."):
        # 【self-evolution-bot · 2026-11-19 · 第60轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：按动作名判「有没有真的写入」，不再按域前缀无条件说「已记入」。
        # 为什么：原来 `action.startswith("tasks.")` / `("items.")` 一律返回
        # 「已记入任务中心」，于是一次 `tasks.list`（total 291，纯读取）、
        # `tasks.get`、`tasks.execution_trail`、`items.list`、`items.get` 都在面板上
        # 显示「已记入任务中心 · 协作任务」——**没发生任何写操作却说记入了**。
        # 现网实测（第60轮逐个真调）这 5 个只读动作全中招。这是假的状态变更提示，
        # 用户会以为刚建了单。改为：只有真正落库的动作才说「已记入」。
        leaf = action.split(".", 1)[-1]
        wrote = leaf in {
            "create",
            "update",
            "progress",
            "set_state",
            "dispatch",
            "delete",
            "cleanup_noise",
            "reclaim_zombies",
        }
        entity_zh = "协作任务" if action.startswith("tasks.") else "我的事项"
        if wrote:
            return f"已记入任务中心 · {entity_zh}"
        total = result.get("total")
        count = result.get("count")
        if total is not None:
            return f"{entity_zh}共 {total} 条" + (f"，本页 {count} 条" if count is not None else "")
        return f"可在任务中心查看 · {entity_zh}"
    if action == "employees.bind_channel_begin":
        ch = _first_str(result.get("channel")).lower()
        label = {"feishu": "飞书", "wecom": "企微"}.get(ch, "IM")
        if _first_str(result.get("qr_url"), result.get("qrUrl")):
            return f"{label}扫码绑定本岗 AI 员工"
        return f"正在获取{label}二维码…"
    if action == "employees.bind_channel_apply":
        return "本岗 AI 员工已绑定渠道"
    if action in {"employees.create", "employees.hire", "agents.create"}:
        return "可对话、派发或扫码绑定渠道"
    if action.startswith("agents."):
        return "可在 BOT 页查看"
    if action.startswith("employees."):
        return "可在 BOT 页查看"
    if action.startswith("workflow."):
        return "可在工作流/应用页查看运行"
    if action.startswith("settings."):
        return "可在设置页查看"
    if action.startswith("skills."):
        return "可在技能页查看"
    if action.startswith("mcp."):
        servers = result.get("mcp_servers") or result.get("servers")
        if isinstance(servers, dict):
            return f"共 {len(servers)} 个 MCP 服务器"
        if isinstance(servers, list):
            return f"共 {len(servers)} 个 MCP 服务器"
        return "可在工具/MCP 页查看"
    if action.startswith("automation."):
        return "可在自动化页查看"
    if action == "diagnostics.status":
        overall = _first_str(result.get("overall"), _as_dict(result.get("service")).get("status"))
        ports = _as_dict(result.get("ports"))
        backend = ports.get("backend") or ports.get("gateway")
        frontend = ports.get("frontend")
        bits: list[str] = []
        if overall:
            bits.append(f"总览 {overall}")
        if backend is not None:
            bits.append(f"后端 {backend}")
        if frontend is not None:
            bits.append(f"前端 {frontend}")
        return " · ".join(bits) if bits else "当前服务运行快照"
    if action == "sessions.status":
        usage = _as_dict(result.get("context_usage"))
        pct = usage.get("pct")
        run_status = _first_str(result.get("run_status")) or "idle"
        msg_n = result.get("message_count")
        bits = [f"运行 {run_status}"]
        if msg_n is not None:
            bits.append(f"{msg_n} 条消息")
        if pct is not None:
            bits.append(f"上下文 {pct}%")
        return " · ".join(bits)
    if action == "sessions.compact":
        if result.get("changed"):
            before_t = result.get("before_gate_tokens")
            after_t = result.get("after_gate_tokens")
            if before_t is not None and after_t is not None:
                return f"Token {before_t} → {after_t}"
            return "已写入压缩摘要"
        return _first_str(result.get("hint")) or "占用未减少"
    return base


def _bindings_subtitle(result: dict[str, Any]) -> str:
    """Compact one-line binding summary for create/hire success cards."""
    try:
        from evoflow.admin.assistant_guides import collect_bindings_snapshot, format_bindings_checklist
    except Exception:
        return ""
    lines = format_bindings_checklist(collect_bindings_snapshot(result))
    if not lines:
        return ""
    # Prefer short values after the Chinese colon.
    bits: list[str] = []
    for line in lines:
        if "：" in line:
            label, _, value = line.partition("：")
            bits.append(f"{label} {value}")
        else:
            bits.append(line)
    text = " · ".join(bits)
    return text if len(text) <= 120 else text[:117] + "…"


def _build_details(args: dict[str, Any], result: dict[str, Any]) -> list[dict[str, str]]:
    details: list[dict[str, str]] = []
    action_name = _first_str(result.get("action"), args.get("action"))
    if action_name == "diagnostics.status":
        ports = _as_dict(result.get("ports"))
        paths = _as_dict(result.get("paths"))
        install = _as_dict(result.get("install"))
        service = _as_dict(result.get("service"))
        overall = _first_str(result.get("overall"), service.get("status"))
        if overall:
            details.append({"label": "状态", "value": overall})
        backend = ports.get("backend") or ports.get("gateway")
        frontend = ports.get("frontend")
        if backend is not None:
            details.append({"label": "后端端口", "value": str(backend)})
        if frontend is not None:
            details.append({"label": "前端端口", "value": str(frontend)})
        system_ports = ports.get("system")
        if isinstance(system_ports, list) and system_ports:
            bits = [f"{row.get('role')}:{row.get('port')}" for row in system_ports if isinstance(row, dict) and row.get("port") is not None]
            if bits:
                details.append({"label": "系统端口", "value": " · ".join(bits)})
        data_dir = _first_str(paths.get("data_dir"))
        if data_dir:
            details.append({"label": "数据目录", "value": data_dir})
        install_dir = _first_str(install.get("path"))
        if install_dir:
            details.append({"label": "安装目录", "value": install_dir})
        return details[:6]

    if action_name == "sessions.status":
        run_status = _first_str(result.get("run_status")) or "idle"
        details.append({"label": "运行", "value": run_status})
        if result.get("message_count") is not None:
            details.append({"label": "消息", "value": str(result.get("message_count"))})
        usage = _as_dict(result.get("context_usage"))
        if usage.get("pct") is not None:
            used = usage.get("used_tokens")
            window = usage.get("window_tokens")
            details.append(
                {
                    "label": "上下文",
                    "value": f"{usage.get('pct')}%"
                    + (f"（{used}/{window}）" if used is not None and window else ""),
                }
            )
        compact = _as_dict(result.get("compaction"))
        if compact:
            details.append(
                {
                    "label": "压缩",
                    "value": "已有摘要" if compact.get("has_summary") else "无摘要",
                }
            )
        sk = _first_str(result.get("session_key"))
        if sk:
            details.append({"label": "会话", "value": sk[:40]})
        return details[:6]

    if action_name == "sessions.compact":
        details.append({"label": "结果", "value": "已压缩" if result.get("changed") else "未变化"})
        before_t = result.get("before_gate_tokens")
        after_t = result.get("after_gate_tokens")
        if before_t is not None and after_t is not None:
            details.append({"label": "Token", "value": f"{before_t} → {after_t}"})
        before_m = result.get("before_message_count")
        after_m = result.get("after_message_count")
        if before_m is not None and after_m is not None:
            details.append({"label": "消息", "value": f"{before_m} → {after_m}"})
        if result.get("running_during_compact"):
            details.append({"label": "提示", "value": "对后续轮次生效"})
        return details[:6]

    item = _as_dict(result.get("item"))
    due = _first_str(item.get("due_at"), args.get("due_at"), args.get("due"))
    if due:
        details.append({"label": "截止", "value": due})
    priority = _first_str(item.get("priority"), args.get("priority"))
    if priority:
        details.append({"label": "优先级", "value": priority})
    status = _first_str(item.get("status"), result.get("status"), args.get("status"), args.get("state"))
    if status:
        details.append({"label": "状态", "value": status})
    run_id = _first_str(result.get("runId"), result.get("run_id"))
    if run_id:
        details.append({"label": "运行", "value": run_id[:24]})
    assignee = _first_str(args.get("agent_code"), args.get("assignee"), result.get("agent_code"))
    if assignee and "dispatch" in str(result.get("action") or ""):
        details.append({"label": "派给", "value": assignee})

    # Always surface bindings when present (action may be filled later by the caller).
    if result.get("bindings_applied") or _as_dict(result.get("agent")).get("bindings_applied") or _first_str(
        result.get("action")
    ) in {"employees.create", "employees.hire", "agents.create"}:
        try:
            from evoflow.admin.assistant_guides import collect_bindings_snapshot, format_bindings_checklist

            for line in format_bindings_checklist(collect_bindings_snapshot(result)):
                if "：" not in line:
                    continue
                label, _, value = line.partition("：")
                details.append({"label": label.strip(), "value": value.strip()})
        except Exception:
            pass
    return details[:6]


def _employee_owned_session_key(session_key: str, agent_code: str) -> str:
    """仅保留本岗 proactive session；丢弃注入进来的主聊 / 其它岗 key。

    ``platform`` 工具常把调用方 ``session_key``（agent:main:…）塞进 args，
    若原样写入 employeeProcess CTA，右栏会订到左侧主聊同一条流。
    """
    sk = str(session_key or "").strip()
    code = str(agent_code or "").strip()
    if not sk or not code:
        return ""
    try:
        from evoflow.proactive.chat_session import is_proactive_session_key, parse_proactive_session_key

        if not is_proactive_session_key(sk):
            return ""
        parsed = parse_proactive_session_key(sk)
        if str(parsed.get("agent_code") or "").strip() != code:
            return ""
        return sk
    except Exception:
        return ""


def _employee_process_cta(
    *,
    task_id: str,
    agent_code: str,
    round_id: str = "",
    round_stamp: str = "",
    role_name: str = "",
    session_key: str = "",
    label: str = "查看进度",
    auto_open: bool = False,
) -> dict[str, Any]:
    code = str(agent_code or "").strip()
    # 无 task 时用 live:{code} 占位，保证前端能挂右栏进度（V4 面板按 agentCode 跟会话）
    tid = str(task_id or "").strip() or (f"live:{code}" if code else "")
    data: dict[str, Any] = {"taskId": tid, "agentCode": code, "busy": True}
    if round_id:
        data["roundId"] = round_id
    # 【self-evolution-bot · 2026-11-20 · 第95轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：把「本次派发时刻」单独下发给右栏（roundStamp），与 roundId 并存。
    # 为什么：roundId 在派单路径恒为空（见上层注释），前端「换轮不继承旧手挑会话」
    # 的判据需要一个**每轮必变**的值；roundStamp 只服务这个判据，不参与会话键拼接。
    stamp = str(round_stamp or "").strip()
    if stamp:
        data["roundStamp"] = stamp
    sk = _employee_owned_session_key(session_key, code)
    if sk:
        data["sessionKey"] = sk
    nice = str(role_name or "").strip()
    if nice:
        data["roleName"] = nice
        data["title"] = nice
        data["entityLabel"] = nice
    # 标签用员工名，避免显示「执行过程」或 path
    stage: dict[str, Any] = {
        "kind": "employeeProcess",
        "title": nice or code or "执行过程",
        "layout": "wide",
        "data": data,
    }
    out: dict[str, Any] = {
        "label": str(label or "查看进度").strip() or "查看进度",
        "openStage": stage,
    }
    if auto_open:
        out["autoOpen"] = True
    return out


def _progress_open_stage_action(
    action: str,
    domain: str,
    entity_id: str,
    args: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any] | None:
    """CTA that opens right-stage progress (does not navigate away).

    ``autoOpen: true`` expands the panel as soon as the tool result lands
    (workflow run / employee dispatch·wake). Create-definition-only actions stay
    click-to-open unless the agent also calls ``ui.show``.
    """
    task = _as_dict(result.get("task"))
    run = _as_dict(result.get("run"))
    tid = _first_str(
        task.get("id"),
        result.get("task_id"),
        result.get("taskId"),
        result.get("related_task_id"),
        result.get("relatedTaskId"),
        run.get("task_id"),
        run.get("taskId"),
        args.get("task_id"),
        args.get("taskId"),
        args.get("related_task_id"),
        args.get("relatedTaskId"),
        entity_id if domain == "tasks" else "",
    )
    assigned = _first_str(
        task.get("assigned_to"),
        result.get("assigned_to"),
        result.get("agent_code"),
        result.get("agentCode"),
        args.get("assignee"),
        args.get("assigned_to"),
        args.get("agent_code"),
        args.get("agentCode"),
        entity_id if domain == "employees" else "",
    )
    source = _first_str(task.get("source"), result.get("source"), args.get("source")).lower()
    round_id = _first_str(
        result.get("round_id"),
        result.get("roundId"),
        task.get("round_id"),
        task.get("source_ref"),
        args.get("round_id"),
    )
    # 【self-evolution-bot · 2026-11-20 · 第95轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：新增独立的 `round_stamp`（= 本次派发时刻），不改 round_id 语义。
    # 为什么：`employees.dispatch` 的 in-process 分支回的是**调用方传入的** round_id
    # （`round_id_s or None`），真实轮次 preview_round 在后台任务里生成、不回传；
    # Platform 工具调 dispatch 时又不带 round_id ⇒ 前端拿到的 roundId 恒为空，
    # 「换轮不继承旧会话」的判据永远不触发（死代码），症状就是派了新任务、右栏
    # 仍死盯用户上次手挑的历史对话。round_id 不能挪用：前端拿它去匹配 `:duty:`
    # 会话键，塞时间戳会污染匹配。故单开一个只为「这一轮有没有变」服务的字段。
    round_stamp = _first_str(
        result.get("dispatched_at"),
        result.get("dispatchedAt"),
        task.get("last_dispatch_at"),
    )
    role_name = _first_str(
        result.get("role_name"),
        result.get("roleName"),
        task.get("role_name"),
        args.get("role_name"),
        _as_dict(result.get("role")).get("role_name"),
        _pick_label(action, args, result) if domain == "employees" else "",
    )

    # 叫醒 / 派活 / 恢复：有 agent 就开员工实时进度（对话面板）；有 task 更佳
    if domain == "employees" and action in {
        "employees.wake",
        "employees.dispatch",
        "employees.resume",
        "employees.create",
        "employees.hire",
        "employees.chat_send",
    }:
        if not assigned:
            return None
        # 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：把写死的 4 个动作名换成真源 should_auto_open(action)；
        # create/hire 仍保留「已带 tid 才挂进度」的约束。
        # 为什么：原来这里自己写了一份白名单，与 stage/right_panel_kinds.py 的
        # AUTO_OPEN_ACTIONS 并存；本函数后面 employees 详情分支又把 employees.get /
        # employees.brief（READ_ONLY_ACTIONS 成员）auto_open=True，同一文件两套判据打架。
        from evoflow.stage.right_panel_kinds import should_auto_open

        auto = should_auto_open(action)
        if action in {"employees.create", "employees.hire"} and not tid:
            auto = False
        if not auto:
            return None
        # result 优先；args.session_key 常是主聊注入，_employee_process_cta 会再过滤
        sk = _first_str(result.get("session_key"), result.get("sessionKey"), args.get("session_key"))
        return _employee_process_cta(
            task_id=tid if tid and not str(tid).startswith("live:") else _first_str(result.get("task_id"), args.get("task_id")),
            agent_code=assigned,
            round_id=round_id,
            round_stamp=round_stamp,
            role_name=role_name,
            session_key=sk,
            label="打开对话" if action == "employees.chat_send" else "查看进度",
            auto_open=True,
        )

    # 事项派发给员工并派生 Task → 员工过程（默认 wake_now，可立刻看执行）
    if domain == "items" and action == "items.dispatch":
        if tid and assigned:
            return _employee_process_cta(
                task_id=tid,
                agent_code=assigned,
                round_id=round_id,
                round_stamp=round_stamp,
                role_name=role_name,
                auto_open=True,
            )
        return None

    if domain == "tasks" and tid:
        # 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：这里原来对「任何带 tid 的 tasks.* 动作」都返回 autoOpen=True 的进度 CTA
        # ——包括 tasks.get / tasks.execution_trail 这类纯只读查询。
        # 为什么：用户点「看看这个任务怎么样了」不该被撑开一整块工作流图；只有真在办事
        # （派发/建/改状态）才自动展开，其余仍出 CTA 但由用户点开。判据只问真源。
        from evoflow.stage.right_panel_kinds import should_auto_open as _sao

        if not _sao(action):
            return None
        # 岗位/值班派发 → 员工过程；其余协作任务 → 工作流图（与 workflow.run 一样立刻 autoOpen）
        if source == "role" and assigned:
            return _employee_process_cta(
                task_id=tid,
                agent_code=assigned,
                round_id=round_id,
                round_stamp=round_stamp,
                role_name=role_name,
                auto_open=True,
            )
        return {
            "label": "查看进度",
            "autoOpen": True,
            "openStage": {"kind": "collab-workflow", "data": {"mainTaskId": tid}},
        }

    # 平台操作工作流运行：跑 / 恢复 / 续跑 → 右栏工作流图（并 autoOpen）
    # 文案用「打开工作流」：与通知 CTA 一致，点开的是本次运行（collab-workflow），不是 /apps 菜单
    if domain == "workflow" and action in {
        "workflow.run",
        "workflow.resume",
        "workflow.recover",
        "workflow.run_status",
    }:
        if tid:
            app_id = _first_str(
                result.get("appId"),
                result.get("app_id"),
                args.get("appId"),
                args.get("app_id"),
            )
            run_id = _first_str(
                result.get("runId"),
                result.get("run_id"),
                _as_dict(result.get("run")).get("run_id"),
                _as_dict(result.get("run")).get("id"),
            )
            # 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
            # 改了什么：autoOpen 由写死的 True 改为真源 should_auto_open(action)。
            # 为什么：这个 if 列表里含 workflow.run_status（read，属 READ_ONLY_ACTIONS），
            # 写死 True 等于「只查一下运行状态」也强行撑开右栏 —— 正是用户说的
            # 「莫名其妙打开」。run/resume/recover 在白名单里，autoOk 仍为真，行为不变。
            out: dict[str, Any] = {
                "label": "打开工作流",
                "autoOpen": _read_action_auto_open(action),
                "openStage": {"kind": "collab-workflow", "data": {"mainTaskId": tid}},
            }
            # 右栏挂载失败时回落深链（勿用 /apps 列表）
            if app_id and run_id:
                out["route"] = f"/apps/{app_id}/run?runId={run_id}"
            return out
        return None

    return None


def _entity_removed_by_action(action: str) -> bool:
    """Delete/archive/clear: entity is gone — do not offer 「查看xxx」 deep links."""
    verb = _action_verb(action)
    return verb in {"delete", "archive", "clear", "note_delete"}


def _shell_page_cta(
    *,
    label: str,
    path: str,
    mount_id: str = "",
    title: str = "",
    auto_open: bool = False,
    focus_id: str = "",
    route: str = "",
) -> dict[str, Any]:
    """右栏挂载壳页面（与菜单同一 path）；保留 route 供旧客户端 / 挂载失败回落。"""
    p = str(path or "").strip()
    # 标签用实体名（员工/任务名）；绝不用 path，避免右栏 tab 显示成链接
    nice = str(title or "").strip()
    if not nice or nice.startswith("/") or nice.startswith("#/"):
        mid = str(mount_id or "")
        if mid.startswith("employees"):
            nice = "员工"
        elif mid.startswith("tasks"):
            nice = "任务"
        elif mid.startswith("items"):
            nice = "待办"
        elif mid.startswith("apps") or mid.startswith("workflow"):
            nice = "工作流"
        else:
            nice = str(label or "页面").strip() or "页面"
    data: dict[str, Any] = {
        "path": p,
        "route": p,
        "mountId": str(mount_id or "").strip(),
        "title": nice,
        "entityLabel": nice,
    }
    fid = str(focus_id or "").strip()
    if fid:
        data["focusId"] = fid
    out: dict[str, Any] = {
        "label": label,
        "route": str(route or p).strip() or p,
        "openStage": {
            "kind": "shell-page",
            "title": nice,
            "layout": "wide",
            "data": data,
        },
    }
    if auto_open:
        out["autoOpen"] = True
    return out


def _build_actions(
    action: str,
    domain: str,
    entity_id: str,
    args: dict[str, Any],
    result: dict[str, Any],
) -> list[dict[str, Any]]:
    actions: list[dict[str, Any]] = []
    progress = _progress_open_stage_action(action, domain, entity_id, args, result)
    if progress:
        actions.append(progress)

    # 删除类操作：仍发平台通知，但不挂「查看员工/任务/…」——目标已不存在。
    if _entity_removed_by_action(action):
        return actions

    # 已有进度侧栏 CTA 时，详情页不要再 autoOpen 抢栏（可点「查看xxx」）
    has_progress_stage = bool(progress and isinstance(progress.get("openStage"), dict))

    app_id = _first_str(result.get("appId"), result.get("app_id"))
    run_id = _first_str(result.get("runId"), result.get("run_id"))
    entity_label = _pick_label(action, args, result)

    if domain == "items" and action in {"items.list"}:
        actions.append(
            _shell_page_cta(
                label="打开待办",
                path="/tasks/items",
                mount_id="items.board",
                title="待办",
                route="/tasks?tab=items",
                # 纯列表查询：只出可点通知卡，不自动展开（第87轮）
                auto_open=_read_action_auto_open(action),
            )
        )
    elif domain == "items" and entity_id:
        # 右栏挂待办列表（shell path）；主区回落仍用 #/tasks?tab=items
        actions.append(
            _shell_page_cta(
                label="查看事项",
                path="/tasks/items",
                mount_id="items.board",
                title=entity_label or "待办",
                focus_id=entity_id,
                route=f"/tasks?tab=items&focus={entity_id}",
                # 【self-evolution-bot · 2026-11-20 · 第87轮 · 模型:deepseek-v4.1-flash-1017】
                # 改了什么：删掉死条件 `and action in {"items.create","items.update"}`，
                # 原注释「只有 create/update 才允许自动展开」与真源矛盾。
                # 为什么：should_auto_open 对 items.* 四个动作全返 False（AUTO_OPEN_ACTIONS
                # 里根本没有 items.create/update），那段 and 永远不成立＝死代码；
                # 留着只会让下一个读代码的人以为待办创建会自动弹栏。
                auto_open=(not has_progress_stage) and _read_action_auto_open(action),
            )
        )
    elif domain == "employees" and action in {
        "employees.list",
        "employees.departments",
        "employees.org_status",
        "employees.board_overview",
    }:
        # 列表 / 部门 / 名册 / 看板 → BOT 墙；详情走 /proactive/:code
        actions.append(
            _shell_page_cta(
                label="打开 BOT",
                path="/proactive",
                mount_id="employees.board",
                title="BOT",
                # 全是只读查询：不自动展开（第87轮）
                auto_open=_read_action_auto_open(action),
            )
        )
    elif domain == "tasks" and action in {"tasks.list"}:
        actions.append(
            _shell_page_cta(
                label="打开任务",
                path="/tasks",
                mount_id="tasks.board",
                title="任务",
                # 纯列表查询：不自动展开（第87轮）
                auto_open=_read_action_auto_open(action),
            )
        )
    elif domain == "tasks" and entity_id:
        # 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：删掉写死的 {"tasks.create","tasks.update","tasks.set_state","tasks.get"}。
        # 为什么：tasks.get 是 READ_ONLY_ACTIONS 成员（只读），写在这等于自己绕过统一判据；
        # 用户「只查一下任务」也被强行撑开右栏。现在只问真源 should_auto_open。
        auto = (not has_progress_stage) and _read_action_auto_open(action)
        actions.append(
            _shell_page_cta(
                label="查看任务",
                path=f"/task/{entity_id}",
                mount_id="tasks.detail",
                title=entity_label or entity_id,
                auto_open=auto,
            )
        )
    elif domain == "employees" and entity_id:
        # 【self-evolution-bot · 2026-11-20 · 第88轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：删掉写死的 {"employees.create","employees.hire","employees.update",
        # "employees.get","employees.brief"}，改问真源 should_auto_open(action)。
        # 为什么：employees.get / employees.brief 都在 READ_ONLY_ACTIONS 里，写死的集合
        # 让「看一眼谁在干嘛」也自动撑开右栏 —— 用户说的「莫名其妙打开」就有这两条。
        # 只有 create/hire/update 之类真改状态的动作才该抢视线。
        auto = (not has_progress_stage) and _read_action_auto_open(action)
        actions.append(
            _shell_page_cta(
                label="查看 BOT",
                path=f"/proactive/{entity_id}",
                mount_id="employees.detail",
                title=entity_label or entity_id,
                auto_open=auto,
            )
        )
    elif domain == "agents":
        # agents 与 employees 同一概念（BOT）；勿再跳退役的 /agents 列表页
        auto = (not has_progress_stage) and _read_action_auto_open(action)
        if entity_id:
            actions.append(
                _shell_page_cta(
                    label="查看 BOT",
                    path=f"/proactive/{entity_id}",
                    mount_id="employees.detail",
                    title=entity_label or entity_id,
                    auto_open=auto,
                )
            )
        else:
            actions.append(
                _shell_page_cta(
                    label="打开 BOT",
                    path="/proactive",
                    mount_id="employees.board",
                    title="BOT",
                    auto_open=auto,
                )
            )
    elif domain == "knowledge":
        vid = _first_str(
            result.get("kbId"),
            result.get("kb_id"),
            result.get("vaultId"),
            result.get("vault_id"),
            _as_dict(result.get("base")).get("id"),
            entity_id,
        )
        if vid:
            actions.append({"label": "查看知识库", "route": f"/knowledge/owned/{vid}"})
        else:
            actions.append({"label": "打开知识库", "route": "/knowledge"})
    elif domain == "workflow":
        # args 兜底：handler 偶发未 hoist app_id 时仍能给深链
        if not app_id:
            app_id = _first_str(args.get("appId"), args.get("app_id"), args.get("id"))
        tid = _first_str(
            result.get("task_id"),
            result.get("taskId"),
            _as_dict(result.get("run")).get("task_id"),
            _as_dict(result.get("run")).get("taskId"),
        )
        if has_progress_stage:
            # 进度 CTA 已是右栏本次运行；勿再塞 /apps 菜单（用户会点「打开工作流」跳错）
            pass
        elif tid:
            actions.append(
                {
                    "label": "打开工作流",
                    "autoOpen": True,
                    "openStage": {"kind": "collab-workflow", "data": {"mainTaskId": tid}},
                }
            )
        elif app_id and run_id:
            actions.append({"label": "查看运行", "route": f"/apps/{app_id}/run?runId={run_id}"})
        elif app_id:
            actions.append({"label": "编辑应用", "route": f"/apps/{app_id}"})
        # 无 task / app：不挂假 CTA（避免整窗跳到工作流列表）
    elif domain == "settings":
        if "model" in action:
            actions.append({"label": "模型设置", "route": "/models"})
        else:
            actions.append({"label": "打开设置", "route": "/settings"})
    elif domain == "skills":
        # `/skills` 是资源中心「体验/市场」页，不是设置里的技能管理。
        actions.append(
            {"label": "打开技能", "route": "/settings?tab=skill-management"}
        )
    elif domain == "mcp":
        actions.append(
            {"label": "打开 MCP", "route": "/settings?tab=mcp-connectors"}
        )
    elif domain == "automation" and entity_id:
        actions.append({"label": "查看自动化", "route": f"/automation?id={entity_id}"})
    elif domain == "automation":
        actions.append({"label": "打开自动化", "route": "/automation"})
    elif domain == "approvals":
        actions.append({"label": "查看审批", "route": "/tasks?status=pending"})
    elif domain == "memory":
        actions.append({"label": "打开记忆", "route": "/memory"})
    elif domain == "appearance":
        actions.append({"label": "打开外观设置", "route": "/settings"})
    return actions


# 只读但应自动打开壳页面（右栏 shell-page）的 action：详情 / 列表 / 近况 / 名册
#
# 【self-evolution-bot · 2026-11-20 · 第87轮 · 模型:deepseek-v4.1-flash-1017】
# 改了什么：只读动作不再自动展开右栏——下面这张表仍保留为「可出通知卡（可点开）」
# 的白名单，但 auto_open 一律置 False。
# 为什么：用户 2026-11-20 明确要求「有通知就够了，右侧不要突然展开」。原来
# employees.list / tasks.list / items.list 这类纯查询一被调用就把右栏顶开，
# 这是「莫名其妙打开东西」的头号来源。自动展开只保留给真在办事的动作
# （employees.wake/dispatch/resume/chat_send/create/hire、items.dispatch、
# workflow.run/resume/recover），判据统一走 stage.right_panel_kinds.should_auto_open。
_SHELL_PAGE_READ_ACTIONS = frozenset({
    "employees.get",
    "employees.brief",
    "employees.list",
    "employees.departments",
    "employees.org_status",
    "employees.board_overview",
    "employees.messages",
    "tasks.get",
    "tasks.list",
    "items.get",
    "items.list",
})


def _read_action_auto_open(action: str) -> bool:
    """只读动作的 autoOpen 取值：恒为 False（统一闸门，勿在调用点各写一遍）。"""
    from evoflow.stage.right_panel_kinds import should_auto_open

    return should_auto_open(action)

# 只读但要出反馈卡细节（不开壳页）的 action
_STATUS_CARD_READ_ACTIONS = frozenset({
    "diagnostics.status",
    "sessions.status",
})

_MEDIA_PREVIEW_ACTIONS = frozenset({
    "media.generate_image",
    "media.generate_video",
    "media.task_wait",
})


def _media_preview_items(result: dict[str, Any]) -> list[dict[str, Any]]:
    """Inline image/video preview payloads for V4 platform tool card.

    Uses normalized ``preview`` / paths first; falls back to shared vendor URL
    extract + ``evoflow_media_assets`` so MiniMax / Wan / Kling quirks still render.
    """
    items: list[dict[str, Any]] = []
    preview = _as_dict(result.get("preview"))
    kind = _first_str(preview.get("kind"), result.get("media_kind"), "image").lower()
    if kind not in {"image", "video"}:
        kind = "image"
    src = _first_str(
        preview.get("src"),
        preview.get("absolute_path"),
        result.get("absolute_path"),
        result.get("local_path"),
        result.get("url"),
    )
    if not src and isinstance(result.get("urls"), list) and result["urls"]:
        src = _first_str(result["urls"][0])
    remote = _first_str(result.get("url"), preview.get("url"))
    local = _first_str(result.get("absolute_path"), result.get("local_path"), preview.get("absolute_path"))

    if not src:
        try:
            from evoflow.community.media_generation.url_extract import (
                extract_media_urls,
                guess_media_kind,
            )

            for cand in extract_media_urls(result):
                src = cand
                kind = guess_media_kind(cand, default=kind)
                if cand.lower().startswith(("http://", "https://", "data:")):
                    remote = remote or cand
                else:
                    local = local or cand
                break
        except Exception:
            pass

    if not src:
        try:
            from evoflow.persistence.media_assets import get_media_asset_by_task

            row = get_media_asset_by_task(
                provider=_first_str(result.get("provider")) or "",
                task_id=_first_str(result.get("task_id"), result.get("taskId")) or "",
            )
            if isinstance(row, dict):
                src = _first_str(row.get("local_path"), row.get("result_url"), row.get("remote_url"))
                remote = remote or _first_str(row.get("remote_url"))
                local = local or _first_str(row.get("local_path"))
                mk = _first_str(row.get("media_kind"))
                if mk in {"image", "video"}:
                    kind = mk
        except Exception:
            pass

    if not src:
        return items
    if kind not in {"image", "video"}:
        kind = "video" if src.lower().endswith((".mp4", ".webm", ".mov", ".mkv", ".m4v")) else "image"
    mime = _first_str(preview.get("mimeType"), preview.get("mime_type"))
    if not mime:
        mime = "video/mp4" if kind == "video" else "image/png"
    items.append(
        {
            "kind": kind,
            "mimeType": mime,
            "artifactUri": src,
            "absolutePath": local or None,
            "url": remote or None,
        }
    )
    return items


def build_platform_ui_feedback(
    entry: PlatformAction,
    args: dict[str, Any],
    result: dict[str, Any],
) -> dict[str, Any] | None:
    """Return structured UI payload for successful write/destructive（及指定只读详情）platform actions."""
    if not result.get("ok"):
        return None
    if result.get("pending_confirm"):
        return None
    action = str(result.get("action") or entry.name).strip()
    if (
        entry.risk not in {"write", "destructive"}
        and action not in _SHELL_PAGE_READ_ACTIONS
        and action not in _STATUS_CARD_READ_ACTIONS
        and action not in _MEDIA_PREVIEW_ACTIONS
    ):
        return None
    # openai.chat / vision：答案就在工具正文，勿弹「OpenAI…操作成功」
    if action.startswith("openai."):
        return None

    domain = str(entry.domain or "").strip()
    verb = _action_verb(action)
    label = _pick_label(action, args, result)
    entity_id = _pick_entity_id(action, args, result)
    title = _build_title(action, domain, verb, label, args, result)
    subtitle = _build_subtitle(domain, action, result)
    # 只读壳页：少塞细节，避免「最新通知」太吵；状态卡保留 KPI 细节
    if action in _SHELL_PAGE_READ_ACTIONS:
        details = []
    else:
        details = _build_details(args, result)
    actions = _build_actions(action, domain, entity_id, args, result)

    kind = "warning" if entry.risk == "destructive" else "success"
    ui: dict[str, Any] = {
        "kind": kind,
        "verb": verb,
        "domain": domain,
        "entityType": domain,
        "entityLabel": label or DOMAIN_ENTITY_ZH.get(domain, domain),
        "entityId": entity_id or None,
        "icon": DOMAIN_ICON.get(domain, domain),
        "title": title,
        "subtitle": subtitle,
        "details": details,
        "actions": actions,
        "action": action,
    }
    # Per-employee IM bind: surface QR + session so the reply panel can show code and auto-apply.
    if action == "employees.bind_channel_begin":
        qr = _first_str(result.get("qr_url"), result.get("qrUrl"))
        session_id = _first_str(result.get("session_id"), result.get("sessionId"))
        channel = _first_str(result.get("channel"), args.get("channel"), args.get("name")) or "feishu"
        if qr:
            ui["qrUrl"] = qr
        if session_id:
            ui["sessionId"] = session_id
        ui["channel"] = channel.lower()
        ui["bindStatus"] = "pending"
        code = _first_str(result.get("agent_code"), result.get("agentCode"), entity_id, args.get("agent_code"))
        if code:
            ui["entityId"] = code
            ui["agentCode"] = code
    elif action == "employees.bind_channel_apply":
        ui["bindStatus"] = "bound"
        ui["channel"] = _first_str(result.get("channel"), args.get("channel")) or "feishu"
    elif action in _MEDIA_PREVIEW_ACTIONS:
        media_items = _media_preview_items(result)
        if media_items:
            ui["media"] = media_items
        status = _first_str(result.get("status"))
        if status:
            ui["mediaStatus"] = status
        task_id = _first_str(result.get("task_id"), result.get("taskId"))
        if task_id:
            ui["taskId"] = task_id
    return ui


def platform_ui_to_chat_artifact(
    ui: dict[str, Any],
    *,
    tool_call_id: str = "",
    action: str = "",
) -> dict[str, Any] | None:
    """Map platform UI feedback to a session-bound chat artifact (type=platform)."""
    title = _first_str(ui.get("title"))
    if not title:
        return None
    tcid = _first_str(tool_call_id)
    action_name = _first_str(ui.get("action"), action)
    entity_id = _first_str(ui.get("entityId"))
    if tcid:
        aid = f"platform:{tcid}"
    elif action_name:
        aid = f"platform:{action_name}:{entity_id or title}"
    else:
        aid = f"platform:{title}"
    actions = ui.get("actions") if isinstance(ui.get("actions"), list) else []
    route = ""
    for row in actions:
        if isinstance(row, dict) and _first_str(row.get("route")):
            route = _first_str(row.get("route"))
            break
    kind_raw = _first_str(ui.get("kind")).lower()
    kind = kind_raw if kind_raw in {"warning", "error"} else "success"
    item: dict[str, Any] = {
        "id": aid[:128],
        "type": "platform",
        "name": title,
        "label": title,
        "platformFeedbackKind": kind,
        "status": "new",
    }
    if route:
        item["url"] = route
    if action_name:
        item["platformAction"] = action_name
    domain = _first_str(ui.get("domain"))
    if domain:
        item["platformDomain"] = domain
    subtitle = _first_str(ui.get("subtitle"))
    if subtitle:
        item["platformSubtitle"] = subtitle
    if tcid:
        item["toolCallId"] = tcid
    if actions:
        item["platformActions"] = actions
    verb = _first_str(ui.get("verb"))
    if verb:
        item["platformVerb"] = verb
    entity_label = _first_str(ui.get("entityLabel"))
    if entity_label:
        item["platformEntityLabel"] = entity_label
    if entity_id:
        item["platformEntityId"] = entity_id
    return item
