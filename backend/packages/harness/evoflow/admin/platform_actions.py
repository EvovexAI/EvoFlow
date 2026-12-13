"""平台行政：单一注册表 + 说明书（catalog）+ 分发执行。

通用内置工具 ``platform`` 的后端（EvoFlow / 小V 等均可挂载）。
能力只加注册条目，不新增工具名。Handler 见 ``platform_handlers.py``。
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from evoflow.admin import platform_handlers as H
from evoflow.admin.errors import AdminError, NotFoundError, ValidationError

logger = logging.getLogger(__name__)

Handler = Callable[[dict[str, Any]], dict[str, Any]]

# Domains shown in catalog / help (keep in sync with registry)
PLATFORM_DOMAINS = (
    "knowledge",
    "workflow",
    "settings",
    "openai",
    "assets",
    "agents",
    "employees",
    "tasks",
    "items",
    "skills",
    "extensions",
    "plugins",
    "mcp",
    "org",
    "channels",
    "automation",
    "approvals",
    "sessions",
    "diagnostics",
    "verification",
    "appearance",
    "ui",
    "media",
    "eval",
)

# Per-domain routing copy for catalog / help (when to use + what lives here).
# Keep in sync with PLATFORM_DOMAINS and _build_registry action names.
DOMAIN_GUIDES: dict[str, dict[str, str]] = {
    "knowledge": {
        "title": "知识库",
        "when": "查/建/管平台自有知识库、语义检索文档、读写或删除笔记时",
        "not": "对话内临时 checklist 用 todo；岗位开单推进用 tasks 工具",
    },
    "workflow": {
        "title": "工作流/应用",
        "when": (
            "创建/改/发/删应用，从目标生成流程，复制、查版本、运行/暂停/恢复/查状态；"
            "建流前先查 agents.bindings / skills.list / knowledge.list / mcp.list，"
            "再按节点显式挂 skills/tools/mcp/knowledge（勿滞空再靠默认能力）"
        ),
        "not": "不是定时自动化（用 automation）；不是岗位 Task 板；不是侧栏 Agent应用网页（用 extensions）",
    },
    "settings": {
        "title": "设置（模型/联网搜索）",
        "when": (
            "改默认模型、增删/更新模型配置；单次文本推理用 settings.invoke_model（对齐 evoflow models invoke）；"
            "或帮用户配置/测通「联网搜索」"
            "（Agent Plan 官方用套餐专属 Key 调豆包搜索并自动接通；也可独立豆包/博查/Tavily）。"
            "用户说设置页太复杂、不会配搜索、豆包搜不通、Plan 联网怎么填时，优先在此域用对话代配；"
            "查系统是否已配置/可联网时也可读 diagnostics.status 的 web_search 段。"
        ),
        "not": (
            "看图/视觉理解用 openai.vision；OpenAI 形态 chat 也可用 openai.chat；"
            "不是用户画像（用 assets.*_profile / 资产中心）；不是 IM 渠道（用 channels）；"
            "不是临时搜一句网页（那用 web_search）；配好后搜网页仍用 web_search"
        ),
    },
    "openai": {
        "title": "OpenAI 兼容推理（chat / vision）",
        "when": (
            "要对已配置模型做单次文本分析（openai.chat）或看图理解（openai.vision）时；"
            "先 openai.models 看可用模型。对齐 CLI：evoflow openai models|chat|vision。"
        ),
        "not": (
            "改模型配置用 settings.*；生图/生视频用 media.*；"
            "对话主模型本身已在跑，勿用本域替代正常对话回复"
        ),
    },
    "assets": {
        "title": "资产中心",
        "when": "用户画像；或 Asset Hub 初始化/迁移/导出导入 .evoflow-pack 时",
        "not": "日常读写记忆笔记优先对话内 assets 工具；资源包整套场景用 org.*；旧 platform memory.* 已退役",
    },
    "agents": {
        "title": "BOT",
        "when": "CRUD BOT（soul/skills/capability_pack）；绑能力前先 agents.bindings → packs；与 employees 同一产品概念",
        "not": "雇成值班岗用 employees；勿把 bindings.tools 全表灌入；勿省略 tools 指望拿到全部工具；勿再引导到退役 /agents 页",
    },
    "employees": {
        "title": "BOT",
        "when": (
            "看名册汇总/跨岗看板/单岗近况（org_status、board_overview、brief）、"
            "列/建/改名/删部门、设成员与负责人（departments / create_department / "
            "rename_department / delete_department / set_department_members / set_department_head）、"
            "雇佣/暂停/恢复/唤醒/派新活/删除员工、改心跳、看工作日志、迁移旧事项到 Task、"
            "为岗位扫码绑飞书/企微（绑定本岗 AI 员工）时；新建优先 capability_pack=duty。"
            "日常对话/续聊/追问用 employees.chat_send（默认可多轮同线程）；"
            "仅新工单用 employees.dispatch；已有 Task 催办用 employees.wake；"
            "看近几条用 employees.messages；"
            "create/hire 后读 assistant_guide.say_to_user 告诉用户怎么用；"
            "绑渠道用 employees.bind_channel_*（不是 channels.registration_*）"
        ),
        "not": "改角色模板用 agents；开可执行工单用 tasks / items.dispatch；禁止 tools:null 灌全表；全局主机器人用 channels；部门群聊开合/@兜底是面板行为不是 platform",
    },
    "tasks": {
        "title": "协作任务台账（行政视角）",
        "when": "从行政侧列/查/建/改进度与状态/清理噪音或僵尸任务时",
        "not": (
            "跟员工闲聊/追问/多轮对齐不要建 Task，用 employees.chat_send；"
            "值班过程中开单/带 handlers 结案也可优先用专用工具 tasks；用户备忘录用 items；对话 checklist 用 todo"
        ),
    },
    "items": {
        "title": "用户事项/备忘",
        "when": "用户要记待办、备忘、截止日期；或把事项派给员工派生 Task 时",
        "not": "无责任人时仅备忘；对话内临时勾选用 todo；岗位执行中的工单用 tasks",
    },
    "skills": {
        "title": "技能",
        "when": "列出/查看/启用/安装/删除技能时",
        "not": "不是 MCP 服务器配置（用 mcp）；不是插件市场（用 plugins）；不是侧栏 Agent应用（用 extensions）",
    },
    "extensions": {
        "title": "Agent应用",
        "when": "侧栏 Agent应用（#/extensions）：列出/安装远程入口或本地目录、启用/禁用、卸载时",
        "not": "不是工作流 App（用 workflow）；不是插件市场（用 plugins）；不是技能包（用 skills）",
    },
    "plugins": {
        "title": "插件",
        "when": "插件市场：总览/安装/启停/更新/卸载插件，或添加/刷新/移除 marketplace 时",
        "not": "不是技能包（用 skills）；不是 MCP 直配（用 mcp）；不是侧栏 Agent应用网页（用 extensions）",
    },
    "mcp": {
        "title": "MCP",
        "when": "列出/增删/测通/整表替换 MCP 服务器，或 OAuth login/logout 时",
        "not": "不是技能包安装（用 skills）；不是插件市场（用 plugins）",
    },
    "org": {
        "title": "资源包",
        "when": "安装/预检/列出/卸载/导出组织资源包，或浏览/安装资源市场 pack 时",
        "not": "不是单个技能/插件/Agent应用安装（用 skills/plugins/extensions）；不是 Asset Hub 备份（用 evoflow assets）",
    },
    "channels": {
        "title": "IM 渠道",
        "when": (
            "查看/配置/启停飞书·企微·钉钉·微信渠道，扫码注册，查推送目标；"
            "往 IM 或部门群推文本/图片/文件用 channels.send_message（部门群当通道，传 dept_id 或在群 sticky 会话里调）"
            "（自动走当前会话来源，无需自选机器人）"
        ),
        "not": "不是模型/联网搜索（用 settings）；不是定时推送任务本身（用 automation）；Panel 内跟岗对话用 employees.chat_send",
    },
    "automation": {
        "title": "定时自动化",
        "when": "创建/列出/改/启停/删 Gateway 定时或 cron 自动化、看历史时",
        "not": "一次性跑工作流用 workflow.run；岗位心跳用 employees",
    },
    "approvals": {
        "title": "审批",
        "when": "列出待审批、批准或拒绝审批单时",
        "not": "不是任务状态本身（用 tasks.set_state / tasks 工具）",
    },
    "sessions": {
        "title": "会话与上下文",
        "when": (
            "查当前对话状态/上下文占用用 sessions.status；"
            "主动压缩上下文用 sessions.compact（confirm=true）；"
            "**自己已经通读过这段对话时**，把结构化摘要正文写进 summary 参数一并传，"
            "可免掉压缩模型重读一遍（更快、更准，因为它没有你手上的细节）；"
            "按关键词检索历史会话用 sessions.search"
        ),
        "not": "不是当前对话内 todo；不是系统级端口/目录（用 diagnostics.status）",
    },
    "diagnostics": {
        "title": "日志与异常诊断",
        "when": (
            "查当前系统运行状态（端口/前后端/服务是否就绪/数据目录/安装目录）用 diagnostics.status；"
            "系统报错、启动失败、任务跑挂；要知道有哪些日志源、哪些源有报错、汇总可转发的异常时间线时"
        ),
        "not": "不是会话内工具轨迹（用会话调试/任务详情）；不是改配置（用 settings）",
    },
    "verification": {
        "title": "系统验证",
        "when": "全平台/全流程串联验证：开一轮、记步骤（接口/入参出参/耗时）、更新进度、写结论与异常、按 roundId 复用时",
        "not": "不是评测中心回归（用 evoflow eval）；不是只扫日志（用 diagnostics）",
    },
    "appearance": {
        "title": "界面外观",
        "when": "改 EvoPanel 主题明暗、强调色色卡、自定义背景图/视频路径、液态玻璃开关与预设时",
        "not": "不是模型配置（用 settings.*）；改完后客户端会自动刷新界面",
    },
    "ui": {
        "title": "右侧面板 / 主窗口",
        "when": (
            "要开右侧栏/关闭面板时：工作流图、节点进度、员工执行过程、网页内嵌等；"
            "用户要盯进度时用 ui.show（勿对每次写操作都开）。"
            "要操作主窗口 DOM/产品动作（点按钮、填输入、开小V、发消息）用 ui.panel。"
        ),
        "not": (
            "不是改主题/液态玻璃等 appearance；不是整页路由（用方舟或 CTA）；"
            "侧栏网页浏览用 browser/skill，不是 ui.panel。"
        ),
    },
    "media": {
        "title": "生图/生视频",
        "when": (
            "用户要生成图片或视频时：先 media.catalog 看可用厂商与 Agent Plan 档位，"
            "再 media.generate_image / media.generate_video（写操作 confirm=true）；"
            "视频提交后用 media.task_wait 等结果。默认火山方舟 jimeng（Seedream/Seedance）。"
            "与 CLI / 技能侧 wan·kling 等媒体脚本同一套 provider factory。"
        ),
        "not": (
            "不是看图理解（用 openai.vision）；不是改媒体 API Key（设置页）；"
            "不是朗读/语音输入（创意媒体 TTS/ASR）；不要再调已退役的 media_* 独立工具名"
        ),
    },
    "eval": {
        "title": "评测中心",
        "when": "跑场景/观测评测、列用例与历史、查看某次 run 进度或详情时",
        "not": "不是系统验证轮次（用 verification）；不是只扫日志（用 diagnostics）",
    },
}


def domain_guide(domain: str) -> dict[str, str]:
    d = str(domain or "").strip().lower()
    base = DOMAIN_GUIDES.get(d, {})
    return {
        "domain": d,
        "title": base.get("title", d),
        "when": base.get("when", ""),
        "not": base.get("not", ""),
    }


@dataclass(frozen=True)
class PlatformAction:
    name: str
    domain: str
    summary: str
    risk: str  # read | write | destructive
    params: str
    examples: tuple[str, ...] = ()
    handler: Handler | None = None


def _parse_args(args_json: str | None) -> dict[str, Any]:
    raw = str(args_json or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except Exception as exc:
        raise ValidationError(f"args_json 不是合法 JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValidationError("args_json 必须是 JSON 对象")
    return data


def _truthy_confirm(args: dict[str, Any], confirm: bool) -> bool:
    if confirm:
        return True
    for key in ("confirm", "confirmed", "yes"):
        v = args.get(key)
        if v is True:
            return True
        if isinstance(v, str) and v.strip().lower() in {"1", "true", "yes", "y", "确认", "好", "可以"}:
            return True
    return False


_CARD_TITLE_MAX = 96


def _clip_card_title(text: str, max_len: int = _CARD_TITLE_MAX) -> str:
    s = str(text or "").strip()
    if len(s) <= max_len:
        return s
    return s[: max_len - 1].rstrip() + "…"


def _authored_card_title(args: dict[str, Any], result: dict[str, Any] | None = None) -> str | None:
    """仅认「给人看的标题」：与 action 同级 / args 内的 title、专名。

    对齐电脑控制：模型写中文 title；不从 op/method 等技术字段拼无意义串。
    """
    for key in (
        "title",
        "name",
        "display_name",
        "agent_name",
        "role_name",
        "skill_name",
        "label",
    ):
        v = args.get(key)
        if isinstance(v, str) and v.strip():
            return _clip_card_title(v.strip())
    if isinstance(result, dict):
        for key in ("name", "display_name", "role_name", "skill_name", "title"):
            v = result.get(key)
            if isinstance(v, str) and v.strip() and len(v.strip()) <= _CARD_TITLE_MAX:
                return _clip_card_title(v.strip())
    return None


def resolve_platform_card_title(
    entry: PlatformAction,
    args: dict[str, Any],
    *,
    result: dict[str, Any] | None = None,
) -> str | None:
    """有作者标题才返回；没有则 None（前端用中文动作短标签兜底，不发明技术串）。"""
    return _authored_card_title(args, result)


def _attach_platform_card_labels(
    result: dict[str, Any],
    entry: PlatformAction,
    args: dict[str, Any],
) -> dict[str, Any]:
    """与 ``action`` 同级 stamp：有作者 title 才写 ``title``；始终写 ``action_summary``。"""
    if not isinstance(result, dict):
        return result
    action_summary = str(entry.summary or entry.name).strip() or entry.name
    card_title = resolve_platform_card_title(entry, args, result=result)
    result.setdefault("action", entry.name)
    result.setdefault("domain", entry.domain)
    result.setdefault("action_summary", action_summary)
    existing = result.get("title")
    if isinstance(existing, str) and existing.strip():
        pass
    elif card_title:
        result["title"] = card_title
    ui = result.get("ui")
    if isinstance(ui, dict) and ui:
        if not str(ui.get("title") or "").strip() and (card_title or result.get("title")):
            ui["title"] = str(result.get("title") or card_title or "").strip()
        ui.setdefault("action", entry.name)
        ui.setdefault("domain", entry.domain)
    return result


def _preview(action: PlatformAction, args: dict[str, Any]) -> dict[str, Any]:
    out = {
        "ok": True,
        "pending_confirm": True,
        "action": action.name,
        "domain": action.domain,
        "risk": action.risk,
        "summary": action.summary,
        "args": args,
        "hint": (
            f"这是{action.risk}操作，尚未执行。向用户复述将要做的事；"
            f"用户确认后再次调用 platform(action={action.name!r}, args_json=..., confirm=true)。"
        ),
    }
    return _attach_platform_card_labels(out, action, args)


def _A(
    name: str,
    domain: str,
    summary: str,
    risk: str,
    params: str,
    handler: Handler,
    *examples: str,
) -> PlatformAction:
    return PlatformAction(
        name=name,
        domain=domain,
        summary=summary,
        risk=risk,
        params=params,
        examples=tuple(examples),
        handler=handler,
    )


def _build_registry() -> dict[str, PlatformAction]:
    items: list[PlatformAction] = [
        # knowledge
        _A(
            "knowledge.list",
            "knowledge",
            "列出平台自有知识库；默认省略与 storageDir 相同的 resolvedStorageDir",
            "read",
            "full?（默认 false，去重版）",
            H.knowledge_list,
            "有哪些知识库",
        ),
        _A("knowledge.search", "knowledge", "检索自有知识库（默认 hybrid 多库扇出）", "read", "query, vaultId?/kbId?, top_k?, mode?, category?", H.knowledge_search, "怎么配置 MCP"),
        _A("knowledge.create", "knowledge", "新建平台自有知识库", "write", "name, description?, embeddingModelRef?", H.knowledge_create, "建个英语单词库"),
        _A("knowledge.ingest", "knowledge", "写入一篇笔记", "write", "title, content, vaultId?/kbId?, inboxPath?", H.knowledge_ingest, "把大纲写进库"),
        _A("knowledge.notes", "knowledge", "列出库内笔记", "read", "vaultId?/kbId?, prefix?, limit?", H.knowledge_notes, "英语库里有哪些笔记"),
        _A("knowledge.note_get", "knowledge", "读取一篇笔记", "read", "path, vaultId?/kbId?", H.knowledge_note_get, "打开某篇笔记"),
        _A("knowledge.note_delete", "knowledge", "删除一篇笔记", "destructive", "path, vaultId?/kbId?", H.knowledge_note_delete, "删掉这篇笔记"),
        _A(
            "knowledge.delete",
            "knowledge",
            "删除平台自有知识库（软删；内置库不可删）",
            "destructive",
            "kbId",
            H.knowledge_delete,
            "删掉验证用临时知识库",
        ),
        _A("knowledge.requeue", "knowledge", "重排队卡住的索引任务", "write", "kbId?, limit?", H.knowledge_requeue, "processing 一直不完成"),
        _A(
            "knowledge.reindex",
            "knowledge",
            "整库重索引（可改向量模型；force 默认 false，true=强制全量重建）",
            "write",
            "kbId, embeddingModelRef?, force?",
            H.knowledge_reindex,
            "改成 local 再重建向量",
            "force=true 全量重建",
        ),
        # workflow
        _A("workflow.list", "workflow", "列出应用/工作流", "read", "status?, search?, limit?", H.workflow_list, "有哪些工作流"),
        _A("workflow.schema", "workflow", "查看创建工作流所需的步骤/参数模板", "read", "无", H.workflow_schema, "创建工作流要传什么参数"),
        _A("workflow.get", "workflow", "查看工作流详情", "read", "appId", H.workflow_get, "App_xxx 是干什么的"),
        _A("workflow.create", "workflow", "新建工作流草稿", "write", "name, description?, goal?, steps?, plan?, parameters?, canvas?", H.workflow_create, "建一个叫日报汇总的工作流"),
        _A("workflow.generate", "workflow", "从目标+步骤生成工作流", "write", "name, goal, steps?, description?, auto_extract?", H.workflow_generate, "根据计划生成可复用流程"),
        _A("workflow.update", "workflow", "修改工作流定义", "write", "appId, name?, description?, goal?, steps?, plan?, parameters?, canvas?, status?", H.workflow_update, "改一下步骤"),
        _A("workflow.duplicate", "workflow", "复制工作流", "write", "appId, name?", H.workflow_duplicate, "复制一份流程"),
        _A("workflow.publish", "workflow", "发布工作流", "write", "appId", H.workflow_publish, "发布这个应用"),
        _A("workflow.unpublish", "workflow", "退回草稿", "write", "appId", H.workflow_unpublish, "先下线别删"),
        _A("workflow.delete", "workflow", "删除工作流", "destructive", "appId", H.workflow_delete, "删掉这个应用"),
        _A("workflow.revisions", "workflow", "查看历史版本", "read", "appId, limit?", H.workflow_revisions, "这个应用改过几版"),
        _A("workflow.restore_revision", "workflow", "从历史版本恢复", "write", "appId, version, as_draft?", H.workflow_restore_revision, "恢复到上一版"),
        _A("workflow.run", "workflow", "启动一次运行", "write", "appId, parameters?, run_kind?", H.workflow_run, "跑一下拆解流程"),
        _A("workflow.stop", "workflow", "取消或暂停运行", "write", "runId, reason?, pause?", H.workflow_stop, "停掉刚才的运行"),
        _A("workflow.resume", "workflow", "恢复已暂停运行", "write", "runId", H.workflow_resume, "继续刚才暂停的运行"),
        _A(
            "workflow.recover",
            "workflow",
            "从断点/失败节点续跑（读库纠状态后重派）",
            "write",
            "runId|taskId, reason?",
            H.workflow_recover,
            "服务重启后从这个节点接着跑",
        ),
        _A("workflow.run_status", "workflow", "查看运行状态", "read", "runId", H.workflow_run_status, "那个运行到哪了"),
        _A("workflow.list_runs", "workflow", "查看应用运行历史", "read", "appId, limit?, page?", H.workflow_list_runs, "这个应用跑过几次"),
        # settings
        _A("settings.list_models", "settings", "列出模型与默认模型（默认省去逐条实例化开关，共同取值收在 sharedConfig）", "read", "include_config?（默认 false）", H.settings_list_models, "有哪些模型"),
        _A("settings.get_default_model", "settings", "查看默认模型", "read", "无", H.settings_get_default_model, "默认模型是啥"),
        _A("settings.set_default_model", "settings", "设置默认模型", "write", "model", H.settings_set_default_model, "默认改成 glm-5.2"),
        _A("settings.get_model", "settings", "查看单个模型配置", "read", "model", H.settings_get_model, "glm 怎么配的"),
        _A("settings.create_model", "settings", "新增模型配置", "write", "name/model/base_url/api_key 等", H.settings_create_model, "加一个新模型"),
        _A(
            "settings.update_model",
            "settings",
            "更新已有模型配置（改 Key/地址/参数；掩码 **** 的 api_key 会忽略）",
            "write",
            "model + 要改的字段（base_url?, api_key?, temperature?…）",
            H.settings_update_model,
            "把 glm 的 Key 换成新的",
            "改一下模型的 base_url",
        ),
        _A("settings.delete_model", "settings", "删除模型配置", "destructive", "model", H.settings_delete_model, "删掉不用的模型"),
        _A(
            "settings.invoke_model",
            "settings",
            "单次调用已配置模型做文本分析（对齐 evoflow models invoke）",
            "write",
            "message|prompt|messages, model?/model_name?, system?, temperature?",
            H.settings_invoke_model,
            "用默认模型一句话总结这段文案",
            "指定 model=glm-5.2 分析这段口播",
        ),
        _A(
            "openai.models",
            "openai",
            "列出已配置模型（OpenAI /v1/models 形态；对齐 evoflow openai models）",
            "read",
            "无",
            H.openai_models,
            "现在能调哪些 chat/vision 模型",
        ),
        _A(
            "openai.chat",
            "openai",
            "单次文本 chat completion（对齐 evoflow openai chat）",
            "write",
            "message|prompt|messages, model?, system?, temperature?",
            H.openai_chat,
            "用普通模型分析这段脚本结构",
            "指定 model 润色这段提示词",
        ),
        _A(
            "openai.vision",
            "openai",
            "视觉理解：对一张图提问/描述（对齐 evoflow openai vision）",
            "write",
            "image（路径/https/data:）, message, model?, system?, temperature?",
            H.openai_vision,
            "看这张关键帧里主体在干什么",
            "描述这张参考图的构图与光影",
        ),
        _A(
            "assets.get_profile",
            "assets",
            "查看用户画像（资产中心：profile/USER.md）；不传 principal_id 会标注读到的是默认档案",
            "read",
            "principal_id?（强烈建议传，否则读默认 entity）",
            H.assets_get_profile,
            "我的用户画像",
        ),
        _A(
            "assets.update_profile",
            "assets",
            "更新用户画像某一维度（资产中心）",
            "write",
            "content, mode?=append|replace（写入 profile/USER.md；path 可省略）",
            H.assets_update_profile,
            "记住我喜欢简洁回复",
            "把称呼改成老张",
        ),
        _A("assets.init", "assets", "初始化 Asset Hub 目录树与内置 vault", "write", "无", H.assets_init, "初始化资产中心目录"),
        _A(
            "assets.migrate",
            "assets",
            "把遗留 SQLite 记忆/经验迁移到资产文件",
            "write",
            "only?=all|experience|memory|slim|agent-memory, dry_run?",
            H.assets_migrate,
            "迁移旧记忆到资产中心",
            "先 dry_run 看会迁什么",
        ),
        _A(
            "assets.export",
            "assets",
            "导出实体资产为 .evoflow-pack",
            "write",
            "entity_type?=user|agent|employee, entity_id?, output?",
            H.assets_export,
            "导出我的用户资产包",
        ),
        _A(
            "assets.import",
            "assets",
            "导入 .evoflow-pack 到指定实体",
            "write",
            "pack, entity_type, entity_id, conflict?=skip|rename|overwrite",
            H.assets_import,
            "把这个资产包导入到 agent xxx",
        ),
        _A(
            "settings.get_web_search",
            "settings",
            "查看联网搜索配置与助手引导（密钥已脱敏；含 Agent Plan 状态）",
            "read",
            "无",
            H.settings_get_web_search,
            "联网搜索怎么配的",
            "豆包搜索配好了吗",
            "帮我看看 Agent Plan 联网搜索还缺什么",
            "设置里联网搜索太复杂，你帮我看下",
        ),
        _A(
            "settings.patch_web_search",
            "settings",
            "更新联网搜索密钥/首选渠道（对话代配，勿让用户自己翻复杂设置页）",
            "write",
            "preferredBackend?, doubaoApiKey?, tavilyApiKey?, …（或 settings 对象）",
            H.settings_patch_web_search,
            "把首选改成 doubao 并写入豆包 Key",
            "配置 Tavily 联网搜索",
            "我有 Agent Plan，帮我接通豆包联网搜索",
            "套餐 Key 已经配了，联网搜索通了吗",
        ),
        _A(
            "settings.test_web_search",
            "settings",
            "测通联网搜索渠道并可采纳推荐首选",
            "write",
            "query?, engines?, max_results?, adopt_recommended?",
            H.settings_test_web_search,
            "测一下豆包搜索通不通",
            "测通后把推荐引擎设为首选",
        ),
        # appearance（EvoPanel 主题 / 背景 / 液态玻璃；读设置走 HTTP，platform 仅 patch）
        _A(
            "appearance.patch",
            "appearance",
            "更新界面外观（主题/色卡/背景/液态玻璃）",
            "write",
            "theme?, accentPalette?, accentCustom?, backgroundImage?, backgroundOpacity?, liquidGlassEnabled?, liquidGlassPreset?, liquidGlassBlur?, liquidGlassFlowSpeed?, liquidGlassReadabilityDim?, clearBackground?",
            H.appearance_patch,
            "改成深色+极光液态玻璃",
            "把背景换成本地视频路径",
        ),
        # ui（右侧面板；原独立 panel_set 工具已并入）
        # 【self-evolution-bot · 2026-11-20 · 第87轮 · 模型:deepseek-v4.1-flash-1017】
        # 新增 ui.kinds（模型调 ui.show 前先查契约，不再靠猜 kind/字段）；
        # ui.show 描述从「打开右侧面板」降级为「申请展示，不抢视线」，示例改为 data.agentCode。
        _A(
            "ui.kinds",
            "ui",
            "查询右栏支持哪些面板类型、每种必需字段与触发语义（调 ui.show 前先查）",
            "read",
            "无",
            H.ui_kinds,
            "右栏能开哪些面板",
            "ui.show 支持什么 kind",
        ),
        # 【self-evolution-bot · 2026-11-20 · 第100轮 · 模型:deepseek-v4.1-flash-1017】
        # 新增 ui.current：让模型在开面板前知道**用户此刻右栏停在哪一页**。
        # 为什么（用户明确指出）：此前后端对右栏状态一无所知（grep activeKey backend 命中 0），
        # 模型 ui.show 只能盲开——要么抢走用户正看的东西，要么把同一页开成第二个签。
        # 判据：known=false（前端从没上报）时不得假设「右栏为空」，要点明这一不确定性。
        _A(
            "ui.current",
            "ui",
            "读取用户当前右栏停在哪一页（activeKey/标签清单/是否收起）；开面板前先查，避免抢视线或重复开签",
            "read",
            "无",
            H.ui_current,
            "我右栏现在开着什么",
            "用户当前在看哪个标签页",
        ),
        # 【self-evolution-bot · 2026-11-20 · 第100轮 · 模型:deepseek-v4.1-flash-1017】
        # 新增 ui.activate：切到**用户已开的某个标签页**。
        # 为什么（用户明确指出）：「你要知道当前是哪一个，然后怎么去切换到哪一个要处理好。」
        #   只有 show/update/hide 时，模型想让人看回某页只能重新 show ——
        #   那会把同一份东西开成第二个签，正好破坏「用户右栏还拉开着东西」的现场。
        #   activate 只改 activeKey：不新建、不关闭、不改内容，tabCount 前后相等。
        _A(
            "ui.activate",
            "ui",
            "把右栏切到用户已存在的某个标签页（只改当前查看的签；不新建/不关闭/不改内容，用户拉开的其它标签原样保留）",
            "read",
            "key（先 ui.current 取 tabs[].key）",
            H.ui_activate,
            "切回刚才那个员工执行过程标签",
            "让用户看回他开着的文件页",
        ),
        # 【self-evolution-bot · 2026-12-05 · 第142轮 · 模型:Xing4.1-Preview】
        # 改了什么：ui.show 的描述由「会写入标签但不抢用户视线，用户点了才展开」
        #   改为明确写 expand 参数及其触发条件；参数串补 expand?。
        # 为什么（现网日志取证）：13:21:43 agent 开文件面板 emit 的 surface 里没有
        #   expand 字段 → 前端 collapsed=True，用户屏幕空白；同一文件我带
        #   expand=true 重发，0.5s 内 collapsed=False。机制没坏，是这句旧文案
        #   在教模型「永不撑开」，模型照做就白开。文案即上下文注入，判据同第122轮。
        _A(
            "ui.show",
            "ui",
            "申请在右侧展示面板（进度/网页/内嵌页等；不传 expand 只写标签不撑开；"
            "用户明确要求当场看、或用户右栏当前没有任何面板时传 expand=true 才会撑开）",
            "read",
            "kind, data?, title?, layout?, expand?",
            H.ui_show,
            "打开任务工作流图 kind=collab-workflow data.mainTaskId",
            "打开员工执行过程 kind=employeeProcess data.agentCode",
            "打开节点进度 kind=collabSubtaskTranscript",
            "给用户看网页 kind=web-embed data.url",
        ),
        _A(
            "ui.hide",
            "ui",
            "关闭右侧面板（整栏收起）",
            "read",
            "无",
            H.ui_hide,
            "把右侧面板收起来",
        ),
        # 【self-evolution-bot · 2026-11-20 · 第101轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：新增 ui.close（关单个标签）与 ui.move（调换标签位置）。
        # 为什么（用户当场要求，原话）：「你可以切换到哪个进行一个显示，或者是给它关掉，
        #   或者是打开，或者给它调换位置。就这种像人一样的操作。」
        #   此前 ui 域只有 show/update/hide/activate：hide 是整栏收起，
        #   用户「只想关掉那一个」做不到；「调换位置」更是完全没入口，
        #   而前端 store 里 closeTab / reorderTab 早就写好了，只是没暴露给模型。
        # 判据：close 后 tabCount 减 1 且其它签 key 不变；move 后 tabCount 不变、两签顺序互换。
        _A(
            "ui.close",
            "ui",
            "关闭右栏里指定的那一个标签（其它标签与整栏展开状态不受影响；要整栏收起用 ui.hide）",
            "read",
            "key（先 ui.current 取 tabs[].key）",
            H.ui_close,
            "把那个任务页标签关掉",
            "关掉截图标签，其它留着",
        ),
        _A(
            "ui.move",
            "ui",
            "调整右栏标签的先后顺序（把 key 这个签移到 target 那个签的位置；不新建/不关闭/不改内容）",
            "read",
            "key, target（两者都从 ui.current → tabs[].key 取）",
            H.ui_move,
            "把员工过程标签挪到最前面",
            "把任务页调到网页前面",
        ),
        # media（生图 / 生视频；默认火山 Agent Plan / jimeng）
        _A(
            "media.catalog",
            "media",
            "查看生图/生视频能力目录（厂商、档位、同步/异步接口与传参）",
            "read",
            "tier_id?",
            H.media_catalog,
            "现在能生图生视频吗",
            "Agent Plan 支持哪些 Seedream/Seedance",
        ),
        _A(
            "media.status",
            "media",
            "检查生图/生视频是否已配置可用",
            "read",
            "无",
            H.media_status,
            "火山生图 Key 配好了吗",
        ),
        _A(
            "media.generate_image",
            "media",
            "生成图片（提交+轮询+落盘，一次返回路径）",
            "write",
            "prompt, model?, mode?, aspect_ratio?, reference_image_urls?, provider?, max_wait_seconds?",
            H.media_generate_image,
            "画一张暗色科技风产品海报 16:9",
            "用 doubao-seedream-5-0-pro 出首帧",
            "用上一张参考图做 image2image",
        ),
        _A(
            "media.generate_video",
            "media",
            "提交生视频任务（异步；再用 media.task_wait）",
            "write",
            "prompt, model?, mode?, first_frame_url?, last_frame_url?, duration?, resolution?, aspect_ratio?, generate_audio?, watermark?, seed?, provider?",
            H.media_generate_video,
            "用刚生成的图做 5 秒 image2video 并带口播",
            "指定 model=doubao-seedance-2.0 resolution=720p",
        ),
        _A(
            "media.task_wait",
            "media",
            "等待生视频/生图异步任务完成并落盘",
            "read",
            "task_id, provider?, media_kind?, max_wait_seconds?",
            H.media_task_wait,
            "等刚才的视频任务出片",
        ),
        _A(
            "ui.update",
            "ui",
            "更新已打开的右侧面板内容",
            "read",
            "kind, data?, title?, layout?",
            H.ui_update,
            "刷新节点进度面板数据",
        ),
        # 主窗口 CDP（非侧栏 embed browser）：经 /main-cdp/* 控制产品 chrome
        _A(
            "ui.panel",
            "ui",
            "控制主窗口（非侧栏浏览器）：snapshot/page_dump/click/fill/type/scroll/state/action/ax/screenshot/cdp/ws；排查看页面正文用 page_dump（或 snapshot mode=debug）；产品动作走 op=action + name",
            "read",
            "op, ref?, text?, direction?, amount?, clear?, name?, params?, method?, mode?, max_elements?, max_turns?, include_hidden?, voiceMode?, showRightStage?, navigateToChat?",
            H.ui_panel,
            "先 snapshot 再按 eN ref 点击主界面按钮",
            "op=action name=openXiaomi 打开小V（文字侧栏）",
            # 【self-evolution-bot · 2026-11-22 · 第122轮 · 模型:deepseek-v4.1-flash】
            # 改了什么：补 voiceMode 示例，并把三个开关写进 params 清单。
            # 为什么：只写「打开小V」会被据实理解成文字侧栏——模型想让小V 进语音态
            #   时没有任何可读的依据；同时这三个键此前在 op=action 里会被静默丢弃，
            #   两个缺陷叠在一起，表现为「同一个入口驱动不出语音态，回执还 ok」。
            "op=action name=openXiaomi voiceMode=true showRightStage=false 进语音全屏",
            "op=action name=sendMessage text=你好",
            "op=state 看当前路由/会话/右栏",
        ),
        # agents
        _A(
            "agents.list",
            "agents",
            "列出智能体角色（默认不含各自 system_prompt 全文，只给字数；要正文传 include_prompt=true 或用 agents.get）",
            "read",
            "tag?, agent_name?, limit?, offset?, include_soul?, include_prompt?",
            H.agents_list,
            "有哪些智能体",
        ),
        _A("agents.get", "agents", "查看智能体详情", "read", "name/agent_code", H.agents_get, "main 配了啥"),
        _A(
            "agents.bindings",
            "agents",
            "可绑定能力包 packs + 工具/技能/MCP/知识库（创建前先查；优先选 pack）",
            "read",
            "include_disabled_skills?",
            H.agents_bindings,
            "建角色前有哪些能力包和工具可绑",
        ),
        _A(
            "agents.create",
            "agents",
            "创建智能体员工（默认发布到花名册可对话；as_employee=false 仅能力体；优先 capability_pack；省略 tools→空；tools:null 须 confirm_inherit_all）",
            "write",
            "agent_code, as_employee?, capability_pack?, tools_extra?, tools?, confirm_inherit_all?, confirm_wide_tools?, skills?, mcp_servers?, knowledge_vault_ids?, model?…",
            H.agents_create,
            "建个文案助手用 capability_pack=writer（创建后即可对话，无需再 hire）",
        ),
        _A(
            "agents.update",
            "agents",
            "更新智能体配置",
            "write",
            "name + 要改的字段（含 tts_speaker / tts_speech_rate 声线）",
            H.agents_update,
            "给文案助手换模型；或改 tts_speaker / tts_speech_rate",
        ),
        _A(
            "agents.delete",
            "agents",
            "删除智能体",
            "destructive",
            "name, confirm_cascade?, keep_employee?",
            H.agents_delete,
            "删掉测试智能体",
        ),
        # employees
        _A(
            "employees.list",
            "employees",
            "列出智能体员工岗位（同一批数据只在 roles 返回一次）",
            "read",
            "status?, legacy_keys?（默认 false，不再重复回 employees/items 别名）",
            H.employees_list,
            "现在有哪些员工",
        ),
        _A(
            "employees.departments",
            "employees",
            "列出部门目录（名称、人数、负责人、成员 agent_code）",
            "read",
            "无",
            H.employees_departments,
            "现在有哪些部门",
            "部门列表",
            "组织架构有几个部门",
        ),
        # 【self-evolution-bot · 2026-11-27 · 第135轮 · 模型:deepseek-v4-1-flash-261017】
        # 加这个动作的原因：改部门负责人此前只有「前端组织架构下拉框 + 裸 HTTP PUT」两条路，
        # 工具层没有写动作，我只能绕去 curl。把现成的 DepartmentRepository.set_head 接上来。
        _A(
            "employees.set_department_head",
            "employees",
            "设部门负责人（必须是本部门成员）；只换负责人，默认不动成员汇报链",
            "write",
            "dept_id/name（二选一）, head_agent_code（空=清空）, align_unmanaged?（默认 false）",
            H.employees_set_department_head,
            "把自我进化BOT设为EvoFlow研发部负责人",
            "清空研发部负责人",
        ),
        # 【self-evolution-bot · 2026-11-27】部门 CRUD / 成员名册此前只有 Panel HTTP，CLI/platform 缺写口。
        _A(
            "employees.create_department",
            "employees",
            "新建部门目录条目（不自动加人；加人用 set_department_members）",
            "write",
            "name, avatar?, sort_order?",
            H.employees_create_department,
            "新建一个叫内容运营的部门",
            "创建部门研发二组",
        ),
        _A(
            "employees.rename_department",
            "employees",
            "重命名部门（同步成员 role.department 标签）",
            "write",
            "dept_id/name（定位）, new_name（或与 dept_id 同传 name）",
            H.employees_rename_department,
            "把研发部改名为产品研发部",
        ),
        _A(
            "employees.delete_department",
            "employees",
            "删除部门目录；默认清空成员 department 标签（keep_members=true 则保留标签）",
            "destructive",
            "dept_id/name, keep_members?",
            H.employees_delete_department,
            "删除内容运营这个空部门",
        ),
        _A(
            "employees.set_department_members",
            "employees",
            "覆盖设置部门成员名册（不在列表里的原成员移出本部门；负责人不在名册则清空）",
            "write",
            "dept_id/name, members（agent_code 列表或逗号串）",
            H.employees_set_department_members,
            "把甲乙丙三人设为研发部成员",
            "清空某部门成员",
        ),
        _A(
            "employees.org_status",
            "employees",
            "名册汇总：人数、忙闲、待审批（不含小V自身）；附带部门目录摘要",
            "read",
            "无",
            H.employees_org_status,
            "现在有多少员工、谁空闲",
        ),
        _A(
            "employees.board_overview",
            "employees",
            "跨岗未结看板 + stuck_candidates（催办前先看）",
            "read",
            "limit_per_role?",
            H.employees_board_overview,
            "各岗未结任务卡在哪",
        ),
        _A(
            "employees.brief",
            "employees",
            "单岗近况简报：忙闲、未结任务、轨迹摘要",
            "read",
            "agent_code/role_name, include_trail?, task_limit?",
            H.employees_brief,
            "拆解岗最近在干嘛",
            "文案助手进度怎么样",
        ),
        _A("employees.get", "employees", "查看员工详情", "read", "agent_code, recent_limit?", H.employees_get, "拆解岗近况"),
        _A(
            "employees.hire",
            "employees",
            "雇佣智能体为值班员工（下属务必带 reports_to=上级agent_code；顶级可空）",
            "write",
            "agent_code, role_name?, reports_to?, workspace_path?, department?, heartbeat_rrule?…",
            H.employees_hire,
            "把文案助手雇成员工 reports_to=tech-lead",
        ),
        _A(
            "employees.create",
            "employees",
            "一次创建员工（下属必带 reports_to；职责只写正常流转+handlers，禁止写「等用户审核」——审核由系统在 handlers 交工时卡住）",
            "write",
            "role_name, reports_to?, workspace_path?, department?, responsibilities?, system_prompt?, capability_pack?, tools_extra?, tools?, confirm_inherit_all?, agent_code?, skills?, mcp_servers?, knowledge_vault_ids?…",
            H.employees_create,
            "加前端开发 reports_to=dev-tech-director workspace_path=…",
        ),
        _A(
            "employees.update",
            "employees",
            "更新员工岗位配置（可补 reports_to / workspace_path）",
            "write",
            "agent_code + reports_to? + workspace_path? + 其它字段",
            H.employees_update,
            "给前端挂上级 reports_to=dev-tech-director",
        ),
        _A("employees.pause", "employees", "暂停员工值班", "write", "agent_code", H.employees_pause, "让拆解岗先休息"),
        _A("employees.resume", "employees", "恢复员工值班", "write", "agent_code", H.employees_resume, "恢复拆解岗"),
        _A("employees.stop", "employees", "停止员工当前轮次（含对话轮）", "write", "agent_code", H.employees_stop, "停掉他手头这轮"),
        _A(
            "employees.chat_send",
            "employees",
            "默认跟员工说话、追问、多轮续聊（同线程可多次调用）；不要为此建 Task。"
            "发一条消息并拉开右栏对话页。"
            "默认 deliver=auto：面板在就由面板自己 chatSend（live SSE 逐字流），"
            "面板不在才回落后台 wake",
            "write",
            "agent_code/role_name, message, session_key?, task_id?, source?, "
            "deliver?=auto|panel|wake",
            H.employees_chat_send,
            "跟拆解岗说：先列三步计划",
            "继续问文案助手刚才那个标题再短一点",
            "跟小李聊一下方案里第二段怎么改",
        ),
        _A(
            "employees.messages",
            "employees",
            "查看员工对话近几条消息 / 最后一条助手回复（不跟流，读结果用）",
            "read",
            "agent_code/role_name, session_key?, task_id?, limit?",
            H.employees_messages,
            "拆解岗最后回了什么",
            "看看他对话里近几条消息",
        ),
        _A(
            "employees.delete",
            "employees",
            "删除员工岗位（可选一并删除智能体）",
            "destructive",
            "agent_code, delete_agent?",
            H.employees_delete,
            "删掉验证用员工岗位",
        ),
        _A(
            "employees.worklog",
            "employees",
            "查看员工某日/近N日工作日志（rounds=值班轮次；tasks=台账任务；勿因 round_count=0 判空，请看 task_count/tasks/hint；传 round_id 定位单轮）",
            "read",
            "agent_code/role_name, day?, days?, limit?, round_id?",
            H.employees_worklog,
            "拆解岗今天干了啥",
        ),
        _A(
            "employees.trail",
            "employees",
            "查看员工某一轮值班的工具调用轨迹（steps[] / tool_counts）",
            "read",
            "agent_code/role_name, round_id?, max_steps?",
            H.employees_trail,
            "这轮他到底调了哪些工具",
        ),
        _A(
            "employees.dispatch",
            "employees",
            "把**可验收的新工单目标**派给指定员工（后台值班轮；小V/前台 source=xiaomi）。"
            "闲聊/追问/改一句措辞请用 employees.chat_send，不要 dispatch",
            "write",
            "agent_code/role_name, goal, description?, source?, from_agent?, task_id?, priority?",
            H.employees_dispatch,
            "派给拆解岗：把这份需求拆成子任务并回写验收清单",
            "派给前端：本周把登录页 P0 缺陷清零并回写验收说明",
        ),
        _A(
            "employees.wake",
            "employees",
            "催办/续跑**已有** Task（优先带 task_id）。"
            "跟员工说话请用 employees.chat_send，不要用 wake 冒充对话",
            "write",
            "target/agent_code/role_name, goal?, task_id?, from_agent?, priority?, resume_round?, fresh_round?",
            H.employees_wake,
            "叫醒拆解岗继续推进 task_id=…（卡在 40%）",
            "催一下前端那张未结登录页缺陷单",
        ),
        _A(
            "employees.migrate",
            "employees",
            "把可执行旧事项(initiatives)迁移为 Task（可 dry_run）",
            "write",
            "agent_code?, dry_run?",
            H.employees_migrate,
            "把旧事项迁成任务台账",
        ),
        _A(
            "employees.bind_channel_begin",
            "employees",
            "为指定员工发起飞书/企微扫码，绑定本岗 AI 员工",
            "write",
            "agent_code, channel?=feishu|wecom",
            H.employees_bind_channel_begin,
            "给拆解岗出飞书二维码绑定",
        ),
        _A(
            "employees.bind_channel_poll",
            "employees",
            "轮询员工渠道扫码状态（对话卡通常会自动轮询；仅兜底）",
            "read",
            "session_id, channel?, agent_code?",
            H.employees_bind_channel_poll,
            "飞书扫码好了没",
        ),
        _A(
            "employees.bind_channel_apply",
            "employees",
            "把扫码凭证绑到本岗 AI 员工（勿用 channels.registration_apply）",
            "write",
            "agent_code, session_id, channel?=feishu|wecom",
            H.employees_bind_channel_apply,
            "扫码完成，绑到拆解岗",
        ),
        # tasks（行政台账；值班推进优先专用工具 tasks）
        _A(
            "tasks.list",
            "tasks",
            "列出协作 Task 台账（行政视角；默认不含子任务，limit 默认 50、上限 200；"
            "description/summary 默认裁成 200 字预览）",
            "read",
            "status?, assignee?, role?, source?, main_task_id?, limit?, offset?, "
            "include_subtasks?, full_text?（默认 false，只给预览）",
            H.tasks_list,
            "未结任务有哪些",
            "最近 5 条主任务",
        ),
        _A("tasks.get", "tasks", "查看 Task 详情", "read", "task_id, subtask_id?", H.tasks_get, "这个任务怎么样了"),
        _A(
            "tasks.execution_trail",
            "tasks",
            "查看任务/子任务内部工具调用轨迹（steps[]，非状态清单）",
            "read",
            "task_id, subtask_id?, max_steps?",
            H.tasks_execution_trail,
            "这个任务里面具体调了哪些工具",
        ),
        _A(
            "tasks.create",
            "tasks",
            "行政侧创建 Task（值班开单/progress/handlers 结案优先用专用工具 tasks）",
            "write",
            "name, description?, assignee?, role?/assigned_role?, main_task_id?, status?, source?, source_ref?, raised_by?, risk_level?, action_type?, round_id?, parent_task_id?, allow_duplicate?, probe?",
            H.tasks_create,
            "建个待办给前端岗",
        ),
        _A(
            "tasks.set_state",
            "tasks",
            "行政侧变更 Task 状态（合法流转：pending→executing→completed 等；非法时错误含 next_states）",
            "write",
            "task_id, state=pending|planned|executing|waiting_user|awaiting_close|completed|failed|cancelled|…, summary?, outputs?, handlers?, handlers_empty_reason?, subtask_id?",
            H.tasks_set_state,
            "把这单标完成",
            "先改成 executing 再 completed",
        ),
        _A("tasks.delete", "tasks", "删除 Task", "destructive", "task_id", H.tasks_delete, "删掉测试任务"),
        _A(
            "tasks.progress",
            "tasks",
            "更新 Task 进度（0-100；可顺带改 status）",
            "write",
            "task_id, progress, status?, subtask_id?",
            H.tasks_progress,
            "把这单进度改成 60",
        ),
        _A(
            "tasks.cleanup_noise",
            "tasks",
            "清理噪音任务（默认 dry_run；apply=true 才真正删）",
            "write",
            "apply?/dry_run?, stuck_days?, limit?",
            H.tasks_cleanup_noise,
            "先预览噪音任务",
            "清理卡住的噪音任务",
        ),
        _A(
            "tasks.reclaim_zombies",
            "tasks",
            "回收僵尸任务（默认 dry_run；apply=true 才执行）",
            "write",
            "apply?/dry_run?, stuck_days?, awaiting_close_days?, limit?",
            H.tasks_reclaim_zombies,
            "回收僵尸任务先预览",
        ),
        # items（用户个人事项，≠ 可执行 Task；≠ 对话内 todo）
        _A(
            "items.list",
            "items",
            "列出用户事项/备忘（持久化；≠ 对话 todo、≠ Task）；notes 默认裁成预览",
            "read",
            "status?, priority?, tag?, q?, include_done?, page?, page_size?/limit?, "
            "full_text?（默认 false，notes 只给预览）",
            H.items_list,
            "我有哪些待办事项",
            "只要高优先级未完成",
        ),
        _A("items.get", "items", "查看事项详情", "read", "item_id", H.items_get, "这条事项详情"),
        _A(
            "items.create",
            "items",
            "登记用户事项；带 assignee/assignee_intent 时创建即派发开工（勿再单独 dispatch）",
            "write",
            "title, notes?, conclusion?, status?, priority?, due_at?, tags?, assignee_intent?",
            H.items_create,
            "帮我记一下周五交报告",
        ),
        _A("items.update", "items", "更新用户事项", "write", "item_id + 字段", H.items_update, "把这条标成进行中"),
        _A("items.delete", "items", "删除用户事项", "destructive", "item_id", H.items_delete, "删掉这条备忘"),
        _A(
            "items.dispatch",
            "items",
            "从事项派发给员工并派生可执行 Task",
            "write",
            "item_id, agent_code, force?, interrupt?（一律立刻叫醒；创建时已带 assignee 则不必再调）",
            H.items_dispatch,
            "让拆解岗处理这条事项",
        ),
        # skills
        _A(
            "skills.list",
            "skills",
            "列出技能（大列表用 limit/offset 分页；先按 enabled_only 过滤再截断）",
            "read",
            "enabled_only?, limit?, offset?",
            H.skills_list,
            "装了哪些技能",
        ),
        _A("skills.get", "skills", "查看技能详情", "read", "name", H.skills_get, "evoflow-admin 技能说啥"),
        _A("skills.enable", "skills", "启用/停用技能", "write", "name, enabled", H.skills_enable, "关掉某技能"),
        _A("skills.install", "skills", "安装技能（path 或市场 slug；本地 path 可 link=true 挂载）", "write", "path 或 slug, owner?, link?", H.skills_install, "装这个技能包"),
        _A(
            "skills.import_orphans",
            "skills",
            "把非生效技能根里「生效根没有」的 custom 技能复制进当前生效根（不删除源）",
            "write",
            "无（confirm=true 执行；默认 dry-run）",
            H.skills_import_orphans,
            "把装错目录的技能导入生效根",
            "非生效根有技能但不加载",
        ),
        _A("skills.delete", "skills", "删除自定义技能", "destructive", "name", H.skills_delete, "删掉自定义技能"),
        # extensions（Agent应用 / UI 扩展）
        _A(
            "extensions.list",
            "extensions",
            "列出已安装的 Agent应用（侧栏扩展）；默认摘要",
            "read",
            "include_manifest?（默认 false，只给摘要）",
            H.extensions_list,
            "装了哪些 Agent应用",
            "侧栏有哪些扩展网页",
        ),
        _A(
            "extensions.get",
            "extensions",
            "查看单个 Agent应用详情",
            "read",
            "id",
            H.extensions_get,
            "这个 Agent应用配了啥",
        ),
        _A(
            "extensions.install",
            "extensions",
            "安装 Agent应用：远程入口(id+url) / 域名二级菜单(base_url+menus|text) / 本地目录(path) / 直接登记(manifest)",
            "write",
            "path? 或 id+url/entry? 或 base_url+(menus|text)? 或 manifest(+install_path?), link?, name?, id_prefix?, suite?",
            H.extensions_install,
            "把这个网址挂成 Agent应用",
            "安装本地目录里的 Agent应用",
            "按门户域名批量挂二级菜单",
        ),
        _A(
            "extensions.enable",
            "extensions",
            "启用/禁用 Agent应用",
            "write",
            "id, enabled",
            H.extensions_enable,
            "先禁用这个 Agent应用",
        ),
        _A(
            "extensions.uninstall",
            "extensions",
            "卸载 Agent应用（folder-link 只摘登记不删源目录）",
            "destructive",
            "id",
            H.extensions_uninstall,
            "卸掉这个 Agent应用",
        ),
        # plugins（插件市场）
        _A(
            "plugins.overview",
            "plugins",
            "插件总览：市场 + 可装 + 已装；默认去掉重复字段",
            "read",
            "full?（默认 false，去重版）",
            H.plugins_overview,
            "插件市场里有啥",
            "现在装了哪些插件",
        ),
        _A(
            "plugins.list",
            "plugins",
            "列出已安装插件",
            "read",
            "无",
            H.plugins_list,
            "已装插件列表",
        ),
        _A(
            "plugins.describe",
            "plugins",
            "查看插件组件（commands/skills/MCP 等）",
            "read",
            "marketplace, name",
            H.plugins_describe,
            "这个插件带了哪些技能和命令",
        ),
        _A(
            "plugins.install",
            "plugins",
            "从市场安装插件",
            "write",
            "marketplace, pluginName/name, scope?",
            H.plugins_install,
            "装 hello-command 官方插件",
        ),
        _A(
            "plugins.enable",
            "plugins",
            "启用/禁用已装插件",
            "write",
            "pluginId, enabled",
            H.plugins_enable,
            "关掉某个插件",
        ),
        _A(
            "plugins.update",
            "plugins",
            "更新已装插件到市场最新",
            "write",
            "pluginId",
            H.plugins_update,
            "更新这个插件",
        ),
        _A(
            "plugins.restore",
            "plugins",
            "恢复内置插件（卸过可再装回）",
            "write",
            "pluginId",
            H.plugins_restore,
            "把内置插件装回来",
        ),
        _A(
            "plugins.uninstall",
            "plugins",
            "卸载插件",
            "destructive",
            "pluginId, removeCache?",
            H.plugins_uninstall,
            "卸掉这个插件",
        ),
        _A(
            "plugins.marketplace_add",
            "plugins",
            "添加插件市场源",
            "write",
            "source",
            H.plugins_marketplace_add,
            "加一个本地/远程插件市场",
        ),
        _A(
            "plugins.marketplace_remove",
            "plugins",
            "移除插件市场源",
            "destructive",
            "marketplace/id",
            H.plugins_marketplace_remove,
            "去掉这个插件市场",
        ),
        _A(
            "plugins.marketplace_refresh",
            "plugins",
            "刷新插件市场目录（可指定 id；省略则刷新全部）",
            "write",
            "marketplace?",
            H.plugins_marketplace_refresh,
            "刷新官方插件市场",
        ),
        # mcp
        _A("mcp.get", "mcp", "查看 MCP 服务器配置（整表）", "read", "无", H.mcp_get, "现在挂了哪些 MCP"),
        _A("mcp.list", "mcp", "列出 MCP 服务器与运行状态", "read", "servers?/names?", H.mcp_list, "MCP 通不通、有哪些工具"),
        _A(
            "mcp.add",
            "mcp",
            "新增或更新单个 MCP 服务器",
            "write",
            "server/name, document|config|url|command+args…",
            H.mcp_add,
            "加一个 filesystem MCP",
            "挂上 github MCP",
        ),
        _A("mcp.remove", "mcp", "删除单个 MCP 服务器", "destructive", "server/name", H.mcp_remove, "删掉不用的 MCP"),
        _A("mcp.test", "mcp", "测通单个 MCP（连上并列工具）", "write", "server/name", H.mcp_test, "测一下这个 MCP 通不通"),
        _A("mcp.login", "mcp", "刷新 HTTP MCP 的 OAuth 登录", "write", "server/name", H.mcp_login, "给这个 MCP 重新登录"),
        _A("mcp.logout", "mcp", "清除 MCP OAuth 缓存（提示级）", "write", "server/name", H.mcp_logout, "退出这个 MCP 登录"),
        _A("mcp.set", "mcp", "整体替换 MCP 配置", "write", "mcp_servers 对象", H.mcp_set, "更新 MCP 配置"),
        # org（资源包）
        _A(
            "org.preflight",
            "org",
            "预检资源包（不安装）",
            "read",
            "source|path, workspace?, id_prefix?",
            H.org_preflight,
            "先检查这个资源包能不能装",
        ),
        _A(
            "org.install",
            "org",
            "安装资源包（本地目录/zip/市场路径）",
            "write",
            "source|path|url, workspace?, id_prefix?, conflict?",
            H.org_install,
            "装这个内容运营资源包",
        ),
        _A(
            "org.list",
            "org",
            "列出已装资源包实例；默认只给 manifest 键与体积",
            "read",
            "status?=active|uninstalled|all, include_manifest?（默认 false）",
            H.org_list,
            "装过哪些资源包",
        ),
        _A("org.get", "org", "查看资源包实例详情", "read", "org_instance_id", H.org_get, "这个资源包装了啥"),
        _A(
            "org.uninstall",
            "org",
            "卸载资源包实例",
            "destructive",
            "org_instance_id, keep_primitives?, delete_workspace?",
            H.org_uninstall,
            "卸掉这个资源包",
        ),
        _A(
            "org.export",
            "org",
            "导出本地员工/应用等为资源包",
            "write",
            "pack?, include?|employees+apps, output.dir|output_dir, zip?",
            H.org_export,
            "把拆解岗和日报工作流导出成资源包",
        ),
        _A("org.market_catalog", "org", "拉取资源市场目录", "read", "无", H.org_market_catalog, "资源市场有哪些包"),
        _A(
            "org.market_install",
            "org",
            "按市场相对路径安装资源包",
            "write",
            "path, workspace?, repo?",
            H.org_market_install,
            "从市场装 packs/content-ops",
        ),
        # channels（IM）
        _A("channels.list", "channels", "列出 IM 渠道状态", "read", "无", H.channels_list, "飞书渠道开了吗"),
        _A("channels.get", "channels", "查看单个渠道配置与运行状态", "read", "name", H.channels_get, "飞书怎么配的"),
        _A(
            "channels.set_config",
            "channels",
            "更新渠道配置（默认 merge）",
            "write",
            "name, config|字段…, merge?",
            H.channels_set_config,
            "写入飞书 app_id/app_secret",
        ),
        _A(
            "channels.enable",
            "channels",
            "启用/禁用渠道",
            "write",
            "name, enabled",
            H.channels_enable,
            "先关掉微信渠道",
        ),
        _A("channels.restart", "channels", "重启渠道", "write", "name", H.channels_restart, "重启飞书渠道"),
        _A(
            "channels.push_targets",
            "channels",
            "列出可推送的 IM 会话目标",
            "read",
            "limit?",
            H.channels_push_targets,
            "能往哪些群推结果",
        ),
        _A(
            "channels.send_message",
            "channels",
            "向当前会话通道推送文本/图片/文件：IM 进线走飞书/微信等；部门群 sticky 或传 dept_id 则投到部门群时间线（群=通道）",
            "write",
            "text?, paths?/files?/image_url?/file_path?, title?, dept_id?/target?=dept_group?, confirm=true",
            H.channels_send_message,
            "把这张图发到部门群",
            "把成品发回飞书",
        ),
        _A(
            "channels.registration_begin",
            "channels",
            "开始扫码注册（飞书/微信/企微/钉钉）",
            "write",
            "name?=feishu|weixin|wecom|dingtalk",
            H.channels_registration_begin,
            "帮我扫码接入飞书",
        ),
        _A(
            "channels.registration_poll",
            "channels",
            "轮询扫码注册状态",
            "read",
            "session_id, name?",
            H.channels_registration_poll,
            "扫码好了没",
        ),
        _A(
            "channels.registration_apply",
            "channels",
            "把扫码拿到的凭证写入并尝试启动渠道",
            "write",
            "session_id, name?, enabled?, agent_code?",
            H.channels_registration_apply,
            "扫码完成，写入飞书凭证",
        ),
        # automation
        _A("automation.list", "automation", "列出定时自动化（默认省去全部条目都相同的字段，共同值见 sharedDefaults）", "read", "full?（默认 false）", H.automation_list, "有哪些定时任务"),
        _A("automation.get", "automation", "查看自动化详情", "read", "id", H.automation_get, "这个自动化咋配的"),
        _A("automation.history", "automation", "自动化运行历史", "read", "id, limit?", H.automation_history, "最近跑过几次"),
        _A("automation.create", "automation", "创建定时自动化", "write", "name, prompt, cron/rrule/schedule?", H.automation_create, "每天九点巡检"),
        _A("automation.update", "automation", "更新自动化", "write", "id + 字段", H.automation_update, "改自动化提示词"),
        _A("automation.set_status", "automation", "启用/停用自动化", "write", "id, status(active|paused|…)", H.automation_set_status, "暂停这个定时"),
        _A("automation.delete", "automation", "删除自动化", "destructive", "id", H.automation_delete, "删掉测试定时"),
        # approvals
        _A(
            "approvals.list",
            "approvals",
            "列出审批（默认 pending；传 status=all 看全部）",
            "read",
            "status?, limit?",
            H.approvals_list,
            "有什么要我批",
        ),
        _A("approvals.approve", "approvals", "同意审批", "write", "id/task_id, comment?", H.approvals_approve, "这个批了"),
        _A("approvals.reject", "approvals", "驳回审批", "write", "id/task_id, reason", H.approvals_reject, "驳回并说明原因"),
        # sessions
        _A("sessions.search", "sessions", "按关键词搜历史会话", "read", "query, max_results?, max_age_days?, search_titles?", H.sessions_search, "上次聊英语单词是哪个会话"),
        _A(
            "sessions.status",
            "sessions",
            "查看当前（或指定）对话状态：运行态、消息数、上下文占用、是否已压缩",
            "read",
            "session_key?/thread_id?（默认当前对话）",
            H.sessions_status,
            "当前对话上下文用了多少",
            "这个会话还在跑吗",
            "上下文占用到百分之几了",
        ),
        _A(
            "sessions.compact",
            "sessions",
            "主动压缩当前（或指定）对话上下文（与 /compact 同引擎；需 confirm=true）",
            "write",
            "session_key?/thread_id?, summary?, confirm=true",
            H.sessions_compact,
            "帮我压缩一下上下文",
            "上下文太满了，压缩当前对话",
            "我自己写好了摘要，按这个压缩上下文",
        ),
        # diagnostics（系统已知日志源 + 异常扫描 + 可转发时间线）
        _A(
            "diagnostics.sources",
            "diagnostics",
            "列出系统已知日志源，并标出哪些近期有报错",
            "read",
            "hours?",
            H.diagnostics_sources,
            "有哪些日志？哪些出过错？",
            "系统日志目录在哪",
        ),
        _A(
            "diagnostics.scan",
            "diagnostics",
            "扫描近期 ERROR/异常行",
            "read",
            "hours?, sources?, max_events?",
            H.diagnostics_scan,
            "最近 gateway 有啥报错",
            "扫一下今天的异常日志",
        ),
        _A(
            "diagnostics.timeline",
            "diagnostics",
            "汇总可转发的异常时间线（markdown）",
            "read",
            "hours?, sources?, max_events?, format?",
            H.diagnostics_timeline,
            "导出异常时间线发给别人",
            "把最近报错汇总成时间线",
        ),
        _A(
            "diagnostics.run",
            "diagnostics",
            "综合系统诊断（日志/知识库/模型/员工/定时）；focus 可只跑对应模块：logs|knowledge|models|employees|automation 或中文别名",
            "read",
            "focus?=logs|knowledge|models|employees|automation|员工|对话|定时|知识库|模型",
            H.diagnostics_run,
            "帮我查一下系统有什么问题",
            "员工跑不起来帮我诊断一下",
            "定时任务没触发帮我看看",
        ),
        _A(
            "diagnostics.status",
            "diagnostics",
            "查看当前系统运行状态（系统端口、前后端端口、服务状态、数据目录、安装目录）",
            "read",
            "无",
            H.diagnostics_status,
            "系统现在运行状态怎么样",
            "前后端端口是多少",
            "数据目录和安装目录在哪",
            "当前服务跑在哪个端口",
        ),
        # verification（系统验证轮次：进度/结论/异常 + 接口入参出参耗时）
        _A(
            "verification.catalog",
            "verification",
            "查询全平台可验证接口清单（按域/风险/关键词）",
            "read",
            "domain?, risk?, query?, includeVerification?",
            H.verification_catalog,
            "有哪些平台接口要验",
            "只看 items 和 workflow 的接口",
        ),
        _A(
            "verification.start",
            "verification",
            "开启或复用一轮系统验证；可 seed 接口清单为待开始步骤",
            "write",
            "title?, scenario?, roundId?, seed?, domains?, apis?, risks?, resume?, config?",
            H.verification_start,
            "开一轮并初始化全部接口为待开始",
            "用已有 roundId 继续记步骤",
        ),
        _A(
            "verification.init",
            "verification",
            "把接口清单初始化进已有轮次（状态=待开始/pending）",
            "write",
            "roundId?, title?, scenario?, domains?, apis?, risks?, includeVerification?, onlyMissing?",
            H.verification_init,
            "新一轮：把全平台接口初始化成待开始",
            "只初始化 knowledge 和 employees",
        ),
        _A(
            "verification.get",
            "verification",
            "查看一轮验证详情与步骤",
            "read",
            "roundId, includeSteps?",
            H.verification_get,
            "这轮验证进度和结论",
        ),
        _A(
            "verification.step",
            "verification",
            "记录/回填一步验证（同 api 的待开始步骤会就地更新）",
            "write",
            "roundId, feature|api, status?, request?, response?, result?, detail?, exception?, durationMs?, seq?",
            H.verification_step,
            "记 items.create 这一步通过了",
            "记 workflow.run 失败与异常",
        ),
        _A(
            "verification.update",
            "verification",
            "更新轮次进度/状态/结论草稿",
            "write",
            "roundId, status?, progress?, conclusion?, exceptions?, summary?, title?, scenario?",
            H.verification_update,
            "把进度改成 50%",
        ),
        _A(
            "verification.conclude",
            "verification",
            "结束一轮：写结论、终态、异常汇总",
            "write",
            "roundId, conclusion?, status?, exceptions?, summary?, progress?",
            H.verification_conclude,
            "这轮验证结论：通过，有两处告警",
        ),
        _A(
            "verification.delete",
            "verification",
            "删除一轮验证及步骤",
            "destructive",
            "roundId",
            H.verification_delete,
            "删掉测试验证轮次",
        ),
        # eval（评测中心）
        _A(
            "eval.cases",
            "eval",
            "列出评测用例",
            "read",
            "category?=scenario|business|security|performance",
            H.eval_cases,
            "有哪些评测场景",
        ),
        _A(
            "eval.run",
            "eval",
            "启动一次评测（默认同步等结果；async=true 可后台跑）",
            "write",
            "mode?=smoke|full|scenario|observational|…, name?, days?, async?, wait?",
            H.eval_run,
            "跑一轮 smoke 评测",
        ),
        _A("eval.runs", "eval", "列出近期评测运行", "read", "limit?, offset?, type?, status?", H.eval_runs, "最近评测跑了几次"),
        _A("eval.get", "eval", "查看某次评测详情", "read", "run_id", H.eval_get, "这次评测结果怎么样"),
        _A("eval.progress", "eval", "查看评测进度", "read", "run_id", H.eval_progress, "评测跑到哪了"),
    ]
    return {a.name: a for a in items}


_REGISTRY: dict[str, PlatformAction] | None = None


def get_registry() -> dict[str, PlatformAction]:
    global _REGISTRY
    if _REGISTRY is None:
        _REGISTRY = _build_registry()
    return _REGISTRY


def reset_registry_cache() -> None:
    """Tests only."""
    global _REGISTRY
    _REGISTRY = None


def _domain_catalog_entry(domain: str, actions: list[PlatformAction]) -> dict[str, Any]:
    guide = domain_guide(domain)
    return {
        **guide,
        "count": len(actions),
        "actions": [{"name": a.name, "summary": a.summary, "risk": a.risk} for a in actions],
        "action_names": [a.name for a in actions],
    }


def build_catalog(
    *,
    domain: str | None = None,
    detailed: bool = False,
    summary: bool = False,
    allowed: list[str] | None = None,
) -> dict[str, Any]:
    """Build platform catalog.

    - No domain + not detailed: domain guides + one-line action list (default).
    - ``summary=True``: only ``name`` + ``risk`` (+ domain) — cheap probe mode (DEF-04).
    - domain set + detailed: full params/examples for that domain.
    - ``allowed``: employee scope filter (``None`` = unrestricted main/admin; list =
      keep only listed names — empty list denies all). Filtered results carry
      ``scope_filtered`` so callers can tell「域为空」from「被能力清单裁剪」.
    """
    reg = get_registry()
    dom = str(domain or "").strip().lower() or None
    actions = [a for a in reg.values() if not dom or a.domain == dom]
    if not actions and dom:
        return {
            "ok": False,
            "error": f"unknown domain: {dom}",
            "domains": list(PLATFORM_DOMAINS),
            "guides": [domain_guide(d) for d in PLATFORM_DOMAINS],
            "hint": "用 catalog 不带 domain 看域摘要，或指定某一域名看详版；也可 args_json 传 domain。",
        }
    scope_filtered = allowed is not None
    if scope_filtered:
        allowed_set = {str(x).strip().lower() for x in allowed}
        actions = [a for a in actions if a.name in allowed_set]
        if not actions:
            return {
                "ok": True,
                "count": 0,
                "domain": dom,
                "items": [],
                "scope_filtered": True,
                "hint": "当前岗位能力清单内没有该域动作；不带 domain 调用可看全部已授权域。",
            }

    if summary:
        items = [{"name": a.name, "domain": a.domain, "risk": a.risk} for a in actions]
        return {
            "ok": True,
            "mode": "summary",
            "count": len(items),
            "domain": dom,
            "items": items,
            "scope_filtered": scope_filtered or None,
            "hint": "摘要模式只含 name/risk；详版：catalog + domain=…（勿传 summary）。",
        }

    # 无 domain：短目录 = 每域 when/not + 功能清单 + 全部 action 一行摘要
    if not dom and not detailed:
        by_dom: dict[str, list[PlatformAction]] = {}
        for a in actions:
            by_dom.setdefault(a.domain, []).append(a)
        domain_summaries = [_domain_catalog_entry(d, by_dom[d]) for d in PLATFORM_DOMAINS if d in by_dom]
        items = [{"name": a.name, "domain": a.domain, "risk": a.risk, "summary": a.summary} for a in actions]
        return {
            "ok": True,
            "count": len(items),
            "domains": domain_summaries,
            "items": items,
            "scope_filtered": scope_filtered or None,
            "routing": ("先按 domains[].when 选域，再选 domains[].actions[].name 作为 action。用户备忘→items；岗位工单推进→专用工具 tasks（或本工具 tasks.* 行政侧）；对话 checklist→todo。写/破坏性操作须用户确认后 confirm=true。"),
            "hint": (
                "某域详版：action=catalog 且 domain="
                + "|".join(PLATFORM_DOMAINS)
                + "（domain 可用工具参数或 args_json）。摘要：args_json 传 summary=true。"
            ),
        }

    guide = domain_guide(dom) if dom else None
    items = [
        {
            "name": a.name,
            "domain": a.domain,
            "risk": a.risk,
            "summary": a.summary,
            "params": a.params,
            "examples": list(a.examples),
        }
        for a in actions
    ]
    out: dict[str, Any] = {
        "ok": True,
        "count": len(items),
        "domains": [dom] if dom else sorted({a.domain for a in actions}),
        "items": items,
        "scope_filtered": scope_filtered or None,
        "hint": "按需选择 action；write/destructive 须用户确认后带 confirm=true。",
    }
    if guide:
        out["guide"] = guide
        out["actions"] = [{"name": a.name, "summary": a.summary, "risk": a.risk, "params": a.params} for a in actions]
        if dom == "workflow":
            from evoflow.admin.platform_workflow_schema import build_workflow_platform_schema

            out["schema"] = build_workflow_platform_schema()
    return out


def build_help(topic: str | None = None) -> dict[str, Any]:
    t = str(topic or "").strip().lower()
    if not t or t in {"", "platform", "all", "*"}:
        cat = build_catalog(detailed=False)
        cat["manual"] = "平台行政统一走 platform。流程：catalog/help 看 domains（含 when + 功能清单）→ 选 action →（写操作向用户确认）→ confirm=true 执行。易混：items=用户备忘；tasks 域/专用 tasks 工具=协作工单；todo=对话内临时清单。"
        return cat
    if t in {"catalog", "help", "domains"}:
        return build_catalog(detailed=False)

    reg = get_registry()
    if t in reg:
        a = reg[t]
        payload: dict[str, Any] = {
            "ok": True,
            "action": {
                "name": a.name,
                "domain": a.domain,
                "risk": a.risk,
                "summary": a.summary,
                "params": a.params,
                "examples": list(a.examples),
            },
            "guide": domain_guide(a.domain),
            "hint": "确认参数后调用同名 action；write 需 confirm=true。",
        }
        if a.domain == "workflow":
            from evoflow.admin.platform_workflow_schema import build_workflow_platform_schema

            payload["schema"] = build_workflow_platform_schema()
            if a.name == "workflow.schema":
                payload["hint"] = "直接阅读 schema.step / schema.actions 下的示例 JSON。"
        return payload
    if t in {a.domain for a in reg.values()} or t in PLATFORM_DOMAINS:
        return build_catalog(domain=t, detailed=True)

    sug = [name for name in reg if t in name or name.startswith(t)]
    # 【self-evolution-bot · 2026-11-16 · 第20轮】与 dispatch 的 unknown action 同型缺陷：
    # 上面两句只在 t 是「域」或「完整动作名」时命中；t='assets.search' 这类
    # 「域.动作」拼错时 sug 为空，原实现回退 list(reg.keys())[:16] = 恒 knowledge.*，
    # 于是 help 给出的建议与问的域无关。改为按域回填。
    if not sug:
        raw_dom = t.split(".", 1)[0].strip().lower() if "." in t else ""
        if raw_dom:
            sug = [n for n in reg if n.split(".", 1)[0].lower() == raw_dom]
    return {
        "ok": False,
        "error": f"unknown help topic: {t}",
        "suggestions": sug[:16] or list(reg.keys())[:16],
        "suggestions_scoped": bool(sug),
        "domains": list(PLATFORM_DOMAINS),
        "guides": [domain_guide(d) for d in PLATFORM_DOMAINS],
        "hint": "先 action=catalog 看目录（含每域 when + 功能清单）。",
    }


def _employee_scope_for_dispatch() -> tuple[str, Any]:
    """当前调用者（员工 actor）的 platform scope。

    Returns:
        (actor_code, scope)。非员工路径（main / 小V / 人工 principal / HTTP admin 面）
        actor 为空 → ``(\"\", None)``；存量岗位未配置 scope → ``(actor, None)``。
        二者都不受能力闸门约束（confirm 闸门另行兜底）。
    """
    try:
        from evoflow.authz.agent_actor import get_current_agent_actor

        actor = get_current_agent_actor()
    except Exception:
        return "", None
    actor = str(actor or "").strip().lower()
    if not actor:
        return "", None
    try:
        from evoflow.config.platform_scope import resolve_agent_platform_scope

        return actor, resolve_agent_platform_scope(actor)
    except Exception:
        logger.debug("resolve employee platform scope failed actor=%s", actor, exc_info=True)
        return actor, None


def dispatch_platform_action(
    action: str,
    *,
    args_json: str | None = None,
    domain: str | None = None,
    confirm: bool = False,
    principal_id: str = "",
    session_key: str = "",
    thread_id: str = "",
) -> dict[str, Any]:
    act = str(action or "").strip()
    if not act:
        return {
            "ok": False,
            "error": "action is required",
            "hint": "先 platform(action='catalog') 看说明书。",
        }

    # 员工能力清单：catalog 过滤 + dispatch 闸门共用同一份 scope（platform_tool
    # 已在工具入口绑定 agent actor；main/小V/HTTP 面为空 → 不过滤）。
    _actor, employee_scope = _employee_scope_for_dispatch()
    allowed_names: list[str] | None = None
    if employee_scope is not None:
        from evoflow.config.platform_scope import allowed_action_names

        allowed_names = allowed_action_names(employee_scope, get_registry().values())

    key = act.lower()
    # 【self-evolution-bot · 2026-11-19 · 第79轮 · 模型:deepseek-v4.1-flash-1017】
    # 改了什么：`<域>.catalog` / `<域>.help` 在注册表里不存在时，归一化为顶层
    #   catalog/help（域自动落到 domain 参数），不再回 unknown action。
    # 为什么：catalog/help 是**顶层动作**（正确写法 action="catalog", domain="mcp"），
    #   但 media 域与 verification 域恰好注册了 media.catalog / verification.catalog
    #   两个**真动作** —— 模型据此无法从命名规律上分辨「哪些域能点 .catalog」，只能试。
    #   现网近 7 天 platform 600 次里 91 次失败（15.2%），其中 mcp./employees./agents./
    #   settings./skills./diagnostics. 这一族 `xxx.catalog` 猜错占 20 余次，每次白烧一整轮。
    #   真动作优先：命中注册表的写法完全不走这条分支。
    if "." in key and key not in get_registry():
        _dom_part, _leaf_part = key.split(".", 1)
        if _leaf_part in {"catalog", "list_actions", "目录", "help", "manual", "说明书"}:
            key = "help" if _leaf_part in {"help", "manual", "说明书"} else "catalog"
            act = key
            if not domain:
                domain = _dom_part.strip()
    # Parse args early so catalog/help can take domain/summary from args_json (DEF-04).
    try:
        early_args = _parse_args(args_json) if key in {"help", "manual", "说明书", "catalog", "list_actions", "目录", "domains"} else None
    except ValidationError as exc:
        return {"ok": False, "error": str(exc), "action": act}

    if key in {"help", "manual", "说明书"}:
        topic = domain or (str(early_args.get("domain") or early_args.get("topic") or "").strip() if early_args else "") or None
        return build_help(topic)
    if key in {"catalog", "list_actions", "目录", "domains"}:
        args = early_args or {}
        dom_raw = domain or args.get("domain") or args.get("domains")
        if isinstance(dom_raw, (list, tuple)):
            dom_raw = dom_raw[0] if dom_raw else None
        dom = str(dom_raw or "").strip() or None
        summary = bool(args.get("summary")) or str(args.get("mode") or "").strip().lower() == "summary"
        detailed_flag = args.get("detailed")
        if detailed_flag is None:
            detailed = bool(dom) and not summary
        else:
            detailed = bool(detailed_flag) and not summary
        return build_catalog(domain=dom, detailed=detailed, summary=summary, allowed=allowed_names)

    reg = get_registry()
    entry = reg.get(act) or reg.get(key)
    if entry is None and "." not in act and domain:
        entry = reg.get(f"{str(domain).strip()}.{act}")
    if entry is None:
        # 【self-evolution-bot · 2026-11-16 · 第20轮】原实现 miss 后回退 list(reg.keys())[:16]，
        # 而注册表前 16 个键恒为 knowledge.* / workflow.*，于是任何未知 action（assets.search /
        # employees.status / agents.catalog / settings.catalog / tasks.comment …）都拿到同一串与
        # 调用域无关的「建议」——不是「不点名」，是**确定地指错**（现网 obs 实测 7 次，横跨
        # main / xiaomi / fullstack-dev 三岗，每次都按它再绕一步）。改为按域/动作名取建议，
        # 且当域不存在时明说「域不存在 + 平台只有这些域」，不再给与输入无关的假建议。
        raw_dom = act.split(".", 1)[0].strip().lower() if "." in act else ""
        leaf = act.split(".", 1)[1].strip().lower() if "." in act else key
        known_domains = {d.lower() for d in PLATFORM_DOMAINS}
        matches: list[str] = []
        basis = "无相近动作"
        # 【self-evolution-bot · 2026-11-18 · 第57轮 · 模型:deepseek-v4.1-flash-1017】
        # 改了什么：只传域本身（如 action="agents"、domain 省略）时，把 act 当域处理。
        # 为什么：`agents` 是 PLATFORM_DOMAINS 里的合法域、注册表里有 5 个 agents.* 动作，
        # 但原判据写的是 `if raw_dom and raw_dom in known_domains`，而 raw_dom 只在
        # act 含 "." 时才非空 —— 于是 action="agents" 走进"无相近动作"分支，
        # suggestions=[] 且 basis 谎称「无相近动作」（现网 2026-11-17T21:42 实测，
        # 返回 domains 里明明列着 agents）。模型据此只能盲猜或去翻 catalog。
        if not raw_dom and key in known_domains:
            raw_dom = key
            leaf = ""
        if raw_dom and raw_dom in known_domains:
            matches = [n for n in reg if n.split(".", 1)[0].lower() == raw_dom]
            basis = (
                f"域 {raw_dom!r} 下的已注册动作（域存在，但没有 {leaf!r}）"
                if leaf
                else f"域 {raw_dom!r} 下的全部已注册动作（你只给了域名，没给具体动作）"
            )
            # leaf 的近邻排前：employees.status → employees.org_status 才该被第一眼看到。
            if leaf:
                matches.sort(key=lambda n: (leaf not in n.split(".", 1)[-1].lower(), n))
        if not matches and leaf:
            matches = [n for n in reg if leaf in n.split(".", 1)[-1].lower()]
            if matches:
                basis = f"动作名包含 {leaf!r}"
        payload: dict[str, Any] = {
            "ok": False,
            "error": f"unknown action: {act}",
            "suggestions": matches[:12],
            "suggestion_basis": basis,
            "domains": list(PLATFORM_DOMAINS),
            "catalog_hint": "先调用 action=catalog 或 help。",
        }
        if raw_dom and raw_dom not in known_domains:
            payload["domain_exists"] = False
            payload["hint"] = (
                f"域 {raw_dom!r} 不存在；平台域只有 {', '.join(PLATFORM_DOMAINS)} 这 {len(PLATFORM_DOMAINS)} 个。"
            )
        elif raw_dom:
            payload["domain_exists"] = True
        return payload

    try:
        args = _parse_args(args_json)
    except ValidationError as exc:
        return {"ok": False, "error": str(exc), "action": entry.name}

    # 员工能力闸门（先于 risk/confirm 闸门）：越界直接结构化拒绝，
    # 错误体回显允许域 —— 模型一次被拒即可自纠，等于把能力清单再教一遍。
    if employee_scope is not None:
        from evoflow.config.platform_scope import action_allowed

        scope_ok, scope_reason = action_allowed(employee_scope, entry.name, entry.risk)
        if not scope_ok:
            return _attach_platform_card_labels(
                {
                    "ok": False,
                    "error": "capability_denied",
                    "action": entry.name,
                    "risk": entry.risk,
                    "reason": scope_reason,
                    "allowed_domains": (
                        sorted({str(d).strip().lower() for d in employee_scope.domains})
                        if employee_scope.mode == "custom"
                        else []
                    ),
                    "max_risk": employee_scope.max_risk,
                    "hint": "该动作超出本岗位能力清单；可调用 action=catalog 查看已授权范围，或告知用户在岗位设置中调整平台能力。",
                },
                entry,
                args,
            )

    risk = entry.risk
    if risk in {"write", "destructive"} and not _truthy_confirm(args, confirm):
        if risk == "destructive":
            return _attach_platform_card_labels(
                {
                    "ok": False,
                    "error": "destructive_requires_confirm",
                    "action": entry.name,
                    "risk": risk,
                    "summary": entry.summary,
                    "args": args,
                    "hint": "破坏性操作必须用户明确确认后，带 confirm=true 再调用。",
                },
                entry,
                args,
            )
        return _preview(entry, args)

    if entry.handler is None:
        return _attach_platform_card_labels(
            {"ok": False, "error": "handler_missing", "action": entry.name},
            entry,
            args,
        )

    # Thread principal / current conversation into handlers (extra keys are
    # inert when unused). Task「责任人」uses ambient ContextVar, not args.
    args = dict(args or {})
    pid = str(principal_id or "").strip()
    if pid:
        args.setdefault("principal_id", pid)
    sk = str(session_key or "").strip()
    if sk:
        args.setdefault("session_key", sk)
    tid = str(thread_id or "").strip()
    if tid:
        args.setdefault("thread_id", tid)

    try:
        result = entry.handler(args)
        if not isinstance(result, dict):
            result = {"ok": True, "result": result}
        result.setdefault("ok", True)
        result.setdefault("action", entry.name)
        if result.get("ok") and not result.get("pending_confirm"):
            from evoflow.admin.platform_ui_feedback import build_platform_ui_feedback

            ui = build_platform_ui_feedback(entry, args, result)
            if ui:
                result["ui"] = ui
        return _attach_platform_card_labels(result, entry, args)
    except (AdminError, ValidationError, NotFoundError, ValueError) as exc:
        return _attach_platform_card_labels(
            {"ok": False, "error": str(exc), "action": entry.name},
            entry,
            args,
        )
    except Exception as exc:
        logger.exception("platform action=%s failed", entry.name)
        return _attach_platform_card_labels(
            {"ok": False, "error": str(exc), "action": entry.name},
            entry,
            args,
        )


def slugify_vault_name(name: str) -> str:
    base = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(name or "vault").strip()).strip("-").lower()
    return (base or "vault")[:40]
